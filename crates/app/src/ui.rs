//! What every part shares: the pill, the panel, the pointer, and the turn counter that cancels
//! stale work. With the panel open it shows coseat's state; otherwise the small pill does.
//! Dictation always uses the pill.

use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use rune::OverlayHandle;

use crate::ears::Purpose;
use crate::panel::Panel;
use crate::pill::{Pill, Status};
use crate::pointer::{self, Pointer};

/// The panel closes itself after this long with nothing happening.
const PANEL_IDLE_CLOSE: Duration = Duration::from_secs(120);

#[derive(Clone)]
pub struct Ui {
    pill: OverlayHandle<Pill>,
    pointer: OverlayHandle<Pointer>,
    panel: OverlayHandle<Panel>,
    panel_open: Arc<AtomicBool>,
    /// Bumped on every new question or stop: speech and answers from an older turn are dropped.
    epoch: Arc<AtomicU64>,
    pub thinking: Arc<AtomicBool>,
    /// Answers queued for the voice and not yet finished.
    pub pending_speech: Arc<AtomicUsize>,
    pub audible: Arc<AtomicBool>,
    listening: Arc<AtomicBool>,
    errors: Arc<AtomicU64>,
    last_active: Arc<Mutex<Instant>>,
}

impl Ui {
    pub fn new(pill: OverlayHandle<Pill>, pointer: OverlayHandle<Pointer>, panel: OverlayHandle<Panel>) -> Self {
        let me = Self {
            pill,
            pointer,
            panel,
            panel_open: Arc::default(),
            epoch: Arc::default(),
            thinking: Arc::default(),
            pending_speech: Arc::default(),
            audible: Arc::default(),
            listening: Arc::default(),
            errors: Arc::default(),
            last_active: Arc::new(Mutex::new(Instant::now())),
        };
        let watcher = me.clone();
        std::thread::spawn(move || {
            loop {
                std::thread::sleep(Duration::from_secs(5));
                if watcher.panel_open() && !watcher.busy() && watcher.idle_for() > PANEL_IDLE_CLOSE {
                    watcher.close_panel();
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

    fn busy(&self) -> bool {
        self.listening.load(Ordering::SeqCst)
            || self.thinking.load(Ordering::SeqCst)
            || self.audible.load(Ordering::SeqCst)
            || self.pending_speech.load(Ordering::SeqCst) > 0
    }

    pub fn epoch(&self) -> u64 {
        self.epoch.load(Ordering::SeqCst)
    }

    pub fn new_turn(&self) -> u64 {
        self.epoch.fetch_add(1, Ordering::SeqCst) + 1
    }

    pub fn panel_open(&self) -> bool {
        self.panel_open.load(Ordering::SeqCst)
    }

    pub fn open_panel(&self) {
        self.touch();
        if !self.panel_open.swap(true, Ordering::SeqCst) {
            self.pill.hide();
            self.panel.show();
            self.settle();
        }
    }

    pub fn close_panel(&self) {
        if self.panel_open.swap(false, Ordering::SeqCst) {
            self.panel.hide();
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
        if self.panel_open() {
            self.pill.hide();
            self.panel.update(move |p, tx| {
                p.status = status;
                if status != Status::Thinking {
                    p.activity.clear();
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
        if self.panel_open() {
            self.panel.update(move |p, _| p.level = l);
        }
    }

    /// What coseat is doing now, as the agent works.
    pub fn activity(&self, what: String) {
        eprintln!("coseat: {what}");
        self.touch();
        self.panel.update(move |p, _| p.activity = what);
    }

    pub fn heard(&self, text: String) {
        self.touch();
        self.panel.update(move |p, _| p.push(true, text));
    }

    pub fn reply(&self, text: String) {
        self.touch();
        self.panel.update(move |p, _| p.push(false, text));
    }

    /// Show a problem for a few seconds, and log it.
    pub fn error(&self, note: impl Into<String>) {
        let note = note.into();
        eprintln!("coseat: {note}");
        self.listening.store(false, Ordering::SeqCst);
        let id = self.errors.fetch_add(1, Ordering::SeqCst) + 1;
        if self.panel_open() {
            self.panel.update(move |p, tx| {
                p.status = Status::Error;
                p.activity = note;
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
        pointer::show(&self.pointer, x, y, w, h, label);
    }

    pub fn clear_pointer(&self) {
        self.pointer.hide();
    }
}
