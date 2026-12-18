//! The voice thread: loads the engine on first use, streams speech as it's made (the first sound
//! comes about half a second after a sentence arrives), and unloads when idle. While audio plays
//! it reports the loudness, which moves Seat's mouth.

use std::num::NonZero;
use std::sync::atomic::Ordering;
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, Sender};
use std::time::{Duration, Instant};

use coseat_voice::{Engine, SAMPLE_RATE, model_dir, open_output_watched};
use rodio::Source;

use crate::seat::Live;
use crate::ui::Ui;

/// Drop the model after this long without speaking, so an idle coseat holds no model memory.
const UNLOAD_AFTER: Duration = Duration::from_secs(5 * 60);
const THREADS: usize = 4;
/// How often to check on playing audio.
const TICK: Duration = Duration::from_millis(30);

pub enum VoiceCmd {
    /// Load the model now, while the user is still talking.
    Warm,
    /// Speak `text` unless a newer turn started. The sender counted it in `pending_speech`.
    Say { epoch: u64, text: String },
}

pub fn spawn(ui: Ui) -> Sender<VoiceCmd> {
    let (tx, rx) = mpsc::channel();
    std::thread::Builder::new().name("coseat-voice".into()).spawn(move || run(&rx, &ui)).expect("voice thread");
    tx
}

/// Queue `text` for the voice as part of turn `epoch`.
pub fn say(voice: &Sender<VoiceCmd>, ui: &Ui, epoch: u64, text: String) {
    ui.pending_speech.fetch_add(1, Ordering::SeqCst);
    if voice.send(VoiceCmd::Say { epoch, text }).is_err() {
        ui.pending_speech.fetch_sub(1, Ordering::SeqCst);
    }
}

/// Audio on its way to the speaker, measuring its loudness for Seat's mouth.
struct Meter {
    samples: std::vec::IntoIter<f32>,
    live: Live,
    sum: f32,
    n: u32,
}

/// 20 ms windows.
const WINDOW: u32 = SAMPLE_RATE / 50;

impl Iterator for Meter {
    type Item = f32;

    fn next(&mut self) -> Option<f32> {
        let s = self.samples.next();
        match s {
            Some(v) => {
                self.sum += v * v;
                self.n += 1;
                if self.n == WINDOW {
                    let rms = (self.sum / WINDOW as f32).sqrt();
                    self.live.set_mouth((rms * 6.0).clamp(0.0, 1.0).powf(0.7));
                    self.sum = 0.0;
                    self.n = 0;
                }
            }
            None => self.live.set_mouth(0.0),
        }
        s
    }
}

impl Source for Meter {
    fn current_span_len(&self) -> Option<usize> {
        None
    }

    fn channels(&self) -> rodio::ChannelCount {
        NonZero::new(1).expect("mono")
    }

    fn sample_rate(&self) -> rodio::SampleRate {
        NonZero::new(SAMPLE_RATE).expect("rate")
    }

    fn total_duration(&self) -> Option<Duration> {
        None
    }
}

/// Chatterbox failed to start this recently: use the system voice rather than retrying.
const RETRY_AFTER: Duration = Duration::from_secs(60);

fn load(engine: &mut Option<Engine>, ui: &Ui, failed: &mut Option<Instant>) -> bool {
    if engine.is_some() {
        return true;
    }
    if std::env::var("COSEAT_VOICE_ENGINE").as_deref() == Ok("system") || failed.is_some_and(|t| t.elapsed() < RETRY_AFTER) {
        return false;
    }
    let t = Instant::now();
    match Engine::start(&model_dir(), THREADS) {
        Ok(e) => {
            eprintln!("coseat: {:?} voice ready in {:.1}s", e.kind(), t.elapsed().as_secs_f32());
            *engine = Some(e);
            true
        }
        Err(e) => {
            if failed.is_none() {
                ui.error(format!("Voice failed to start ({e}); using the Mac's voice"));
            }
            *failed = Some(Instant::now());
            false
        }
    }
}

/// The operating system's own voice, when Chatterbox can't run. Returns when done or stopped.
fn system_say(ui: &Ui, epoch: u64, text: &str) {
    let words = crate::ui::plain(text);
    if words.is_empty() || !cfg!(target_os = "macos") {
        return;
    }
    let Ok(mut child) = std::process::Command::new("say").arg(&words).spawn() else { return };
    ui.audible.store(true, Ordering::SeqCst);
    ui.settle();
    let mut tick = 0u32;
    while matches!(child.try_wait(), Ok(None)) {
        if epoch != ui.epoch() {
            let _ = child.kill();
            break;
        }
        tick += 1;
        ui.live.set_mouth(if tick.is_multiple_of(3) { 0.15 } else { 0.55 });
        std::thread::sleep(Duration::from_millis(80));
    }
    let _ = child.wait();
    ui.live.set_mouth(0.0);
    ui.audible.store(false, Ordering::SeqCst);
}

fn run(rx: &Receiver<VoiceCmd>, ui: &Ui) {
    let mut engine: Option<Engine> = None;
    let mut failed: Option<Instant> = None;
    // Reopened on the current device whenever the old stream reports trouble.
    let broken = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
    let (mut _out, mut player) = match open_output_watched(broken.clone()) {
        Ok(o) => {
            let p = rodio::Player::connect_new(o.mixer());
            (o, p)
        }
        Err(e) => {
            ui.error(format!("{e:#}"));
            return;
        }
    };
    let mut playing_epoch = 0;
    let mut last_spoke = Instant::now();
    loop {
        // While audio plays, wake often to notice it ending or being stopped.
        let wait = if player.empty() { UNLOAD_AFTER } else { TICK };
        match rx.recv_timeout(wait) {
            Ok(VoiceCmd::Warm) => {
                load(&mut engine, ui, &mut failed);
            }
            Ok(VoiceCmd::Say { epoch, text }) => {
                if player.empty() && broken.swap(false, Ordering::SeqCst) {
                    match open_output_watched(broken.clone()) {
                        Ok(o) => {
                            player = rodio::Player::connect_new(o.mixer());
                            _out = o;
                            eprintln!("coseat: audio output reopened on the current device");
                        }
                        Err(e) => eprintln!("coseat: could not reopen audio output: {e:#}"),
                    }
                }
                if epoch == ui.epoch() {
                    if load(&mut engine, ui, &mut failed) {
                        playing_epoch = epoch;
                        speak(engine.as_mut().expect("engine loaded"), &player, ui, epoch, &text);
                    } else {
                        eprintln!("coseat: speaking with the system voice: {text:?}");
                        system_say(ui, epoch, &text);
                    }
                    last_spoke = Instant::now();
                }
                ui.pending_speech.fetch_sub(1, Ordering::SeqCst);
                if player.empty() && !ui.audible.load(Ordering::SeqCst) {
                    ui.settle();
                }
            }
            Err(RecvTimeoutError::Timeout) => {}
            Err(RecvTimeoutError::Disconnected) => return,
        }
        if !player.empty() && playing_epoch != ui.epoch() {
            player.clear();
        }
        if player.empty() {
            ui.live.set_mouth(0.0);
            if ui.audible.swap(false, Ordering::SeqCst) {
                ui.settle();
            }
            if engine.is_some() && last_spoke.elapsed() >= UNLOAD_AFTER {
                engine = None;
                eprintln!("coseat: voice unloaded after idle");
            }
        }
    }
}

/// Queue `text` for playback as it's synthesized; returns once it's all queued, so the next
/// sentence can be made while this one plays.
fn speak(eng: &mut Engine, player: &rodio::Player, ui: &Ui, epoch: u64, text: &str) {
    let started = Instant::now();
    let mut first = true;
    let res = eng.stream(text, &mut |chunk| {
        if epoch != ui.epoch() {
            player.clear();
            return false;
        }
        if std::mem::take(&mut first) {
            eprintln!("coseat: speaking after {:.2}s: {text:?}", started.elapsed().as_secs_f32());
        }
        player.append(Meter { samples: chunk.into_iter(), live: ui.live.clone(), sum: 0.0, n: 0 });
        if !ui.audible.swap(true, Ordering::SeqCst) {
            ui.settle();
        }
        true
    });
    if let Err(e) = res {
        eprintln!("coseat: could not speak {text:?}: {e:#}");
    }
}
