//! Ears: record the microphone while the hotkey is held, then transcribe with Hex's local model.

use std::process::Command;
use std::sync::mpsc::{self, Receiver, Sender};
use std::sync::{Arc, Mutex};

use anyhow::{Context, Result, anyhow};
use rodio::cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use rodio::cpal::{self, SampleFormat};

use crate::ui::Ui;

pub enum EarsCmd {
    Start,
    Stop,
}

/// Shorter than this is a tap, not a question: it only stops coseat.
const MIN_SECONDS: f32 = 0.4;

pub fn spawn(ui: Ui, heard: impl Fn(String) + Send + 'static) -> Sender<EarsCmd> {
    let (tx, rx) = mpsc::channel();
    std::thread::Builder::new().name("coseat-ears".into()).spawn(move || run(&rx, &ui, &heard)).expect("ears thread");
    tx
}

fn run(rx: &Receiver<EarsCmd>, ui: &Ui, heard: &dyn Fn(String)) {
    while let Ok(cmd) = rx.recv() {
        if !matches!(cmd, EarsCmd::Start) {
            continue;
        }
        let (samples, rate) = match record(rx) {
            Ok(r) => r,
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
                eprintln!("coseat: heard {text:?}");
                heard(text);
            }
            Ok(_) => ui.settle(),
            Err(e) => ui.error(format!("{e:#}")),
        }
    }
}

/// Record mono samples until `Stop`.
fn record(rx: &Receiver<EarsCmd>) -> Result<(Vec<f32>, u32)> {
    let device = cpal::default_host().default_input_device().ok_or_else(|| anyhow!("no input device"))?;
    let config = device.default_input_config()?;
    let rate = config.sample_rate();
    let channels = config.channels().max(1) as usize;
    let buf = Arc::new(Mutex::new(Vec::<f32>::new()));
    let err = |e| eprintln!("coseat: microphone error: {e}");
    let stream = match config.sample_format() {
        SampleFormat::F32 => {
            let b = buf.clone();
            device.build_input_stream(
                config.config(),
                move |data: &[f32], _: &_| push(&b, data.iter().copied(), channels),
                err,
                None,
            )?
        }
        SampleFormat::I16 => {
            let b = buf.clone();
            device.build_input_stream(
                config.config(),
                move |data: &[i16], _: &_| push(&b, data.iter().map(|&s| f32::from(s) / 32768.0), channels),
                err,
                None,
            )?
        }
        other => return Err(anyhow!("unsupported sample format {other:?}")),
    };
    stream.play()?;
    while let Ok(cmd) = rx.recv() {
        if matches!(cmd, EarsCmd::Stop) {
            break;
        }
    }
    drop(stream);
    let samples = std::mem::take(&mut *buf.lock().unwrap_or_else(|e| e.into_inner()));
    Ok((samples, rate))
}

fn push(buf: &Mutex<Vec<f32>>, data: impl Iterator<Item = f32>, channels: usize) {
    let data: Vec<f32> = data.collect();
    let mut b = buf.lock().unwrap_or_else(|e| e.into_inner());
    b.extend(data.chunks(channels).map(|f| f.iter().sum::<f32>() / f.len() as f32));
}

/// Hex transcribes a file with its local model; the file lives only for the call.
fn transcribe(samples: &[f32], rate: u32) -> Result<String> {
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
    if !out.status.success() {
        return Err(anyhow!("Hex could not transcribe: {}", String::from_utf8_lossy(&out.stderr).trim()));
    }
    let v: serde_json::Value = serde_json::from_slice(&out.stdout).context("reading Hex's reply")?;
    Ok(fix_name(v["text"].as_str().unwrap_or_default()))
}

/// Speech models don't know the word "coseat".
fn fix_name(text: &str) -> String {
    let mut t = text.to_string();
    for wrong in ["Kosit", "kosit", "Cosit", "cosit", "Co-seat", "co-seat", "Co seat", "co seat", "Coset", "coset", "Cosette"] {
        t = t.replace(wrong, "coseat");
    }
    t
}
