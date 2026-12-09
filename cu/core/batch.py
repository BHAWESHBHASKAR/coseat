"""Checkpointed desktop batches, observation predicates, and tree diffs."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Literal

from cu.backends.ax import AXTree, ObservedAccessibility, matches, valid_bounds
from cu.backends.base import Backend, BackendError, Element, StaleRefError
from cu.core import actions, guard
from cu.core.settle import wait_for_settle
from cu.core.state import Front, State

MAX_STEPS = 32
_DIFF_LIMIT = 12
_POINTER = {"click", "double_click", "right_click", "scroll"}
_KINDS = _POINTER | {"type", "key", "set_value", "press", "wait"}
_TEXT_WRITES = {"type", "set_value"}  # with a ref: accessibility writes, no focus/pointer/keys needed


def _background(raw: object) -> bool:
    return isinstance(raw, dict) and raw.get("do") in _TEXT_WRITES and isinstance(raw.get("ref"), str)
StepStatus = Literal["verified", "delivered", "failed", "interrupted"]


@dataclass(frozen=True)
class Observation:
    front: Front
    input_sequence: int
    pause_sequence: int
    other_events: int

    @classmethod
    def capture(cls, state: State, front: Front) -> Observation:
        with state.lock:
            return cls(front, state.input_sequence, state.pause_sequence, state.other_events)

    def matches(self, action: guard.Action) -> bool:
        return self == Observation(action.front, action.input_sequence, action.pause_sequence, action.other_events)


@dataclass(frozen=True)
class Condition:
    kind: str
    value: str | bool
    timeout: float


class ConditionTimeout(BackendError):
    code = "condition_timeout"


def _condition(raw: object) -> Condition:
    if not isinstance(raw, dict):
        raise ValueError("until must be an object")
    fields = set(raw) - {"timeout_ms"}
    if len(fields) != 1 or not fields <= {"text", "ref", "gone", "settle"}:
        raise ValueError("until must specify exactly one of text, ref, gone, or settle")
    kind = fields.pop()
    value = raw[kind]
    if kind == "settle" and value is not True:
        raise ValueError("until.settle must be true")
    if kind != "settle" and (not isinstance(value, str) or not value.strip()):
        raise ValueError(f"until.{kind} must be a nonempty string")
    timeout = raw.get("timeout_ms", 1500)
    if type(timeout) is not int or not 0 <= timeout <= 15_000:
        raise ValueError("until.timeout_ms must be an integer from 0 to 15000")
    return Condition(kind, value, timeout / 1000)


def _summary(element: Element) -> dict:
    row = {"role": element.role, "name": element.name[:100]}
    if element.value is not None:
        row["value"] = element.value[:100] if isinstance(element.value, str) else element.value
    if element.bounds is not None:
        row["bounds"] = element.bounds
    if element.focused:
        row["focused"] = True
    if not element.enabled:
        row["enabled"] = False
    return row


def tree_diff(before: AXTree | None, after: AXTree | None) -> dict:
    if before is None or after is None:
        return {"available": False}
    old = {element.id: element for element in before}
    new = {element.id: element for element in after}
    added = [] if before.truncated else [_summary(e) for key, e in new.items() if key not in old]
    removed = [] if after.truncated else [_summary(e) for key, e in old.items() if key not in new]
    changed = [
        {"before": _summary(element), "after": _summary(new[key])}
        for key, element in old.items() if key in new and element != new[key]
    ]
    return {
        "added": added[:_DIFF_LIMIT], "removed": removed[:_DIFF_LIMIT], "changed": changed[:_DIFF_LIMIT],
        "truncated": before.truncated or after.truncated or max(len(added), len(removed), len(changed)) > _DIFF_LIMIT,
    }


class Batch:
    def __init__(
        self, backend: Backend, state: State, accessibility: ObservedAccessibility | None,
        observation: Observation | None,
    ) -> None:
        self.backend = backend
        self.state = state
        self.ax = accessibility
        self.observation = observation
        self.background = False

    def _snapshot(self) -> AXTree | None:
        if self.ax is not None and not self.backend.locked():
            try:
                return self.ax.ax_snapshot()
            except BackendError:
                pass
        return None

    def execute(self, steps: list[dict], expect_app: str | None) -> str:
        results: list[dict] = []
        result: dict = {"ok": False, "completed": 0, "requested": len(steps), "steps": results}
        if not 1 <= len(steps) <= MAX_STEPS:
            result.update(code="invalid_batch", detail="act requires 1 to 32 steps")
            return json.dumps(result)
        # A batch of only ref-targeted text writes runs in the background: it does not wait for
        # the user to stop, and works while another window is in front. Mixed batches use the
        # normal foreground guards for every step.
        self.background = self.observation is not None and all(map(_background, steps))
        try:
            if self.background:
                action = guard.background_preflight(self.backend, self.state, expect_app, self.observation.front)
            else:
                action = guard.preflight(self.backend, self.state, expect_app, "app")
        except BackendError as exc:
            action = str(exc)
        if isinstance(action, str):
            results.append({"step": 1, "status": "failed", "code": "guard_refused", "detail": action})
            result["code"] = "guard_refused"
            return json.dumps(result)

        before = None if self.background else self._snapshot()  # background targets need not be in front
        latest = before
        for index, raw in enumerate(steps, 1):
            row, latest = self._step(index, raw, action, latest)
            results.append(row)
            if row["status"] in ("failed", "interrupted"):
                break
        failed = results[-1]["status"] in {"failed", "interrupted"}
        final = None if self.background else (self._snapshot() if failed else latest)
        completed = sum(row["status"] in ("delivered", "verified") for row in results)
        result.update(ok=completed == len(steps), completed=completed, diff=tree_diff(before, final))
        if failed:
            result["code"] = results[-1]["code"]
        return json.dumps(result, ensure_ascii=True, separators=(",", ":"))

    def _check(self, action: guard.Action, *, dispatching: bool = True, verify_front: bool = False) -> None:
        if self.background:
            guard.check_background(self.backend, self.state, action)
        else:
            guard.check(self.backend, self.state, action, verify_front=verify_front, batch=True,
                        dispatching=dispatching)

    def _ax_ref(self, ref: str, action: guard.Action) -> ObservedAccessibility:
        if self.ax is None or self.observation is None:
            raise StaleRefError(ref)
        if not self.background and not self.observation.matches(action):
            raise StaleRefError(ref)
        return self.ax

    def _target(self, ref: str, action: guard.Action, *, pointer: bool = False) -> Element:
        element = self._ax_ref(ref, action).ax_resolve(ref, pointer=pointer, background=self.background)
        if element.secure or not element.enabled:
            raise BackendError("Element is disabled or secure")
        return element

    def _point(self, raw: dict, ref: str | None, action: guard.Action) -> tuple[float, float]:
        if ref is not None:
            bounds = self._target(ref, action, pointer=True).bounds
            if not valid_bounds(bounds) or bounds is None:
                raise StaleRefError(ref)
            x, y, width, height = bounds
            center = x + width / 2, y + height / 2
            if not any(d.x <= center[0] < d.x + d.width and d.y <= center[1] < d.y + d.height
                       for d in self.backend.displays()):
                raise StaleRefError(ref)
            return center
        guard.check_observation(self.backend, self.state, action, "coords")
        frame = self.state.frame
        assert frame is not None
        x, y = raw.get("x"), raw.get("y")
        if type(x) is not int or type(y) is not int or not (0 <= x < frame.size[0] and 0 <= y < frame.size[1]):
            raise ValueError("coordinates must be integer pixels inside your last screenshot")
        return frame.point(x, y)

    def _dispatch(self, raw: dict, action: guard.Action, row: dict) -> None:
        kind, ref = raw["do"], raw.get("ref")

        def permit(verify: bool = False) -> None:
            self._check(action, verify_front=verify)
            self.state.mark_agent_action()

        if kind in _TEXT_WRITES and ref is not None and self.background:
            text = raw.get("text")
            if not isinstance(text, str) or not text:
                raise ValueError(f"{kind} requires nonempty text")
            element = self._target(ref, action)
            if guard.user_typing_in(self.state, element.focused):
                raise guard.Interrupted("the user is typing in that field right now")
            row["channel"] = "ax-background"
            self._ax_ref(ref, action).ax_perform(
                ref, ("insert" if kind == "type" else "set_value", text), before_dispatch=permit, background=True)
        elif kind == "type" and ref is not None:
            text = raw.get("text")
            if not isinstance(text, str) or not text:
                raise ValueError("type requires nonempty text")
            row["channel"] = "ax"
            self._ax_ref(ref, action).ax_perform(ref, ("insert", text), before_dispatch=permit)
        elif kind in {"press", "set_value"} or (
            kind == "click" and ref is not None and "press" in self._target(ref, action).actions
        ):
            if ref is None:
                raise ValueError(f"{kind} requires a ref")
            value = raw.get("text")
            if kind == "set_value" and not isinstance(value, str):
                raise ValueError("set_value requires text")
            ax_action = ("set_value", value) if kind == "set_value" else "press"
            row["channel"] = "ax"
            self._ax_ref(ref, action).ax_perform(ref, ax_action, before_dispatch=permit)
        elif kind in _POINTER:
            point = self._point(raw, ref, action)

            def recheck_target() -> None:
                if ref is None:
                    guard.check_observation(self.backend, self.state, action, "coords")
                else:
                    self._target(ref, action, pointer=True)

            row["channel"] = "pointer"
            if kind == "scroll":
                direction, amount = raw.get("direction", "down"), raw.get("amount", 5)
                if direction not in ("up", "down", "left", "right") or type(amount) is not int or amount < 1:
                    raise ValueError("scroll requires a direction and positive integer amount")
                actions.scroll_at(self.backend, point, direction, amount, permit, recheck_target,
                                  lease=action, state=self.state)
            else:
                actions.click_at(self.backend, self.state, point, "right" if kind == "right_click" else "left",
                                 2 if kind == "double_click" else 1, permit, recheck_target, lease=action)
        elif kind in {"key", "type"}:
            guard.check_observation(self.backend, self.state, action, "keys")
            row["channel"] = "keyboard"
            if kind == "key":
                keys = raw.get("keys")
                if isinstance(keys, list) and keys and all(isinstance(key, str) for key in keys):
                    keys = "+".join(keys)
                if not isinstance(keys, str):
                    raise ValueError("key requires keys as a shortcut string or list of chord keys")
                try:
                    mods, name = actions.key_combo(keys)
                except KeyError:
                    raise ValueError("unknown key in shortcut") from None
                actions.press_key(self.backend, mods, name, permit)
            else:
                text = raw.get("text")
                if not isinstance(text, str) or not text:
                    raise ValueError("type requires nonempty text")
                actions.type_text(self.backend, self.state, text, permit)
        else:
            row["channel"] = "observe"

    def _wait(
        self, condition: Condition, action: guard.Action, *, source_id: str | None = None,
        present_before: bool = False,
    ) -> AXTree | None:
        def check() -> None:
            self._check(action, dispatching=False)

        if condition.kind == "settle":
            frame = self.state.frame
            _, stable = wait_for_settle(self.backend, self.state, frame.display.id if frame else None,
                                        timeout=condition.timeout, check=check)
            check()
            if stable:
                return self._snapshot()
            raise ConditionTimeout("The display did not settle before the timeout")
        deadline = self.state.clock() + condition.timeout
        while True:
            check()
            tree = self._snapshot()
            check()
            if tree is None:
                raise BackendError("accessibility unavailable for this condition")
            present = self._present(tree, condition, source_id)
            if condition.kind == "gone":
                if present_before and not present and not tree.truncated:
                    return tree
            elif present:
                return tree
            remaining = deadline - self.state.clock()
            if remaining <= 0:
                raise ConditionTimeout(f"until.{condition.kind} was not observed before the timeout")
            self.state.sleep(min(0.05, remaining))

    @staticmethod
    def _present(tree: AXTree, condition: Condition, source_id: str | None) -> bool:
        if source_id is not None:
            return any(element.id == source_id for element in tree)
        return any(matches(element, str(condition.value)) for element in tree)

    def _condition_source(self, condition: Condition, action: guard.Action) -> str | None:
        value = str(condition.value)
        if condition.kind == "ref" or (condition.kind == "gone" and value[:1] == "e" and value[1:].isdigit()):
            return self._ax_ref(value, action).ax_source_id(value)
        return None

    def _step(self, index: int, raw: dict, action: guard.Action, before: AXTree | None) -> tuple[dict, AXTree | None]:
        row: dict = {"step": index}
        after = before
        try:
            kind = raw.get("do") if isinstance(raw, dict) else None
            if not isinstance(kind, str) or kind not in _KINDS:
                raise ValueError("unsupported step action")
            row["do"] = kind
            ref = raw.get("ref")
            if ref is not None and (not isinstance(ref, str) or kind not in _POINTER | {"press", "type", "set_value"}
                                    or "x" in raw or "y" in raw):
                raise ValueError("pass a ref or screenshot coordinates for a target")
            condition = _condition(raw["until"]) if "until" in raw else None
            if condition is None and kind == "wait":
                condition = Condition("settle", True, 1.5)
            if condition is not None and condition.kind != "settle" and before is None:
                raise BackendError("accessibility unavailable for this condition")
            source = self._condition_source(condition, action) if condition is not None else None
            if condition is not None and condition.kind == "gone" and before is not None:
                present = self._present(before, condition, source)
                if not present:
                    raise BackendError("until.gone target was not observed before dispatch")
            else:
                present = False
            if kind in _TEXT_WRITES and ref is not None:
                value_target = self._ax_ref(ref, action).ax_source_id(ref)
            else:
                value_target = None
            self._check(action, dispatching=kind != "wait", verify_front=kind != "wait")
            self._dispatch(raw, action, row)
            self._check(action, dispatching=False)
            if condition is not None:
                after = self._wait(condition, action, source_id=source, present_before=present)
            else:
                after = self._snapshot()
            self._check(action, dispatching=False)
            status: StepStatus = "delivered"
            if condition is not None or self._effect(kind, before, after, value_target, raw.get("text"), action):
                status = "verified"
            elif kind in _TEXT_WRITES and ref is not None and self._written(ref, raw.get("text"), action):
                status = "verified"
            row["status"] = status
        except guard.Interrupted as exc:
            row.update(status="interrupted", code="interrupted", detail=str(exc), progress=exc.progress)
        except (BackendError, ValueError) as exc:
            row.update(status="failed", code=getattr(exc, "code", "invalid_step" if isinstance(exc, ValueError)
                                                   else "dispatch_failed"), detail=str(exc))
        self.state.event("agent", f"act step {index} {row.get('do', 'invalid')}: {row['status']}")
        return row, after

    def _written(self, ref: str, text: object, action: guard.Action) -> bool:
        """Read the element back: did the text land? (Some apps accept the write and ignore it.)"""
        try:
            live = self._ax_ref(ref, action).ax_resolve(ref, background=True)
        except BackendError:
            return False
        return isinstance(text, str) and isinstance(live.value, str) and text in live.value

    def _effect(
        self, kind: str, before: AXTree | None, after: AXTree | None, value_target: str | None,
        value: str | None, action: guard.Action,
    ) -> bool:
        if after is None or self.backend.front() != action.front:
            return False
        if kind == "set_value":
            return value is not None and any(element.id == value_target and element.value == value for element in after)
        if before is None or before.truncated or kind not in {"key", "click", "double_click", "right_click", "press"}:
            return False
        old_focus = {element.id for element in before if element.focused}
        return any(element.focused and element.id not in old_focus for element in after)
