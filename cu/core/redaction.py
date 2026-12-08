"""Map secure virtual-desktop regions into physical capture pixels."""
from __future__ import annotations

import math

from PIL.Image import Image

from cu.backends.ax import valid_bounds
from cu.backends.base import Backend, BackendError, Display, Rect

Box = tuple[int, int, int, int]


def secure_regions(backend: Backend, display: Display) -> list[Rect]:
    area = (display.x, display.y, display.width, display.height)
    if backend.locked():
        return [area]
    query = getattr(backend, "secure_regions", None)
    if query is not None:
        try:
            regions = query(display.id)
        except BackendError:
            if backend.name == "macos" or backend.capabilities().accessibility:
                return [area]
        else:
            if any(not valid_bounds(region) for region in regions):
                return [area]
            if regions:
                return regions
    return [area] if backend.secure_input() else []


def _clip_scaled(
    box: tuple[float, float, float, float], size: tuple[int, int], scale: tuple[float, float],
) -> Box | None:
    left, top, right, bottom = box
    width, height = size
    sx, sy = scale
    mask = (max(0, math.floor(left * sx)), max(0, math.floor(top * sy)),
            min(width, math.ceil(right * sx)), min(height, math.ceil(bottom * sy)))
    return mask if mask[0] < mask[2] and mask[1] < mask[3] else None


def pixel_masks(image: Image, display: Display, regions: list[Rect]) -> tuple[Box, ...]:
    scale = (image.width / display.width, image.height / display.height)
    masks = []
    for x, y, width, height in regions:
        left, top = x - display.x, y - display.y
        mask = _clip_scaled((left, top, left + width, top + height), image.size, scale)
        if mask is not None:
            masks.append(mask)
    return tuple(dict.fromkeys(masks))


def black_out(image: Image, masks: tuple[Box, ...], source: Box) -> None:
    left, top, right, bottom = source
    scale = (image.width / (right - left), image.height / (bottom - top))
    for x1, y1, x2, y2 in masks:
        mask = _clip_scaled((x1 - left, y1 - top, x2 - left, y2 - top), image.size, scale)
        if mask is not None:
            image.paste((0, 0, 0), mask)
