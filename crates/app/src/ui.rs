//! What every part shares: the pill, the pointer, and the turn counter that cancels stale work.

use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::time::Duration;

use rune::OverlayHandle;

use crate::pill::{Pill, Status};
use crate::pointer::{self, Pointer};

#[derive(Clone)]
pub struct Ui {
    pill: OverlayHandle<Pill>,
    pointer: OverlayHandle<Pointer>,
    /// Bumped on every hotkey press: speech and answers from an older turn are dropped.
    epoch: Arc<AtomicU64>,
    pub thinking: Arc<AtomicBool>,
    /// Answers queued for the voice and not yet finished.
    pub pending_speech: Arc<AtomicUsize>,
    pub audible: Arc<AtomicBool>,
    errors: Arc<AtomicU64>,
}

impl Ui {
    pub fn new(pill: OverlayHandle<Pill>, pointer: OverlayHandle<Pointer>) -> Self {
        Self {
            pill,
            pointer,
            epoch: Arc::default(),
            thinking: Arc::default(),
            pending_speech: Arc::default(),
            audible: Arc::default(),
            errors: Arc::default(),
        }
    }

    pub fn epoch(&self) -> u64 {
        self.epoch.load(Ordering::SeqCst)
    }

    pub fn new_turn(&self) -> u64 {
        self.epoch.fetch_add(1, Ordering::SeqCst) + 1
    }

    pub fn set(&self, status: Status) {
        self.errors.fetch_add(1, Ordering::SeqCst);
        if status == Status::Idle {
            self.pill.hide();
        } else {
            self.pill.update(move |p, _| p.status = status);
            self.pill.show();
        }
    }

    /// Show what the app is doing now, from the flags.
    pub fn settle(&self) {
        if self.audible.load(Ordering::SeqCst) {
            self.set(Status::Speaking);
        } else if self.thinking.load(Ordering::SeqCst) || self.pending_speech.load(Ordering::SeqCst) > 0 {
            self.set(Status::Thinking);
        } else {
            self.set(Status::Idle);
        }
    }

    /// Show a problem for a few seconds, and log it.
    pub fn error(&self, note: impl Into<String>) {
        let note = note.into();
        eprintln!("coseat: {note}");
        let id = self.errors.fetch_add(1, Ordering::SeqCst) + 1;
        self.pill.update(move |p, _| {
            p.status = Status::Error;
            p.note = note;
        });
        self.pill.show();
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
