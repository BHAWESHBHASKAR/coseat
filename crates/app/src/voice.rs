//! The voice thread: loads the engine on first use, speaks sentence by sentence, unloads when idle.

use std::num::NonZero;
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, Sender};
use std::time::Duration;

use coseat_voice::{Engine, SAMPLE_RATE, model_dir, open_output, sentences};
use rune::OverlayHandle;

use crate::pill::{Pill, Status};

/// Drop the model after this long without speaking, so an idle coseat holds no model memory.
const UNLOAD_AFTER: Duration = Duration::from_secs(5 * 60);
const THREADS: usize = 4;

pub enum VoiceCmd {
    Say(String),
    Stop,
}

pub fn spawn(pill: OverlayHandle<Pill>) -> Sender<VoiceCmd> {
    let (tx, rx) = mpsc::channel();
    std::thread::Builder::new()
        .name("coseat-voice".into())
        .spawn(move || run(&rx, &pill))
        .expect("voice thread");
    tx
}

fn status(pill: &OverlayHandle<Pill>, s: Status) {
    if s == Status::Idle {
        pill.hide();
    } else {
        pill.update(move |p, _| p.status = s);
        pill.show();
    }
}

fn run(rx: &Receiver<VoiceCmd>, pill: &OverlayHandle<Pill>) {
    let mut engine: Option<Engine> = None;
    let out = match open_output() {
        Ok(o) => o,
        Err(e) => {
            eprintln!("coseat: {e:#}");
            return;
        }
    };
    let player = rodio::Player::connect_new(out.mixer());
    loop {
        let cmd = match rx.recv_timeout(UNLOAD_AFTER) {
            Ok(c) => c,
            Err(RecvTimeoutError::Timeout) => {
                if engine.take().is_some() {
                    eprintln!("coseat: voice unloaded after idle");
                }
                continue;
            }
            Err(RecvTimeoutError::Disconnected) => return,
        };
        let text = match cmd {
            VoiceCmd::Stop => {
                player.clear();
                continue;
            }
            VoiceCmd::Say(t) => t,
        };
        if engine.is_none() {
            match Engine::start(&model_dir(), THREADS) {
                Ok(e) => {
                    eprintln!("coseat: {:?} voice ready", e.kind());
                    engine = Some(e);
                }
                Err(e) => {
                    eprintln!("coseat: voice failed to start: {e:#}");
                    status(pill, Status::Idle);
                    continue;
                }
            }
        }
        let eng = engine.as_mut().expect("engine loaded");
        let mut stopped = false;
        for s in sentences(&text) {
            if let Ok(VoiceCmd::Stop) = rx.try_recv() {
                player.clear();
                stopped = true;
                break;
            }
            match eng.synthesize(&s) {
                Ok(wav) => {
                    player.append(rodio::buffer::SamplesBuffer::new(
                        NonZero::new(1).expect("mono"),
                        NonZero::new(SAMPLE_RATE).expect("rate"),
                        wav,
                    ));
                    status(pill, Status::Speaking);
                }
                Err(e) => eprintln!("coseat: could not speak {s:?}: {e:#}"),
            }
        }
        if !stopped {
            player.sleep_until_end();
        }
        status(pill, Status::Idle);
    }
}
