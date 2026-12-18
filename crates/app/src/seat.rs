//! Seat on screen: just the mascot, floating in the top-right corner. It watches your pointer,
//! perks up when you talk, thinks with sparks, talks with its mouth in time with the voice, and
//! hops when it's done. Click it to talk; hover it for the voice/text switch and close.

use std::sync::atomic::{AtomicBool, AtomicU32, AtomicU64, Ordering};
use std::sync::mpsc::Sender;
use std::sync::{Arc, Mutex};
use std::time::Instant;

use rune::{Align, App, Cx, El, OverlayHandle, OverlayInput, OverlaySpec, ScreenEdge, TextStyle, Tx, canvas, col, row, text};

use crate::mascot::{self, Mood, Pose};
use crate::pill::Status;

const W: f32 = 220.0;
const H: f32 = 204.0;
const SIZE: f32 = 128.0;
const MARGIN: f32 = 34.0;
const INSET: f32 = 18.0;
/// Seat dozes off after this long with nothing happening and no pointer nearby.
const DOZE_AFTER: f64 = 45.0;

#[derive(Clone, Copy, Debug)]
pub enum Action {
    Close,
    Talk,
    ToggleMode,
}

/// A point on screen to look at, and until when.
type LookAt = Option<((f32, f32), Instant)>;

/// What other threads feed Seat between frames.
#[derive(Clone, Default)]
pub struct Live {
    /// Loudness of the voice right now (f32 bits), from the audio thread.
    pub mouth: Arc<AtomicU32>,
    /// Desktop pointer (two f32s), from the pointer observer.
    pub cursor: Arc<AtomicU64>,
    /// Something to look at instead of the pointer, until the instant.
    pub look_at: Arc<Mutex<LookAt>>,
    /// Primary display size in points, once known.
    pub screen: Arc<Mutex<Option<(f32, f32)>>>,
    /// Set while Seat isn't animating, so pointer motion knows to wake it.
    pub resting: Arc<AtomicBool>,
}

impl Live {
    pub fn set_mouth(&self, v: f32) {
        self.mouth.store(v.to_bits(), Ordering::Relaxed);
    }

    pub fn set_cursor(&self, x: f32, y: f32) {
        self.cursor.store(((x.to_bits() as u64) << 32) | y.to_bits() as u64, Ordering::Relaxed);
    }

    fn cursor(&self) -> (f32, f32) {
        let v = self.cursor.load(Ordering::Relaxed);
        (f32::from_bits((v >> 32) as u32), f32::from_bits(v as u32))
    }

    pub fn screen(&self) -> Option<(f32, f32)> {
        *self.screen.lock().unwrap_or_else(|e| e.into_inner())
    }
}

pub struct Seat {
    pub status: Status,
    pub activity: String,
    pub level: f32,
    pub text_mode: bool,
    pub visible: bool,
    pub t: f64,
    pub hover: bool,
    hover_since: f64,
    /// When something good happened: an answer finished, a laugh.
    pub cheer_at: f64,
    /// When anything last happened, for dozing off.
    pub active_at: f64,
    gaze: (f32, f32),
    mouth: f32,
    last_cursor: (f32, f32),
    pub live: Live,
    pub actions: Option<Sender<Action>>,
    /// For headless snapshots: a fixed mood.
    pub demo_mood: Option<Mood>,
}

impl Seat {
    fn act(&self, a: Action) {
        if let Some(tx) = &self.actions {
            let _ = tx.send(a);
        }
    }

    pub fn cheer(&mut self) {
        self.cheer_at = self.t;
        self.active_at = self.t;
    }

    fn mood(&self) -> Mood {
        if let Some(m) = self.demo_mood {
            return m;
        }
        let since_cheer = self.t - self.cheer_at;
        if since_cheer < 2.2 || (self.hover && self.t - self.hover_since > 1.2) {
            Mood::Happy
        } else if self.hover {
            Mood::Curious
        } else if self.status == Status::Idle && self.t - self.active_at > DOZE_AFTER {
            Mood::Sleepy
        } else {
            Mood::Neutral
        }
    }

    /// Where Seat's eyes are on screen.
    fn eyes_on_screen(&self) -> Option<(f32, f32)> {
        let (sw, _) = self.live.screen()?;
        Some((sw - INSET - W / 2.0, MARGIN + 6.0 + SIZE * 0.5))
    }
}

fn status_line(s: &Seat) -> Option<String> {
    let line = match s.status {
        Status::Listening => "Listening…".to_string(),
        Status::Thinking if !s.activity.is_empty() => format!("{}…", s.activity),
        Status::Thinking => "Thinking…".to_string(),
        Status::Error => s.activity.clone(),
        Status::Speaking | Status::Idle | Status::Dictating => return None,
    };
    (!line.is_empty()).then_some(line)
}

fn chip(key: &'static str, label: String, active: bool, f: fn(&mut Seat, &mut Tx)) -> El {
    let (bg, fg) = if active {
        (rune::oklch(0.78, 0.14, 60.0), rune::oklch(0.2, 0.02, 40.0))
    } else {
        (rune::oklch(0.22, 0.0, 0.0).alpha(0.92), rune::oklch(0.9, 0.0, 0.0))
    };
    row().key(key).role("button").label(label.clone()).h(24.0).px(10.0).center().radius(12.0).fill(bg).hit().on_press(f).child(
        text(label).font(TextStyle::new(12.0, 600.0)).color(fg),
    )
}

fn view(s: &Seat, _: &mut Cx<Seat>) -> El {
    let pose = Pose {
        status: s.status,
        mood: s.mood(),
        t: s.t as f32,
        mic: s.level,
        mouth: s.mouth,
        gaze: s.gaze,
        bounce: (1.0 - (s.t - s.cheer_at) as f32 / 0.9).clamp(0.0, 1.0),
    };
    let mut controls = row().key("controls").h(24.0).gap(6.0).center();
    if s.hover {
        controls = controls
            .child(chip("voice", "Voice".into(), !s.text_mode, |s: &mut Seat, _tx: &mut Tx| s.act(Action::ToggleMode)))
            .child(chip("text", "Text".into(), s.text_mode, |s: &mut Seat, _tx: &mut Tx| s.act(Action::ToggleMode)))
            .child(chip("close", "✕".into(), false, |s: &mut Seat, _tx: &mut Tx| s.act(Action::Close)));
    }
    let body = col()
        .key("body")
        .gap(2.0)
        .center_y()
        .hit()
        .on_hover_change(|s: &mut Seat, h: bool, tx: &mut Tx| {
            if h && !s.hover {
                s.hover_since = s.t;
                s.active_at = s.t;
            }
            s.hover = h;
            tx.request_poll();
        })
        .child(
            canvas(mascot::draw(&pose, SIZE))
                .key("mascot")
                .size(SIZE, SIZE)
                .role("button")
                .label("Talk to coseat")
                .on_press(|s: &mut Seat, _tx: &mut Tx| s.act(Action::Talk)),
        )
        .child(controls);
    let mut root = col().key("seat").w_full().h_full().gap(6.0).center_y().child(body);
    if let Some(line) = status_line(s) {
        root = root.child(
            row().key("status").max_w(W - 8.0).h(26.0).px(12.0).center().radius(13.0).fill(rune::oklch(0.18, 0.0, 0.0).alpha(0.9)).child(
                text(line).font(TextStyle::new(12.5, 550.0)).color(rune::oklch(0.93, 0.0, 0.0)),
            ),
        );
    }
    root
}

fn approach(from: f32, to: f32, rate: f32, dt: f32) -> f32 {
    from + (to - from) * (1.0 - (-rate * dt).exp())
}

fn poll(s: &mut Seat, t: f64, _: &mut Tx) -> bool {
    let dt = (t - s.t).clamp(0.0, 0.1) as f32;
    s.t = t;
    if s.status != Status::Idle {
        s.active_at = t;
    }
    let target_mouth = if s.status == Status::Speaking { f32::from_bits(s.live.mouth.load(Ordering::Relaxed)) } else { 0.0 };
    s.mouth = approach(s.mouth, target_mouth, 28.0, dt);

    let cursor = s.live.cursor();
    if cursor != s.last_cursor {
        s.last_cursor = cursor;
        if s.status == Status::Idle {
            // A pointer moving nearby wakes a dozing Seat.
            if let Some(eye) = s.eyes_on_screen()
                && (cursor.0 - eye.0).hypot(cursor.1 - eye.1) < 400.0
            {
                s.active_at = t;
            }
        }
    }
    let look = s.live.look_at.lock().unwrap_or_else(|e| e.into_inner()).filter(|(_, until)| Instant::now() < *until).map(|(p, _)| p);
    let goal = if s.status == Status::Thinking && look.is_none() {
        // Thinking: eyes drift up and around.
        (((t * 0.8).sin() * 0.6) as f32, -0.75)
    } else {
        match (s.eyes_on_screen(), look.unwrap_or(cursor)) {
            (Some(eye), p) => {
                let (dx, dy) = (p.0 - eye.0, p.1 - eye.1);
                let d = dx.hypot(dy);
                let k = 1.0 / (d + 140.0);
                ((dx * k * 1.4).clamp(-1.0, 1.0), (dy * k * 1.4).clamp(-1.0, 1.0))
            }
            (None, _) => (0.0, 0.0),
        }
    };
    s.gaze = (approach(s.gaze.0, goal.0, 9.0, dt), approach(s.gaze.1, goal.1, 9.0, dt));
    let keep = s.visible;
    s.live.resting.store(!keep, Ordering::Relaxed);
    keep
}

pub fn install<S: 'static>(app: &mut App<S>, live: Live, text_mode: bool) -> OverlayHandle<Seat> {
    // `COSEAT_SEAT=idle|listening|thinking|speaking|happy|sleepy|sad|curious` shows it, for snapshots.
    let demo = std::env::var("COSEAT_SEAT").ok();
    let (status, demo_mood) = match demo.as_deref() {
        Some("listening") => (Status::Listening, None),
        Some("thinking") => (Status::Thinking, None),
        Some("speaking") => (Status::Speaking, None),
        Some("happy") => (Status::Idle, Some(Mood::Happy)),
        Some("sleepy") => (Status::Idle, Some(Mood::Sleepy)),
        Some("sad") => (Status::Error, Some(Mood::Sad)),
        Some("curious") => (Status::Idle, Some(Mood::Curious)),
        Some(_) => (Status::Idle, Some(Mood::Neutral)),
        None => (Status::Idle, None),
    };
    if demo.is_some() {
        live.set_mouth(0.7);
    }
    let seat = Seat {
        status,
        activity: if status == Status::Thinking { "Looking at your screen".into() } else if status == Status::Error { "Couldn't hear you".into() } else { String::new() },
        level: 0.7,
        text_mode,
        visible: demo.is_some(),
        t: 1.0,
        hover: demo.as_deref() == Some("curious"),
        hover_since: 1.0,
        cheer_at: -10.0,
        active_at: 1.0,
        gaze: (0.35, 0.25),
        mouth: if status == Status::Speaking { 0.7 } else { 0.0 },
        last_cursor: (0.0, 0.0),
        live,
        actions: None,
        demo_mood,
    };
    let handle = app.overlay(OverlaySpec::new("seat", (W, H), view).edge(ScreenEdge::Top).align(Align::End).margin(MARGIN).inset(INSET).poll(poll), seat);
    handle.set_input(OverlayInput::Regions);
    handle.set_exclude_from_capture(true);
    if demo.is_none() {
        handle.hide();
    }
    handle
}
