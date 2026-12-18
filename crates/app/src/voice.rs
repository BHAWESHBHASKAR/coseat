//! The voice thread: loads the engine on first use, speaks sentence by sentence, unloads when idle.

use std::num::NonZero;
use std::sync::atomic::Ordering;
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, Sender};
use std::time::Duration;

use coseat_voice::{Engine, SAMPLE_RATE, model_dir, open_output, sentences};

use crate::ui::Ui;

/// Drop the model after this long without speaking, so an idle coseat holds no model memory.
const UNLOAD_AFTER: Duration = Duration::from_secs(5 * 60);
const THREADS: usize = 4;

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

fn load(engine: &mut Option<Engine>, ui: &Ui) -> bool {
    if engine.is_some() {
        return true;
    }
    match Engine::start(&model_dir(), THREADS) {
        Ok(e) => {
            eprintln!("coseat: {:?} voice ready", e.kind());
            *engine = Some(e);
            true
        }
        Err(e) => {
            ui.error(format!("Voice failed to start: {e}"));
            false
        }
    }
}

fn run(rx: &Receiver<VoiceCmd>, ui: &Ui) {
    let mut engine: Option<Engine> = None;
    let out = match open_output() {
        Ok(o) => o,
        Err(e) => {
            ui.error(format!("{e:#}"));
            return;
        }
    };
    let player = rodio::Player::connect_new(out.mixer());
    loop {
        let (epoch, text) = match rx.recv_timeout(UNLOAD_AFTER) {
            Ok(VoiceCmd::Warm) => {
                load(&mut engine, ui);
                continue;
            }
            Ok(VoiceCmd::Say { epoch, text }) => (epoch, text),
            Err(RecvTimeoutError::Timeout) => {
                if engine.take().is_some() {
                    eprintln!("coseat: voice unloaded after idle");
                }
                continue;
            }
            Err(RecvTimeoutError::Disconnected) => return,
        };
        if epoch == ui.epoch() && load(&mut engine, ui) {
            speak(engine.as_mut().expect("engine loaded"), &player, ui, epoch, &text);
        }
        ui.pending_speech.fetch_sub(1, Ordering::SeqCst);
        ui.audible.store(false, Ordering::SeqCst);
        ui.settle();
    }
}

fn speak(eng: &mut Engine, player: &rodio::Player, ui: &Ui, epoch: u64, text: &str) {
    for s in sentences(text) {
        if epoch != ui.epoch() {
            break;
        }
        match eng.synthesize(&s) {
            Ok(wav) if epoch == ui.epoch() => {
                player.append(rodio::buffer::SamplesBuffer::new(
                    NonZero::new(1).expect("mono"),
                    NonZero::new(SAMPLE_RATE).expect("rate"),
                    wav,
                ));
                if !ui.audible.swap(true, Ordering::SeqCst) {
                    ui.settle();
                }
            }
            Ok(_) => break,
            Err(e) => eprintln!("coseat: could not speak {s:?}: {e:#}"),
        }
    }
    while !player.empty() {
        if epoch != ui.epoch() {
            player.clear();
            break;
        }
        std::thread::sleep(Duration::from_millis(40));
    }
}
