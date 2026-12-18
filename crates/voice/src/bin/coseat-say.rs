//! `coseat-say "text"`: speak aloud, or `--out file.wav` to save instead.

use std::sync::mpsc;
use std::time::Instant;

use anyhow::Result;
use coseat_voice::{Engine, SAMPLE_RATE, model_dir, sentences};

fn main() -> Result<()> {
    let mut args = std::env::args().skip(1).collect::<Vec<_>>();
    let out = match args.iter().position(|a| a == "--out") {
        Some(i) => {
            let path = args.remove(i + 1);
            args.remove(i);
            Some(path)
        }
        None => None,
    };
    let text = if args.is_empty() { std::io::read_to_string(std::io::stdin())? } else { args.join(" ") };

    let t = Instant::now();
    let mut voice = Engine::start(&model_dir(), std::env::var("COSEAT_THREADS").ok().and_then(|v| v.parse().ok()).unwrap_or(4))?;
    eprintln!("{:?} voice ready in {:.1}s", voice.kind(), t.elapsed().as_secs_f32());

    let (tx, rx) = mpsc::channel::<Vec<f32>>();
    let player = std::thread::spawn(move || -> Result<Vec<f32>> {
        let mut all = Vec::new();
        let sink = if out.is_none() {
            let stream = rodio::DeviceSinkBuilder::open_default_sink()?;
            let sink = rodio::Player::connect_new(stream.mixer());
            Some((stream, sink))
        } else {
            None
        };
        for chunk in rx {
            if let Some((_, s)) = &sink {
                s.append(rodio::buffer::SamplesBuffer::new(std::num::NonZero::new(1).unwrap(), std::num::NonZero::new(SAMPLE_RATE).unwrap(), chunk.clone()));
            }
            all.extend(chunk);
        }
        if let Some((_, s)) = sink {
            s.sleep_until_end();
        }
        Ok(all)
    });

    let start = Instant::now();
    let mut audio_secs = 0.0;
    for (i, s) in sentences(&text).iter().enumerate() {
        let wav = voice.synthesize(s)?;
        audio_secs += wav.len() as f32 / SAMPLE_RATE as f32;
        if i == 0 {
            eprintln!("first audio after {:.2}s", start.elapsed().as_secs_f32());
        }
        tx.send(wav)?;
    }
    drop(tx);
    let gen_secs = start.elapsed().as_secs_f32();
    eprintln!("{audio_secs:.1}s of audio generated in {gen_secs:.1}s ({:.1}x real time)", audio_secs / gen_secs);
    let all = player.join().expect("player thread")?;

    if let Some(path) = args_out_path() {
        let spec = hound::WavSpec { channels: 1, sample_rate: SAMPLE_RATE, bits_per_sample: 32, sample_format: hound::SampleFormat::Float };
        let mut w = hound::WavWriter::create(&path, spec)?;
        all.iter().try_for_each(|&s| w.write_sample(s))?;
        w.finalize()?;
        eprintln!("wrote {path}");
    }
    Ok(())
}

fn args_out_path() -> Option<String> {
    let a: Vec<String> = std::env::args().collect();
    a.iter().position(|x| x == "--out").and_then(|i| a.get(i + 1).cloned())
}
