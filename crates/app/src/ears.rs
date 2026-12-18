//! Ears: record the microphone, then transcribe with Hex's local model.
//!
//! Held: records until `Stop`. Hands-free: records until the speaker goes quiet, `Stop`, or a
//! time limit. Mic levels go to the UI while recording.

use std::process::Command;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, Sender};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use anyhow::{Context, Result, anyhow};
use rodio::cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use rodio::cpal::{self, SampleFormat};

use crate::ui::Ui;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Purpose {
    /// Type what was said into the focused app.
    Dictate,
    /// Ask coseat.
    Ask,
}

pub enum EarsCmd {
    Start { purpose: Purpose, hands_free: bool },
    /// Finish and transcribe.
    Stop,
    /// Finish and throw it away.
    Cancel,
    /// Keep recording after the key comes up, until the speaker goes quiet.
    HandsFree,
}

/// Shorter than this is a tap, not speech.
const MIN_SECONDS: f32 = 0.4;
/// Hands-free ends after this much quiet following speech.
const QUIET_END: Duration = Duration::from_millis(1300);
/// Hands-free gives up if nobody speaks this long.
const NO_SPEECH: Duration = Duration::from_secs(8);
const MAX_RECORDING: Duration = Duration::from_secs(120);

#[derive(Clone)]
pub struct Ears {
    tx: Sender<EarsCmd>,
    recording: Arc<AtomicBool>,
}

impl Ears {
    pub fn send(&self, cmd: EarsCmd) {
        let _ = self.tx.send(cmd);
    }

    pub fn recording(&self) -> bool {
        self.recording.load(Ordering::SeqCst)
    }
}

pub fn spawn(ui: Ui, heard: impl Fn(Purpose, String) + Send + 'static) -> Ears {
    let (tx, rx) = mpsc::channel();
    let recording = Arc::new(AtomicBool::new(false));
    let flag = recording.clone();
    std::thread::Builder::new()
        .name("coseat-ears".into())
        .spawn(move || run(&rx, &ui, &flag, &heard))
        .expect("ears thread");
    Ears { tx, recording }
}

fn run(rx: &Receiver<EarsCmd>, ui: &Ui, recording: &AtomicBool, heard: &dyn Fn(Purpose, String)) {
    while let Ok(cmd) = rx.recv() {
        let EarsCmd::Start { purpose, hands_free } = cmd else { continue };
        recording.store(true, Ordering::SeqCst);
        let result = record(rx, ui, hands_free);
        recording.store(false, Ordering::SeqCst);
        ui.done_listening(purpose);
        let (samples, rate) = match result {
            Ok(Some(r)) => r,
            Ok(None) => {
                ui.settle();
                continue;
            }
            Err(e) => {
                ui.error(format!("Microphone: {e:#}"));
                continue;
            }
        };
        if (samples.len() as f32) < MIN_SECONDS * rate as f32 {
            ui.settle();
            continue;
        }
        if samples.iter().all(|s| s.abs() < 1e-4) {
            ui.error("No sound from the microphone: allow it in System Settings › Privacy › Microphone");
            continue;
        }
        match transcribe(&samples, rate) {
            Ok(text) if !text.trim().is_empty() => {
                if purpose == Purpose::Dictate {
                    eprintln!("coseat: dictated {} characters", text.trim().chars().count());
                }
                heard(purpose, text.trim().to_string());
            }
            Ok(_) if purpose == Purpose::Ask => ui.error("I didn't catch that"),
            Ok(_) => ui.settle(),
            Err(e) => ui.error(format!("{e:#}")),
        }
    }
}

fn rms(s: &[f32]) -> f32 {
    if s.is_empty() { 0.0 } else { (s.iter().map(|x| x * x).sum::<f32>() / s.len() as f32).sqrt() }
}

/// Record mono samples. `None` when cancelled or nobody spoke.
fn record(rx: &Receiver<EarsCmd>, ui: &Ui, mut hands_free: bool) -> Result<Option<(Vec<f32>, u32)>> {
    let device = cpal::default_host().default_input_device().ok_or_else(|| anyhow!("no input device"))?;
    let config = device.default_input_config()?;
    let rate = config.sample_rate();
    let channels = config.channels().max(1) as usize;
    let buf = Arc::new(Mutex::new(Vec::<f32>::new()));
    let err = |e| eprintln!("coseat: microphone error: {e}");
    let stream = match config.sample_format() {
        SampleFormat::F32 => {
            let b = buf.clone();
            device.build_input_stream(config.config(), move |d: &[f32], _: &_| push(&b, d.iter().copied(), channels), err, None)?
        }
        SampleFormat::I16 => {
            let b = buf.clone();
            device.build_input_stream(
                config.config(),
                move |d: &[i16], _: &_| push(&b, d.iter().map(|&s| f32::from(s) / 32768.0), channels),
                err,
                None,
            )?
        }
        other => return Err(anyhow!("unsupported sample format {other:?}")),
    };
    stream.play()?;
    let started = Instant::now();
    let window = (rate / 15) as usize;
    let mut floor = f32::MAX;
    let mut spoke_at: Option<Instant> = None;
    let mut last_loud = Instant::now();
    let keep = loop {
        match rx.recv_timeout(Duration::from_millis(66)) {
            Ok(EarsCmd::Stop) => break true,
            Ok(EarsCmd::Cancel) => break false,
            Ok(EarsCmd::HandsFree) => hands_free = true,
            Ok(EarsCmd::Start { .. }) | Err(RecvTimeoutError::Timeout) => {}
            Err(RecvTimeoutError::Disconnected) => break false,
        }
        let level = {
            let b = buf.lock().unwrap_or_else(|e| e.into_inner());
            rms(&b[b.len().saturating_sub(window)..])
        };
        ui.level(level);
        if started.elapsed() < Duration::from_millis(250) {
            floor = floor.min(level.max(0.002));
            continue;
        }
        let loud = level > (floor * 3.0).max(0.012);
        if loud {
            last_loud = Instant::now();
            spoke_at.get_or_insert_with(Instant::now);
        }
        if started.elapsed() > MAX_RECORDING {
            break true;
        }
        if hands_free {
            match spoke_at {
                Some(_) if last_loud.elapsed() > QUIET_END => break true,
                None if started.elapsed() > NO_SPEECH => break false,
                _ => {}
            }
        }
    };
    drop(stream);
    ui.level(0.0);
    let samples = std::mem::take(&mut *buf.lock().unwrap_or_else(|e| e.into_inner()));
    Ok(keep.then_some((samples, rate)))
}

fn push(buf: &Mutex<Vec<f32>>, data: impl Iterator<Item = f32>, channels: usize) {
    let data: Vec<f32> = data.collect();
    let mut b = buf.lock().unwrap_or_else(|e| e.into_inner());
    b.extend(data.chunks(channels).map(|f| f.iter().sum::<f32>() / f.len() as f32));
}

/// Hex transcribes a file with its local model; the file lives only for the call.
pub fn transcribe(samples: &[f32], rate: u32) -> Result<String> {
    let hex = crate::paths::find("hex").ok_or_else(|| anyhow!("Speech needs the Hex app (its hex command)"))?;
    let path = crate::paths::data_dir().join(format!("heard-{}.wav", std::process::id()));
    let spec = hound::WavSpec { channels: 1, sample_rate: rate, bits_per_sample: 16, sample_format: hound::SampleFormat::Int };
    let mut w = hound::WavWriter::create(&path, spec)?;
    for s in samples {
        w.write_sample((s.clamp(-1.0, 1.0) * 32767.0) as i16)?;
    }
    w.finalize()?;
    let out = Command::new(hex).args(["transcribe", "--json"]).arg(&path).output();
    let _ = std::fs::remove_file(&path);
    let out = out.context("running hex")?;
    hex_reply(&out.stdout, &out.stderr, out.status.success())
}

/// Hex answers in JSON on stdout even when it fails; hearing nothing is not an error.
fn hex_reply(stdout: &[u8], stderr: &[u8], ok: bool) -> Result<String> {
    let v: serde_json::Value = match serde_json::from_slice(stdout) {
        Ok(v) => v,
        Err(_) if ok => return Err(anyhow!("Hex gave a reply coseat could not read")),
        Err(_) => {
            let why = String::from_utf8_lossy(stderr);
            let why = why.trim();
            return Err(anyhow!("Hex could not transcribe{}", if why.is_empty() { String::new() } else { format!(": {why}") }));
        }
    };
    match v["status"].as_str() {
        Some("transcript") | None if ok => Ok(fix_name(v["text"].as_str().unwrap_or_default())),
        _ if v["code"].as_str() == Some("no-speech") => Ok(String::new()),
        _ => Err(anyhow!("Hex could not transcribe: {}", v["message"].as_str().unwrap_or("no reason given"))),
    }
}

/// Speech models don't know the word "coseat".
fn fix_name(text: &str) -> String {
    let mut t = text.to_string();
    for wrong in ["Kosit", "kosit", "Cosit", "cosit", "Co-seat", "co-seat", "Co seat", "co seat", "Coset", "coset", "Cosette"] {
        t = t.replace(wrong, "coseat");
    }
    t
}

#[cfg(test)]
mod tests {
    use super::hex_reply;

    #[test]
    fn hex_replies() {
        let ok = br#"{"version":6,"status":"transcript","text":"Open Kosit"}"#;
        assert_eq!(hex_reply(ok, b"", true).unwrap(), "Open coseat");
        let none = br#"{"version":6,"status":"error","code":"no-speech","message":"no speech"}"#;
        assert_eq!(hex_reply(none, b"", false).unwrap(), "");
        let bad = br#"{"version":6,"status":"error","code":"model-missing","message":"no model"}"#;
        assert!(hex_reply(bad, b"", false).unwrap_err().to_string().contains("no model"));
        assert!(hex_reply(b"", b"crashed", false).unwrap_err().to_string().contains("crashed"));
    }
}
