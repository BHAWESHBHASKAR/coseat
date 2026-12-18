//! Chatterbox Turbo text-to-speech: Apple GPU through an MLX helper, else ONNX Runtime on the CPU.

mod gpu;
pub use gpu::{Engine, EngineKind};

use std::fs;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};

use anyhow::{Context, Result, bail};
use ort::session::Session;
use ort::session::builder::GraphOptimizationLevel;
use ort::value::{DynValue, Tensor};

pub const SAMPLE_RATE: u32 = 24_000;
/// coseat's voice: Chatterbox Turbo's own default speaker, so both engines sound the same.
const REFERENCE_WAV: &[u8] = include_bytes!("../assets/coseat-voice.wav");
const REFERENCE_CLIP: &str = "coseat-voice.wav";
const MODEL_REPO: &str = "ResembleAI/chatterbox-turbo-ONNX";
const START_SPEECH: i64 = 6561;
const STOP_SPEECH: i64 = 6562;
const SILENCE: i64 = 4299;
const LAYERS: usize = 24;
const KV_HEADS: usize = 16;
const HEAD_DIM: usize = 64;
const HIDDEN: usize = 1024;
const MAX_TOKENS: usize = 1024;
const REPETITION_PENALTY: f32 = 1.2;
const QUANT: &str = "q4";

/// Model files live here; downloaded once.
pub fn model_dir() -> PathBuf {
    let base = std::env::var_os("COSEAT_MODELS")
        .map(PathBuf::from)
        .or_else(prefs_models)
        .or_else(|| dirs_cache().map(|d| d.join("coseat").join("models")))
        .unwrap_or_else(|| PathBuf::from(".coseat-models"));
    base.join("chatterbox-turbo-q4")
}

/// The folder the coseat app's preferences name, for an app started from Finder.
fn prefs_models() -> Option<PathBuf> {
    let home = std::env::var_os("HOME").map(PathBuf::from)?;
    let prefs = if cfg!(target_os = "macos") { home.join("Library/Application Support/coseat/prefs.json") } else { home.join(".local/share/coseat/prefs.json") };
    let v: serde_json::Value = serde_json::from_slice(&fs::read(prefs).ok()?).ok()?;
    let dir = PathBuf::from(v["models"].as_str()?);
    dir.is_dir().then_some(dir)
}

fn dirs_cache() -> Option<PathBuf> {
    let home = std::env::var_os("HOME").map(PathBuf::from)?;
    Some(if cfg!(target_os = "macos") {
        home.join("Library/Caches")
    } else {
        std::env::var_os("XDG_CACHE_HOME").map_or_else(|| home.join(".cache"), PathBuf::from)
    })
}

fn download(repo: &str, file: &str, dest: &Path) -> Result<()> {
    if dest.exists() {
        return Ok(());
    }
    fs::create_dir_all(dest.parent().unwrap())?;
    let url = format!("https://huggingface.co/{repo}/resolve/main/{file}");
    eprintln!("downloading {file}");
    let mut res = ureq::get(&url).call().with_context(|| format!("GET {url}"))?;
    let part = dest.with_extension("part");
    let mut out = fs::File::create(&part)?;
    std::io::copy(&mut res.body_mut().as_reader(), &mut out)?;
    out.flush()?;
    fs::rename(part, dest)?;
    Ok(())
}

fn graph_name(name: &str) -> String {
    format!("{name}_{QUANT}.onnx")
}

/// Fetch everything the voice needs. Safe to call every start.
pub fn ensure_models(dir: &Path) -> Result<()> {
    for name in ["embed_tokens", "language_model", "conditional_decoder", "speech_encoder"] {
        let g = graph_name(name);
        download(MODEL_REPO, &format!("onnx/{g}"), &dir.join(&g))?;
        download(MODEL_REPO, &format!("onnx/{g}_data"), &dir.join(format!("{g}_data")))?;
    }
    download(MODEL_REPO, "tokenizer.json", &dir.join("tokenizer.json"))?;
    let clip = dir.join(REFERENCE_CLIP);
    if !clip.exists() {
        fs::write(&clip, REFERENCE_WAV)?;
    }
    Ok(())
}

fn session(env: &ort::environment::Environment, path: &Path, threads: usize) -> Result<Session> {
    let e = |e: ort::Error<_>| anyhow::anyhow!(e.to_string());
    Session::builder(env)?
        .with_optimization_level(GraphOptimizationLevel::Level3)
        .map_err(e)?
        .with_intra_threads(threads)
        .map_err(e)?
        .commit_from_file(path)
        .with_context(|| format!("load {}", path.display()))
}

/// A speaker, computed once from a reference clip and cached.
struct Speaker {
    cond: (Vec<i64>, Vec<f32>),
    prompt: (Vec<i64>, Vec<i64>),
    embeddings: (Vec<i64>, Vec<f32>),
    features: (Vec<i64>, Vec<f32>),
}

impl Speaker {
    fn from_clip(env: &ort::environment::Environment, encoder_path: &Path, clip: &Path, threads: usize) -> Result<Self> {
        let mut reader = hound::WavReader::open(clip)?;
        let spec = reader.spec();
        if spec.sample_rate != SAMPLE_RATE || spec.channels != 1 {
            bail!("reference clip must be 24 kHz mono, got {} Hz x{}", spec.sample_rate, spec.channels);
        }
        let samples: Vec<f32> = match spec.sample_format {
            hound::SampleFormat::Float => reader.samples::<f32>().collect::<Result<_, _>>()?,
            hound::SampleFormat::Int => {
                let scale = (1i64 << (spec.bits_per_sample - 1)) as f32;
                reader.samples::<i32>().map(|s| s.map(|v| v as f32 / scale)).collect::<Result<_, _>>()?
            }
        };
        let mut enc = session(env, encoder_path, threads)?;
        let n = samples.len();
        let out = enc.run(ort::inputs!["audio_values" => Tensor::from_array(([1usize, n], samples))?])?;
        let f = |k: &str| -> Result<(Vec<i64>, Vec<f32>)> {
            let (s, d) = out[k].try_extract_tensor::<f32>()?;
            Ok((s.to_vec(), d.to_vec()))
        };
        let (ps, pd) = out["audio_tokens"].try_extract_tensor::<i64>()?;
        Ok(Self {
            cond: f("audio_features")?,
            prompt: (ps.to_vec(), pd.to_vec()),
            embeddings: f("speaker_embeddings")?,
            features: f("speaker_features")?,
        })
    }

    fn save(&self, path: &Path) -> Result<()> {
        let mut w = Vec::new();
        let put_shape = |w: &mut Vec<u8>, s: &[i64]| {
            w.extend((s.len() as u32).to_le_bytes());
            s.iter().for_each(|d| w.extend(d.to_le_bytes()));
        };
        for (s, d) in [&self.cond, &self.embeddings, &self.features] {
            put_shape(&mut w, s);
            d.iter().for_each(|v| w.extend(v.to_le_bytes()));
        }
        put_shape(&mut w, &self.prompt.0);
        self.prompt.1.iter().for_each(|v| w.extend(v.to_le_bytes()));
        fs::write(path, w)?;
        Ok(())
    }

    fn load(path: &Path) -> Result<Self> {
        let mut buf = Vec::new();
        fs::File::open(path)?.read_to_end(&mut buf)?;
        let mut r = Cursor { buf: &buf, at: 0 };
        let cond = r.f32s()?;
        let embeddings = r.f32s()?;
        let features = r.f32s()?;
        let s = r.shape()?;
        let n: i64 = s.iter().product();
        let p = (0..n).map(|_| Ok(i64::from_le_bytes(r.take(8)?.try_into()?))).collect::<Result<_>>()?;
        Ok(Self { cond, prompt: (s, p), embeddings, features })
    }
}

struct Cursor<'a> {
    buf: &'a [u8],
    at: usize,
}

impl<'a> Cursor<'a> {
    fn take(&mut self, n: usize) -> Result<&'a [u8]> {
        let s = self.buf.get(self.at..self.at + n).context("speaker cache truncated")?;
        self.at += n;
        Ok(s)
    }
    fn shape(&mut self) -> Result<Vec<i64>> {
        let n = u32::from_le_bytes(self.take(4)?.try_into()?) as usize;
        (0..n).map(|_| Ok(i64::from_le_bytes(self.take(8)?.try_into()?))).collect()
    }
    fn f32s(&mut self) -> Result<(Vec<i64>, Vec<f32>)> {
        let s = self.shape()?;
        let n: i64 = s.iter().product();
        let d = (0..n).map(|_| Ok(f32::from_le_bytes(self.take(4)?.try_into()?))).collect::<Result<_>>()?;
        Ok((s, d))
    }
}

/// Loaded voice: three ONNX graphs, the tokenizer and one cached speaker.
pub struct Voice {
    embed: Session,
    lm: Session,
    decoder: Session,
    tokenizer: tokenizers::Tokenizer,
    speaker: Speaker,
}

impl Voice {
    /// Load from `dir`, downloading on first use. `threads` caps CPU use.
    pub fn load(dir: &Path, threads: usize) -> Result<Self> {
        ensure_models(dir)?;
        let env = ort::init().with_name("coseat-voice").build()?;
        let cache = dir.join("coseat-voice.speaker");
        let speaker = match Speaker::load(&cache) {
            Ok(s) => s,
            Err(_) => {
                let s = Speaker::from_clip(&env, &dir.join(graph_name("speech_encoder")), &dir.join(REFERENCE_CLIP), threads)?;
                s.save(&cache)?;
                s
            }
        };
        let tokenizer = tokenizers::Tokenizer::from_file(dir.join("tokenizer.json")).map_err(anyhow::Error::msg)?;
        Ok(Self {
            embed: session(&env, &dir.join(graph_name("embed_tokens")), threads)?,
            lm: session(&env, &dir.join(graph_name("language_model")), threads)?,
            decoder: session(&env, &dir.join(graph_name("conditional_decoder")), threads)?,
            tokenizer,
            speaker,
        })
    }

    fn embed(&mut self, ids: Vec<i64>) -> Result<(usize, Vec<f32>)> {
        let n = ids.len();
        let out = self.embed.run(ort::inputs!["input_ids" => Tensor::from_array(([1usize, n], ids))?])?;
        let (_, d) = out["inputs_embeds"].try_extract_tensor::<f32>()?;
        Ok((n, d.to_vec()))
    }

    /// Speak one passage; returns 24 kHz mono samples.
    pub fn synthesize(&mut self, text: &str) -> Result<Vec<f32>> {
        let ids: Vec<i64> = self
            .tokenizer
            .encode(text, true)
            .map_err(anyhow::Error::msg)?
            .get_ids()
            .iter()
            .map(|&i| i as i64)
            .collect();
        let (n_text, text_emb) = self.embed(ids)?;
        let n_cond = self.speaker.cond.0[1] as usize;
        let mut embeds = self.speaker.cond.1.clone();
        embeds.extend(text_emb);
        let mut seq = n_cond + n_text;
        let mut step_len = seq;
        let mut positions: Vec<i64> = (0..seq as i64).collect();

        let mut past: Vec<(String, DynValue)> = Vec::with_capacity(LAYERS * 2);
        for l in 0..LAYERS {
            for kv in ["key", "value"] {
                let empty = Tensor::<f32>::from_array(([1usize, KV_HEADS, 0, HEAD_DIM], Vec::<f32>::new()))?;
                past.push((format!("past_key_values.{l}.{kv}"), empty.into_dyn()));
            }
        }
        let prof = std::env::var_os("COSEAT_PROFILE").is_some();
        let (mut t_lm, mut t_emb, mut t_pick) = (0f32, 0f32, 0f32);
        let mut seen = vec![false; 6563];
        seen[START_SPEECH as usize] = true;
        let mut generated: Vec<i64> = vec![START_SPEECH];
        for _ in 0..MAX_TOKENS {
            let mut inputs: Vec<(std::borrow::Cow<'_, str>, ort::session::SessionInputValue<'_>)> = vec![
                ("inputs_embeds".into(), Tensor::from_array(([1usize, step_len, HIDDEN], embeds))?.into()),
                ("attention_mask".into(), Tensor::from_array(([1usize, seq], vec![1i64; seq]))?.into()),
                ("position_ids".into(), Tensor::from_array(([1usize, step_len], positions))?.into()),
            ];
            inputs.extend(past.drain(..).map(|(k, v)| (k.into(), v.into())));
            let t0 = std::time::Instant::now();
            let mut out = self.lm.run(inputs)?;
            t_lm += t0.elapsed().as_secs_f32();
            let t0 = std::time::Instant::now();
            let next = {
                let (shape, logits) = out["logits"].try_extract_tensor::<f32>()?;
                let vocab = shape[2] as usize;
                let last = &logits[logits.len() - vocab..];
                let mut best = (f32::NEG_INFINITY, 0i64);
                for (i, &v) in last.iter().enumerate() {
                    let v = if seen[i] {
                        if v < 0.0 { v * REPETITION_PENALTY } else { v / REPETITION_PENALTY }
                    } else {
                        v
                    };
                    if v > best.0 {
                        best = (v, i as i64);
                    }
                }
                best.1
            };
            t_pick += t0.elapsed().as_secs_f32();
            generated.push(next);
            if let Some(f) = seen.get_mut(next as usize) {
                *f = true;
            }
            if next == STOP_SPEECH {
                break;
            }
            for l in 0..LAYERS {
                for kv in ["key", "value"] {
                    let v = out.remove(format!("present.{l}.{kv}")).context("missing present kv")?;
                    past.push((format!("past_key_values.{l}.{kv}"), v));
                }
            }
            drop(out);
            let t0 = std::time::Instant::now();
            let (_, e) = self.embed(vec![next])?;
            t_emb += t0.elapsed().as_secs_f32();
            embeds = e;
            seq += 1;
            step_len = 1;
            positions = vec![seq as i64 - 1];
        }
        let t0 = std::time::Instant::now();
        let body = &generated[1..generated.len() - usize::from(generated.last() == Some(&STOP_SPEECH))];
        let mut tokens = self.speaker.prompt.1.clone();
        tokens.extend_from_slice(body);
        tokens.extend([SILENCE; 3]);
        let n = tokens.len();
        let sp = &self.speaker;
        let shape = |s: &[i64]| s.iter().map(|&d| d as usize).collect::<Vec<_>>();
        let out = self.decoder.run(ort::inputs![
            "speech_tokens" => Tensor::from_array(([1usize, n], tokens))?,
            "speaker_embeddings" => Tensor::from_array((shape(&sp.embeddings.0), sp.embeddings.1.clone()))?,
            "speaker_features" => Tensor::from_array((shape(&sp.features.0), sp.features.1.clone()))?,
        ])?;
        let (_, wav) = out["waveform"].try_extract_tensor::<f32>()?;
        if prof {
            eprintln!("  prompt {} + {} tokens: lm {t_lm:.2}s embed {t_emb:.2}s pick {t_pick:.2}s decode {:.2}s", self.speaker.prompt.1.len(), generated.len(), t0.elapsed().as_secs_f32());
        }
        Ok(wav.to_vec())
    }
}

/// Split text into sentences so speech can start before the whole answer is ready.
pub fn sentences(text: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut cur = String::new();
    let chars: Vec<char> = text.chars().collect();
    for (i, &c) in chars.iter().enumerate() {
        cur.push(c);
        let end = matches!(c, '.' | '!' | '?') && chars.get(i + 1).is_none_or(|n| n.is_whitespace());
        if end && cur.split_whitespace().count() >= 3 {
            out.push(cur.trim().to_string());
            cur.clear();
        }
    }
    if !cur.trim().is_empty() {
        match out.last_mut() {
            Some(last) if cur.split_whitespace().count() < 3 => {
                last.push(' ');
                last.push_str(cur.trim());
            }
            _ => out.push(cur.trim().to_string()),
        }
    }
    out
}

/// Open the default speakers. Some devices (Bluetooth headphones) reject rodio's default
/// 2048-sample buffer, so smaller fixed sizes are tried next.
pub fn open_output() -> Result<rodio::MixerDeviceSink> {
    open_output_watched(std::sync::Arc::default())
}

/// Like [`open_output`], and sets `broken` when the stream reports a problem, such as the
/// system switching output device (headphones connecting, or a Bluetooth headset changing mode
/// when a mic opens). The stream may then be playing at the wrong rate: reopen it.
pub fn open_output_watched(broken: std::sync::Arc<std::sync::atomic::AtomicBool>) -> Result<rodio::MixerDeviceSink> {
    let on_error = move |e: rodio::cpal::Error| {
        eprintln!("audio output: {e}");
        broken.store(true, std::sync::atomic::Ordering::SeqCst);
    };
    let mut last = None;
    for frames in [None, Some(1024), Some(512), Some(256)] {
        let opened = rodio::DeviceSinkBuilder::from_default_device().and_then(|b| {
            let b = b.with_error_callback(on_error.clone());
            match frames {
                Some(f) => b.with_buffer_size(rodio::cpal::BufferSize::Fixed(f)).open_stream(),
                None => b.open_stream(),
            }
        });
        match opened {
            Ok(s) => return Ok(s),
            Err(e) => last = Some(e),
        }
    }
    Err(anyhow::anyhow!("no audio output: {last:?}"))
}
