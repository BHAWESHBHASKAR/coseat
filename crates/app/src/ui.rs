//! What every part shares: Seat, the caption, the pill, the pointer, the answer mode, and the turn
//! counter that cancels stale work. With Seat open it shows coseat's state; otherwise the small
//! pill does. Dictation always uses the pill.

use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use rune::OverlayHandle;

use crate::caption::{self, Caption};
use crate::ears::Purpose;
use crate::pill::{Pill, Status};
use crate::pointer::{self, Pointer};
use crate::seat::{Live, Seat};

/// Seat goes away after this long with nothing happening.
const SEAT_IDLE_CLOSE: Duration = Duration::from_secs(180);

#[derive(Clone)]
pub struct Ui {
    pill: OverlayHandle<Pill>,
    pointer: OverlayHandle<Pointer>,
    seat: OverlayHandle<Seat>,
    caption: OverlayHandle<Caption>,
    pub live: Live,
    seat_open: Arc<AtomicBool>,
    /// Answers appear as text in the middle of the screen instead of being spoken.
    text_mode: Arc<AtomicBool>,
    /// Bumped on every new question or stop: speech and answers from an older turn are dropped.
    epoch: Arc<AtomicU64>,
    pub thinking: Arc<AtomicBool>,
    /// Answers queued for the voice and not yet finished.
    pub pending_speech: Arc<AtomicUsize>,
    pub audible: Arc<AtomicBool>,
    listening: Arc<AtomicBool>,
    /// The pointer ring is on screen.
    pointing: Arc<AtomicBool>,
    errors: Arc<AtomicU64>,
    /// Bumped whenever the caption changes, so an old hide timer leaves a newer caption alone.
    caption_id: Arc<AtomicU64>,
    caption_len: Arc<AtomicUsize>,
    last_active: Arc<Mutex<Instant>>,
}

fn mode_file() -> std::path::PathBuf {
    crate::paths::data_dir().join("answer-mode")
}

pub fn saved_text_mode() -> bool {
    std::fs::read_to_string(mode_file()).is_ok_and(|m| m.trim() == "text")
}

/// Leave out the voice's expression tags when showing text.
pub fn plain(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut depth = 0;
    for c in text.chars() {
        match c {
            '[' => depth += 1,
            ']' if depth > 0 => depth -= 1,
            c if depth == 0 => out.push(c),
            _ => {}
        }
    }
    out.split_whitespace().collect::<Vec<_>>().join(" ")
}

impl Ui {
    pub fn new(pill: OverlayHandle<Pill>, pointer: OverlayHandle<Pointer>, seat: OverlayHandle<Seat>, caption: OverlayHandle<Caption>, live: Live) -> Self {
        let me = Self {
            pill,
            pointer,
            seat,
            caption,
            live,
            seat_open: Arc::default(),
            text_mode: Arc::new(AtomicBool::new(saved_text_mode())),
            epoch: Arc::default(),
            thinking: Arc::default(),
            pending_speech: Arc::default(),
            audible: Arc::default(),
            listening: Arc::default(),
            pointing: Arc::default(),
            errors: Arc::default(),
            caption_id: Arc::default(),
            caption_len: Arc::default(),
            last_active: Arc::new(Mutex::new(Instant::now())),
        };
        let watcher = me.clone();
        std::thread::spawn(move || {
            loop {
                std::thread::sleep(Duration::from_secs(5));
                if watcher.seat_open() && !watcher.busy() && watcher.idle_for() > SEAT_IDLE_CLOSE {
                    watcher.close_seat();
                }
            }
        });
        me
    }

    fn touch(&self) {
        *self.last_active.lock().unwrap_or_else(|e| e.into_inner()) = Instant::now();
    }

    fn idle_for(&self) -> Duration {
        self.last_active.lock().unwrap_or_else(|e| e.into_inner()).elapsed()
    }

    pub fn busy(&self) -> bool {
        self.listening.load(Ordering::SeqCst)
            || self.thinking.load(Ordering::SeqCst)
            || self.audible.load(Ordering::SeqCst)
            || self.pending_speech.load(Ordering::SeqCst) > 0
    }

    pub fn epoch(&self) -> u64 {
        self.epoch.load(Ordering::SeqCst)
    }

    pub fn new_turn(&self) -> u64 {
        self.hide_caption();
        self.epoch.fetch_add(1, Ordering::SeqCst) + 1
    }

    pub fn text_mode(&self) -> bool {
        self.text_mode.load(Ordering::SeqCst)
    }

    pub fn set_text_mode(&self, on: bool) {
        self.text_mode.store(on, Ordering::SeqCst);
        let _ = std::fs::write(mode_file(), if on { "text\n" } else { "voice\n" });
        self.seat.update(move |s, tx| {
            s.text_mode = on;
            s.cheer();
            tx.request_poll();
        });
        eprintln!("coseat: answers by {}", if on { "text" } else { "voice" });
    }

    pub fn seat_open(&self) -> bool {
        self.seat_open.load(Ordering::SeqCst)
    }

    pub fn open_seat(&self) {
        self.touch();
        if !self.seat_open.swap(true, Ordering::SeqCst) {
            self.pill.hide();
            self.seat.update(|s, tx| {
                s.visible = true;
                s.cheer();
                tx.request_poll();
            });
            self.seat.show();
            self.settle();
        }
    }

    pub fn close_seat(&self) {
        if self.seat_open.swap(false, Ordering::SeqCst) {
            self.seat.update(|s, _| s.visible = false);
            self.seat.hide();
            self.settle();
        }
    }

    pub fn set(&self, status: Status) {
        self.errors.fetch_add(1, Ordering::SeqCst);
        if status != Status::Idle {
            self.touch();
        }
        if status == Status::Dictating {
            self.pill.update(|p, _| p.status = Status::Dictating);
            self.pill.show();
            return;
        }
        if self.seat_open() {
            self.pill.hide();
            self.seat.update(move |s, tx| {
                // Finishing an answer earns a little hop.
                if status == Status::Idle && matches!(s.status, Status::Speaking | Status::Thinking) {
                    s.cheer();
                }
                s.status = status;
                if status != Status::Thinking && status != Status::Error {
                    s.activity.clear();
                }
                tx.request_poll();
            });
        } else if status == Status::Idle {
            self.pill.hide();
        } else {
            self.pill.update(move |p, _| p.status = status);
            self.pill.show();
        }
    }

    /// Show what the app is doing now, from the flags.
    pub fn settle(&self) {
        if self.listening.load(Ordering::SeqCst) {
            return;
        }
        if self.audible.load(Ordering::SeqCst) {
            self.set(Status::Speaking);
        } else if self.thinking.load(Ordering::SeqCst) || self.pending_speech.load(Ordering::SeqCst) > 0 {
            self.set(Status::Thinking);
        } else {
            self.set(Status::Idle);
        }
    }

    pub fn listening(&self, purpose: Purpose) {
        self.listening.store(true, Ordering::SeqCst);
        self.set(if purpose == Purpose::Dictate { Status::Dictating } else { Status::Listening });
    }

    pub fn done_listening(&self, purpose: Purpose) {
        self.listening.store(false, Ordering::SeqCst);
        if purpose == Purpose::Ask {
            self.set(Status::Thinking);
        } else {
            self.pill.hide();
            self.settle();
        }
    }

    pub fn level(&self, rms: f32) {
        let l = (rms * 14.0).clamp(0.0, 1.0).powf(0.6);
        self.pill.update(move |p, _| p.push_level(l));
        if self.seat_open() {
            self.seat.update(move |s, _| s.level = l);
        }
    }

    /// What coseat is doing now, as the agent works.
    pub fn activity(&self, what: String) {
        eprintln!("coseat: {what}");
        self.touch();
        self.seat.update(move |s, _| s.activity = what);
    }

    pub fn heard(&self, text: &str) {
        eprintln!("coseat: heard {text:?}");
        self.touch();
    }

    /// Part of an answer. In text mode it goes on the caption; in voice mode the voice says it.
    pub fn reply(&self, text: &str) {
        self.touch();
        if text.contains("[laugh]") || text.contains("[chuckle]") {
            self.seat.update(|s, tx| {
                s.cheer();
                tx.request_poll();
            });
        }
        if !self.text_mode() {
            return;
        }
        let words = plain(text);
        if words.is_empty() {
            return;
        }
        let id = self.caption_id.fetch_add(1, Ordering::SeqCst) + 1;
        let n = words.chars().count() + 1;
        let len = self.caption_len.fetch_add(n, Ordering::SeqCst) + n;
        self.caption.update(move |c, _| {
            if !c.text.is_empty() {
                c.text.push(' ');
            }
            c.text.push_str(&words);
        });
        let height = self.live.screen().map_or(1080.0, |s| s.1);
        caption::center(&self.caption, height, len);
        self.caption.show();
        // Long enough to read; kept while the agent is still writing.
        let me = self.clone();
        std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(4000 + 60 * len as u64));
            while me.thinking.load(Ordering::SeqCst) && me.caption_id.load(Ordering::SeqCst) == id {
                std::thread::sleep(Duration::from_millis(500));
            }
            if me.caption_id.load(Ordering::SeqCst) == id {
                me.hide_caption();
            }
        });
    }

    pub fn hide_caption(&self) {
        self.caption_id.fetch_add(1, Ordering::SeqCst);
        self.caption_len.store(0, Ordering::SeqCst);
        self.caption.hide();
        self.caption.update(|c, _| c.text.clear());
    }

    /// Show a problem for a few seconds, and log it.
    pub fn error(&self, note: impl Into<String>) {
        let note = note.into();
        eprintln!("coseat: {note}");
        self.listening.store(false, Ordering::SeqCst);
        let id = self.errors.fetch_add(1, Ordering::SeqCst) + 1;
        if self.seat_open() {
            self.seat.update(move |s, tx| {
                s.status = Status::Error;
                s.activity = note;
                tx.request_poll();
            });
        } else {
            self.pill.update(move |p, _| {
                p.status = Status::Error;
                p.note = note;
            });
            self.pill.show();
        }
        let me = self.clone();
        std::thread::spawn(move || {
            std::thread::sleep(Duration::from_secs(8));
            if me.errors.load(Ordering::SeqCst) == id {
                me.settle();
            }
        });
    }

    pub fn point(&self, x: f32, y: f32, w: f32, h: f32, label: String) {
        *self.live.look_at.lock().unwrap_or_else(|e| e.into_inner()) = Some(((x + w / 2.0, y + h / 2.0), Instant::now() + Duration::from_secs(5)));
        self.pointing.store(true, Ordering::SeqCst);
        pointer::show(&self.pointer, x, y, w, h, label);
    }

    pub fn pointing(&self) -> bool {
        self.pointing.load(Ordering::SeqCst)
    }

    pub fn clear_pointer(&self) {
        *self.live.look_at.lock().unwrap_or_else(|e| e.into_inner()) = None;
        self.pointing.store(false, Ordering::SeqCst);
        self.pointer.hide();
    }

    /// The desktop pointer moved: wake Seat if it's resting.
    pub fn pointer_moved(&self, x: f32, y: f32) {
        self.live.set_cursor(x, y);
        if self.seat_open() && self.live.resting.swap(false, Ordering::Relaxed) {
            self.seat.update(|_, tx| tx.request_poll());
        }
    }
}
