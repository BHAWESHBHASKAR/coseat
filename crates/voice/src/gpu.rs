//! Engine choice: the MLX helper on Apple Silicon, the ONNX CPU voice everywhere else.

use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};

use anyhow::{Context, Result, bail};

use crate::Voice;

const HELPER: &str = include_str!("../mlx_helper.py");

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum EngineKind {
    Gpu,
    Cpu,
}

pub enum Engine {
    Gpu(Helper),
    Cpu(Box<Voice>),
}

impl Engine {
    /// GPU on Apple Silicon when `uv` is available, unless `COSEAT_VOICE_ENGINE=cpu`; CPU otherwise.
    pub fn start(dir: &Path, threads: usize) -> Result<Self> {
        let want_gpu = cfg!(all(target_os = "macos", target_arch = "aarch64"))
            && std::env::var("COSEAT_VOICE_ENGINE").as_deref() != Ok("cpu");
        if want_gpu {
            match Helper::spawn(dir) {
                Ok(h) => return Ok(Self::Gpu(h)),
                Err(e) => eprintln!("GPU voice unavailable, using CPU: {e:#}"),
            }
        }
        Ok(Self::Cpu(Box::new(Voice::load(dir, threads)?)))
    }

    pub fn kind(&self) -> EngineKind {
        match self {
            Self::Gpu(_) => EngineKind::Gpu,
            Self::Cpu(_) => EngineKind::Cpu,
        }
    }

    pub fn synthesize(&mut self, text: &str) -> Result<Vec<f32>> {
        let mut all = Vec::new();
        self.stream(text, &mut |chunk| {
            all.extend_from_slice(&chunk);
            true
        })?;
        Ok(all)
    }

    /// Speak `text`, handing audio to `chunk` as soon as it exists. Return false from `chunk`
    /// to stop early. The GPU engine streams within a sentence; the CPU one per sentence.
    pub fn stream(&mut self, text: &str, chunk: &mut dyn FnMut(Vec<f32>) -> bool) -> Result<()> {
        match self {
            Self::Gpu(h) => h.stream(text, chunk),
            Self::Cpu(v) => {
                for s in crate::sentences(text) {
                    if !chunk(v.synthesize(&s)?) {
                        break;
                    }
                }
                Ok(())
            }
        }
    }
}

pub struct Helper {
    child: Child,
    stdin: ChildStdin,
    stdout: BufReader<ChildStdout>,
}

fn find_uv() -> Option<PathBuf> {
    let home = std::env::var_os("HOME").map(PathBuf::from);
    let mut dirs: Vec<PathBuf> = std::env::var_os("PATH").map(|p| std::env::split_paths(&p).collect()).unwrap_or_default();
    dirs.extend(home.map(|h| h.join(".local/bin")));
    dirs.extend(["/opt/homebrew/bin", "/usr/local/bin"].map(PathBuf::from));
    dirs.into_iter().map(|d| d.join("uv")).find(|p| p.is_file())
}

impl Helper {
    fn spawn(dir: &Path) -> Result<Self> {
        let uv = find_uv().context("uv not found")?;
        std::fs::create_dir_all(dir)?;
        let script = dir.join("mlx_helper.py");
        if std::fs::read_to_string(&script).ok().as_deref() != Some(HELPER) {
            std::fs::write(&script, HELPER)?;
        }
        let hf = dir.parent().unwrap_or(dir).join("hf");
        let mut child = Command::new(uv)
            .args(["run", "-q", "--script"])
            .arg(&script)
            .env("HF_HOME", hf)
            .env("HF_HUB_DISABLE_PROGRESS_BARS", "1")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(if std::env::var_os("COSEAT_DEBUG").is_some() { Stdio::inherit() } else { Stdio::null() })
            .spawn()
            .context("start MLX helper")?;
        let stdin = child.stdin.take().context("helper stdin")?;
        let mut stdout = BufReader::new(child.stdout.take().context("helper stdout")?);
        let mut line = String::new();
        stdout.read_line(&mut line)?;
        if !line.contains("\"ready\"") {
            let _ = child.kill();
            bail!("MLX helper did not start (said {:?})", line.trim());
        }
        Ok(Self { child, stdin, stdout })
    }

    fn stream(&mut self, text: &str, chunk: &mut dyn FnMut(Vec<f32>) -> bool) -> Result<()> {
        let interval = std::env::var("COSEAT_STREAM_INTERVAL").ok().and_then(|v| v.parse::<f32>().ok()).unwrap_or(1.0);
        writeln!(self.stdin, "{{\"text\":{},\"interval\":{interval}}}", json_string(text))?;
        self.stdin.flush()?;
        // After a stop the rest of the reply is still read, so the pipe stays in step.
        let mut wanted = true;
        loop {
            let mut header = String::new();
            if self.stdout.read_line(&mut header)? == 0 {
                bail!("MLX helper exited");
            }
            if header.contains("\"error\"") {
                bail!("MLX helper: {}", header.trim());
            }
            if header.contains("\"done\"") {
                return Ok(());
            }
            let n: usize = header
                .split("\"samples\":")
                .nth(1)
                .and_then(|r| r.trim_start().split(|c: char| !c.is_ascii_digit()).next())
                .and_then(|d| d.parse().ok())
                .with_context(|| format!("bad helper header {header:?}"))?;
            let mut buf = vec![0u8; n * 4];
            self.stdout.read_exact(&mut buf)?;
            if wanted {
                wanted = chunk(buf.as_chunks::<4>().0.iter().map(|b| f32::from_le_bytes(*b)).collect());
            }
        }
    }
}

impl Drop for Helper {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn json_string(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 2);
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}
