//! The brain: the user's own agent (Claude Code, Codex or Antigravity), given coseat's eyes and
//! teach tools.
//!
//! Claude Code and Antigravity run as one long session fed over stdin, started when the hotkey
//! goes down so they're warm by the time the question is transcribed. Codex runs once per
//! question, resuming its thread. Antigravity can't be handed MCP servers for one session, so it
//! points and remembers with tags in its reply (`[point x,y,w,h label]`, `[remember: fact]`),
//! which coseat acts on and leaves out of what it says. Claude's words stream in token by token and each sentence goes to the voice (or
//! the caption) the moment it ends, so speech starts while the rest is still being written.

use std::io::{BufRead, BufReader, Read, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::Ordering;
use std::sync::mpsc::Sender;
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use anyhow::{Context, Result, anyhow};
use serde_json::{Value, json};

use crate::memory::Memory;
use crate::ui::Ui;
use crate::voice::{self, VoiceCmd};

/// An idle agent is stopped after this long; the next question resumes its session.
const IDLE_STOP: Duration = Duration::from_secs(10 * 60);

const SYSTEM: &str = "You are coseat, a friendly tutor sitting next to the user at their computer. \
The user talks to you by voice and hears your replies through a text-to-speech voice, so:
- Reply in plain spoken English, one to three short sentences. No markdown, lists, emoji, URLs or code unless asked.
- Now and then, where a person naturally would, you may add [chuckle], [laugh] or [sigh].
How to teach:
- Look first: before answering anything about the screen, call the coseat see tool (mode tree) on the front window. Use screenshot or zoom only when the tree is not enough.
- Teach, don't do. Never click, type or change anything yourself; your tools only look and point.
- One step at a time: call point_at with the element's frame from see (its @x,y,w,h numbers) and a 2 to 4 word label, then say what to do in one breath. Then stop, so they can do it.
- When they say next or done, look again, check it worked, and give the next step. If what they need is not on screen, tell them how to get there.
- If a question is not about the screen, just answer it briefly.
Memory: messages may begin with what you remember about the user. Use it naturally. When you learn something lasting (their name, skill level, apps they use, goals, how they like to learn), call remember. Never store passwords, keys or private data.";

/// Added for Antigravity, which has no teach tools.
const TAGS: &str = "
You have no point_at, clear or remember tools. Instead write these tags in your reply; they are acted on and never read aloud:
- [point x,y,w,h label] circles the element whose frame from coseat see is @x,y,w,h, with a 2 to 4 word label. Example: [point 812,40,64,22 Click Share]
- [clear] removes the circle.
- [remember: fact] saves a lasting fact about the user.";

/// What Antigravity may use: coseat's eyes only.
const AGY_SETTINGS: &str = r#"{"permissions":{"allow":["mcp(coseat/see)","mcp(coseat/screenshot)","mcp(coseat/zoom)","mcp(coseat/get_context)"],"deny":["command(*)","write_file(*)","mcp(coseat/click)","mcp(coseat/type_text)","mcp(coseat/key)","mcp(coseat/act)","mcp(coseat/drag)","mcp(coseat/scroll)","mcp(coseat/move_mouse)","mcp(coseat/open_app)"]}}"#;

const CLAUDE_TOOLS: &[&str] = &[
    "mcp__coseat__see",
    "mcp__coseat__screenshot",
    "mcp__coseat__zoom",
    "mcp__coseat__get_context",
    "mcp__coseat-teach__point_at",
    "mcp__coseat-teach__clear",
    "mcp__coseat-teach__remember",
    "mcp__coseat-teach__forget",
    "mcp__coseat-teach__memories",
];

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Claude,
    Codex,
    Antigravity,
}

impl Kind {
    pub const ALL: [Kind; 3] = [Kind::Claude, Kind::Codex, Kind::Antigravity];

    pub fn id(self) -> &'static str {
        match self {
            Kind::Claude => "claude",
            Kind::Codex => "codex",
            Kind::Antigravity => "antigravity",
        }
    }

    pub fn name(self) -> &'static str {
        match self {
            Kind::Claude => "Claude Code",
            Kind::Codex => "Codex",
            Kind::Antigravity => "Antigravity",
        }
    }

    fn program(self) -> &'static str {
        match self {
            Kind::Claude => "claude",
            Kind::Codex => "codex",
            Kind::Antigravity => "agy",
        }
    }

    pub fn from_id(id: &str) -> Option<Kind> {
        Kind::ALL.into_iter().find(|k| k.id() == id)
    }

    /// Whether this agent's command is installed.
    pub fn installed(self) -> bool {
        crate::paths::find(self.program()).is_some()
    }

    /// Long-lived over stdin, rather than once per question.
    fn streams(self) -> bool {
        self != Kind::Codex
    }
}

struct Proc {
    child: Child,
    stdin: Option<ChildStdin>,
    id: u64,
}

struct Inner {
    agent: Option<(Kind, PathBuf)>,
    proc: Option<Proc>,
    next_id: u64,
    session: Option<String>,
    /// Questions sent and not yet answered.
    outstanding: usize,
    /// The turn (`Ui::epoch`) the current answer belongs to.
    turn: u64,
    last_used: Instant,
    stderr: Arc<Mutex<String>>,
}

#[derive(Clone)]
pub struct Brain {
    inner: Arc<Mutex<Inner>>,
    ui: Ui,
    voice: Sender<VoiceCmd>,
    memory: Arc<Memory>,
}

/// The agent asked for (`COSEAT_AGENT`, else the saved choice), else the first one installed.
fn pick_agent() -> Option<(Kind, PathBuf)> {
    let find = |k: Kind| crate::paths::find(k.program()).map(|p| (k, p));
    let wanted = std::env::var("COSEAT_AGENT").ok().or_else(crate::prefs::agent).and_then(|id| Kind::from_id(&id));
    match wanted {
        Some(k) => find(k),
        None => Kind::ALL.into_iter().find_map(find),
    }
}

impl Brain {
    pub fn new(ui: Ui, voice: Sender<VoiceCmd>, memory: Arc<Memory>) -> Self {
        let agent = pick_agent();
        match &agent {
            Some((k, p)) => eprintln!("coseat: brain is {k:?} ({})", p.display()),
            None => eprintln!("coseat: no agent found; install Claude Code or Codex"),
        }
        let me = Self {
            inner: Arc::new(Mutex::new(Inner {
                agent,
                proc: None,
                next_id: 0,
                session: None,
                outstanding: 0,
                turn: 0,
                last_used: Instant::now(),
                stderr: Arc::default(),
            })),
            ui,
            voice,
            memory,
        };
        let reaper = me.clone();
        std::thread::spawn(move || {
            loop {
                std::thread::sleep(Duration::from_secs(30));
                let mut g = reaper.lock();
                if g.proc.is_some() && g.outstanding == 0 && g.last_used.elapsed() > IDLE_STOP {
                    eprintln!("coseat: agent stopped after idle");
                    kill(&mut g);
                    g.outstanding = 0;
                }
            }
        });
        me
    }

    fn lock(&self) -> MutexGuard<'_, Inner> {
        self.inner.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn agent_name(&self) -> &'static str {
        self.agent().map_or("no agent", Kind::name)
    }

    pub fn agent(&self) -> Option<Kind> {
        self.lock().agent.as_ref().map(|(k, _)| *k)
    }

    /// Answer with another agent from the next question on, and keep that choice.
    pub fn set_agent(&self, kind: Kind) -> Result<()> {
        let path = crate::paths::find(kind.program()).ok_or_else(|| anyhow!("{} is not installed", kind.name()))?;
        crate::prefs::set_agent(kind.id());
        let mut g = self.lock();
        kill(&mut g);
        g.outstanding = 0;
        g.session = None;
        g.agent = Some((kind, path));
        self.ui.thinking.store(false, Ordering::SeqCst);
        eprintln!("coseat: brain is now {}", kind.name());
        Ok(())
    }

    /// Start the long-lived agent if there is one and it's not running.
    pub fn warm(&self) {
        let mut g = self.lock();
        let Some((kind, _)) = g.agent.clone() else { return };
        if kind.streams()
            && g.proc.is_none()
            && let Err(e) = self.spawn_streaming(&mut g, kind)
        {
            drop(g);
            self.ui.error(format!("{e:#}"));
        }
    }

    /// Stop the answer in progress.
    pub fn interrupt(&self) {
        let mut g = self.lock();
        if g.outstanding == 0 {
            return;
        }
        match g.agent {
            Some((Kind::Claude, _)) => {
                let msg = json!({"type": "control_request", "request_id": format!("coseat-{}", g.turn), "request": {"subtype": "interrupt"}});
                let sent = g.proc.as_mut().and_then(|p| p.stdin.as_mut()).is_some_and(|s| writeln!(s, "{msg}").and_then(|_| s.flush()).is_ok());
                if !sent {
                    kill(&mut g);
                    g.outstanding = 0;
                }
            }
            _ => {
                kill(&mut g);
                g.outstanding = 0;
            }
        }
        self.ui.thinking.store(g.outstanding > 0, Ordering::SeqCst);
    }

    pub fn ask(&self, question: String) {
        let mut g = self.lock();
        let Some((kind, _)) = g.agent.clone() else {
            drop(g);
            self.ui.error("No agent found: install Claude Code, Codex or Antigravity");
            return;
        };
        if kind == Kind::Codex && g.proc.is_some() {
            kill(&mut g);
            g.outstanding = 0;
        }
        self.ui.heard(&question);
        if !self.ui.text_mode() {
            let _ = self.voice.send(VoiceCmd::Warm);
        }
        let remembered = self.memory.brief();
        let mut message = String::new();
        if !remembered.is_empty() {
            message.push_str(&format!("What you remember about the user:\n{remembered}\n"));
        }
        message.push_str(&format!("The user said: {question}"));
        g.turn = self.ui.epoch();
        g.last_used = Instant::now();
        g.outstanding += 1;
        self.ui.thinking.store(true, Ordering::SeqCst);
        self.ui.settle();
        let sent = match kind {
            Kind::Codex => self.run_codex(&mut g, &message),
            _ => self.send_streaming(&mut g, kind, &message).or_else(|e| {
                eprintln!("coseat: agent restart ({e:#})");
                kill(&mut g);
                self.send_streaming(&mut g, kind, &message)
            }),
        };
        if let Err(e) = sent {
            g.outstanding = g.outstanding.saturating_sub(1);
            self.ui.thinking.store(g.outstanding > 0, Ordering::SeqCst);
            drop(g);
            self.ui.error(format!("{e:#}"));
        }
    }

    fn send_streaming(&self, g: &mut Inner, kind: Kind, message: &str) -> Result<()> {
        // A fresh Antigravity conversation learns how to teach from its first message.
        let fresh = g.proc.is_none() && g.session.is_none();
        if g.proc.is_none() {
            self.spawn_streaming(g, kind)?;
        }
        let stdin = g.proc.as_mut().and_then(|p| p.stdin.as_mut()).ok_or_else(|| anyhow!("agent has no input"))?;
        let msg = match kind {
            Kind::Antigravity => {
                let text = if fresh { format!("{SYSTEM}\n{TAGS}\n\n{message}") } else { message.to_string() };
                json!({"event": "user", "message": {"content": text}})
            }
            _ => json!({"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": message}]}}),
        };
        writeln!(stdin, "{msg}")?;
        stdin.flush()?;
        Ok(())
    }

    fn spawn_streaming(&self, g: &mut Inner, kind: Kind) -> Result<()> {
        match kind {
            Kind::Antigravity => self.spawn_agy(g),
            _ => self.spawn_claude(g),
        }
    }

    fn spawn_agy(&self, g: &mut Inner) -> Result<()> {
        let Some((_, agy)) = g.agent.clone() else { return Err(anyhow!("no agent")) };
        let mut cmd = Command::new(agy);
        cmd.current_dir(Self::workdir()?)
            .args(["--input-format", "stream-json", "--output-format", "stream-json", "--print=", "--settings", AGY_SETTINGS]);
        if let Some(s) = &g.session {
            cmd.args(["--conversation", s]);
        }
        self.start(g, cmd, Kind::Antigravity)
    }

    fn workdir() -> Result<PathBuf> {
        let dir = crate::paths::data_dir().join("agent");
        std::fs::create_dir_all(&dir)?;
        Ok(dir)
    }

    fn spawn_claude(&self, g: &mut Inner) -> Result<()> {
        let Some((_, claude)) = g.agent.clone() else { return Err(anyhow!("no agent")) };
        let coseat = crate::paths::find("coseat").ok_or_else(|| anyhow!("coseat's screen reader is missing: uv tool install git+https://github.com/BHAWESHBHASKAR/coseat"))?;
        let me = std::env::current_exe()?;
        let dir = Self::workdir()?;
        let mcp = dir.join("mcp.json");
        let config = json!({"mcpServers": {
            "coseat": {"command": coseat, "args": []},
            "coseat-teach": {"command": me, "args": ["teach-mcp"]},
        }});
        std::fs::write(&mcp, serde_json::to_vec_pretty(&config)?)?;
        let model = std::env::var("COSEAT_MODEL").unwrap_or_else(|_| "sonnet".into());
        let mut cmd = Command::new(claude);
        cmd.current_dir(&dir)
            .args(["-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--include-partial-messages"])
            .args(["--strict-mcp-config", "--mcp-config"])
            .arg(&mcp)
            .args(["--tools", "", "--allowedTools", &CLAUDE_TOOLS.join(",")])
            .args(["--append-system-prompt", SYSTEM, "--model", &model]);
        if let Some(s) = &g.session {
            cmd.args(["--resume", s]);
        }
        cmd.env_remove("CLAUDECODE");
        self.start(g, cmd, Kind::Claude)
    }

    fn run_codex(&self, g: &mut Inner, message: &str) -> Result<()> {
        let Some((_, codex)) = g.agent.clone() else { return Err(anyhow!("no agent")) };
        let me = std::env::current_exe()?;
        let mut cmd = Command::new(codex);
        cmd.current_dir(Self::workdir()?)
            .args(["exec", "--json", "--skip-git-repo-check", "--approve-for-me"])
            .arg("-c")
            .arg(format!("mcp_servers.coseat-teach.command={}", json!(me)))
            .args(["-c", "mcp_servers.coseat-teach.args=[\"teach-mcp\"]"]);
        let prompt = match &g.session {
            Some(s) => {
                cmd.args(["resume", s]);
                message.to_string()
            }
            None => format!("{SYSTEM}\n\n{message}"),
        };
        cmd.arg(prompt);
        self.start(g, cmd, Kind::Codex)
    }

    fn start(&self, g: &mut Inner, mut cmd: Command, kind: Kind) -> Result<()> {
        #[cfg(unix)]
        std::os::unix::process::CommandExt::process_group(&mut cmd, 0);
        let stdin = if kind.streams() { Stdio::piped() } else { Stdio::null() };
        let mut child = cmd.stdin(stdin).stdout(Stdio::piped()).stderr(Stdio::piped()).spawn().context("starting the agent")?;
        g.next_id += 1;
        let id = g.next_id;
        let stdout = child.stdout.take().expect("piped");
        let mut stderr = child.stderr.take().expect("piped");
        let tail = Arc::new(Mutex::new(String::new()));
        g.stderr = tail.clone();
        std::thread::spawn(move || {
            let mut buf = [0u8; 4096];
            while let Ok(n) = stderr.read(&mut buf) {
                if n == 0 {
                    break;
                }
                let mut t = tail.lock().unwrap_or_else(|e| e.into_inner());
                t.push_str(&String::from_utf8_lossy(&buf[..n]));
                if t.len() > 4000 {
                    let cut = t.len() - 2000;
                    let cut = (cut..t.len()).find(|&i| t.is_char_boundary(i)).unwrap_or(0);
                    t.drain(..cut);
                }
            }
        });
        let stdin = child.stdin.take();
        g.proc = Some(Proc { child, stdin, id });
        let me = self.clone();
        std::thread::Builder::new().name("coseat-brain".into()).spawn(move || me.read(stdout, id, kind))?;
        Ok(())
    }

    fn speak(&self, text: &str) {
        let turn = self.lock().turn;
        let (text, tags) = take_tags(text);
        if turn == self.ui.epoch() {
            for tag in tags {
                self.act(tag);
            }
        }
        let text = clean(&text);
        if turn == self.ui.epoch() && text.chars().any(char::is_alphanumeric) {
            eprintln!("coseat: says {text:?}");
            self.ui.reply(&text);
            if !self.ui.text_mode() {
                voice::say(&self.voice, &self.ui, turn, text);
            }
        }
    }

    fn act(&self, tag: Tag) {
        match tag {
            Tag::Point { x, y, w, h, label } => {
                self.doing("point_at", &json!({"label": label}));
                self.ui.point(x, y, w, h, label);
            }
            Tag::Clear => self.ui.clear_pointer(),
            Tag::Remember(fact) => {
                self.doing("remember", &json!({"fact": fact}));
                if let Err(e) = self.memory.add(&fact) {
                    eprintln!("coseat: could not remember: {e:#}");
                }
            }
        }
    }

    /// Show the agent's tool calls as plain activity, for the current turn only.
    fn doing(&self, tool: &str, input: &Value) {
        if self.lock().turn != self.ui.epoch() {
            return;
        }
        let tool = tool.rsplit("__").next().unwrap_or(tool);
        let what = match tool {
            "see" | "screenshot" => "Looking at your screen".to_string(),
            "zoom" => "Taking a closer look".to_string(),
            "get_context" => "Checking what changed".to_string(),
            "point_at" => match input["label"].as_str().filter(|l| !l.is_empty()) {
                Some(l) => format!("Pointing: {l}"),
                None => "Pointing it out".to_string(),
            },
            "clear" => "Clearing the pointer".to_string(),
            "remember" => format!("Remembering: {}", input["fact"].as_str().unwrap_or("that")),
            "forget" => "Forgetting that".to_string(),
            "memories" => "Checking my notes".to_string(),
            other => format!("Using {other}"),
        };
        self.ui.activity(what);
    }

    fn done(&self, error: Option<String>) {
        let mut g = self.lock();
        g.outstanding = g.outstanding.saturating_sub(1);
        g.last_used = Instant::now();
        let current = g.turn == self.ui.epoch();
        self.ui.thinking.store(g.outstanding > 0, Ordering::SeqCst);
        drop(g);
        match error {
            Some(e) if current => self.ui.error(explain(&e, self.agent())),
            _ => self.ui.settle(),
        }
    }

    fn read(&self, stdout: impl Read, id: u64, kind: Kind) {
        // Text streamed so far that doesn't end a sentence yet, and whether this message streamed.
        let mut pending = String::new();
        let mut streamed = false;
        for line in BufReader::new(stdout).lines() {
            let Ok(line) = line else { break };
            let Ok(v) = serde_json::from_str::<Value>(&line) else { continue };
            match (kind, v["type"].as_str().unwrap_or("")) {
                (Kind::Claude, "system") if v["subtype"] == "init" => {
                    self.lock().session = v["session_id"].as_str().map(String::from);
                }
                (Kind::Claude, "stream_event") => {
                    let ev = &v["event"];
                    match ev["type"].as_str().unwrap_or("") {
                        "message_start" => {
                            pending.clear();
                            streamed = false;
                        }
                        "content_block_delta" if ev["delta"]["type"] == "text_delta" => {
                            streamed = true;
                            pending.push_str(ev["delta"]["text"].as_str().unwrap_or(""));
                            while let Some(end) = sentence_end(&pending) {
                                let rest = pending.split_off(end);
                                self.speak(&pending);
                                pending = rest;
                            }
                        }
                        "content_block_stop" if !pending.trim().is_empty() => {
                            self.speak(&std::mem::take(&mut pending));
                        }
                        _ => {}
                    }
                }
                (Kind::Claude, "assistant") => {
                    for block in v["message"]["content"].as_array().into_iter().flatten() {
                        if block["type"] == "text" {
                            if !streamed {
                                self.speak(block["text"].as_str().unwrap_or(""));
                            }
                        } else if block["type"] == "tool_use" {
                            self.doing(block["name"].as_str().unwrap_or(""), &block["input"]);
                        }
                    }
                }
                (Kind::Claude, "result") => {
                    let failed = v["is_error"].as_bool().unwrap_or(false) && v["subtype"] != "error_during_execution";
                    self.done(failed.then(|| short(v["result"].as_str().unwrap_or("The agent failed"))));
                }
                (Kind::Antigravity, _) if v["event"] == "init" => {
                    self.lock().session = v["conversation_id"].as_str().map(String::from);
                }
                (Kind::Antigravity, _) if v["event"] == "step_update" => {
                    let step = &v["step_update"];
                    match step["step_type"].as_str().unwrap_or("") {
                        "agent_response" => {
                            pending.push_str(step["text_delta"].as_str().unwrap_or(""));
                            while let Some(end) = sentence_end(&pending) {
                                let rest = pending.split_off(end);
                                self.speak(&pending);
                                pending = rest;
                            }
                            if step["state"] == "DONE" && !pending.trim().is_empty() {
                                self.speak(&std::mem::take(&mut pending));
                            }
                        }
                        "tool" if step["state"] == "ACTIVE" => {
                            let info = &step["tool_info"];
                            match info["name"].as_str() {
                                Some("call_mcp_tool") => self.doing(info["parameters"]["ToolName"].as_str().unwrap_or(""), &info["parameters"]["Arguments"]),
                                Some(other) => self.doing(other, &Value::Null),
                                None => {}
                            }
                        }
                        _ => {}
                    }
                }
                (Kind::Antigravity, _) if v["event"] == "result" => {
                    let r = &v["result"];
                    if !pending.trim().is_empty() {
                        self.speak(&std::mem::take(&mut pending));
                    }
                    if let Some(id) = r["conversation_id"].as_str() {
                        self.lock().session = Some(id.to_string());
                    }
                    let failed = r["status"] != "SUCCESS";
                    self.done(failed.then(|| short(r["error"].as_str().filter(|e| !e.is_empty()).unwrap_or("Antigravity failed"))));
                }
                (Kind::Codex, "thread.started") => {
                    self.lock().session = v["thread_id"].as_str().map(String::from);
                }
                (Kind::Codex, "item.completed") if v["item"]["type"] == "agent_message" => {
                    self.speak(v["item"]["text"].as_str().unwrap_or(""));
                }
                (Kind::Codex, "item.started") if v["item"]["type"] == "mcp_tool_call" => {
                    self.doing(v["item"]["tool"].as_str().unwrap_or(""), &v["item"]["arguments"]);
                }
                (Kind::Codex, "turn.completed") => self.done(None),
                (Kind::Codex, "turn.failed" | "error") => {
                    let msg = v["error"]["message"].as_str().or(v["message"].as_str()).unwrap_or("Codex failed");
                    self.done(Some(short(msg)));
                }
                _ => {}
            }
        }
        // The agent exited: by idle stop, interrupt, or failure.
        let mut g = self.lock();
        if g.proc.as_ref().is_some_and(|p| p.id == id) {
            let tail = g.stderr.lock().unwrap_or_else(|e| e.into_inner()).trim().to_string();
            if let Some(mut p) = g.proc.take() {
                let _ = p.child.wait();
            }
            if g.outstanding > 0 {
                g.outstanding = 0;
                self.ui.thinking.store(false, Ordering::SeqCst);
                drop(g);
                let why = tail.lines().last().unwrap_or("no message").to_string();
                let agent = self.agent();
                self.ui.error(explain(&format!("The agent stopped: {}", short(&why)), agent));
            }
        }
    }
}

fn kill(g: &mut Inner) {
    if let Some(mut p) = g.proc.take() {
        drop(p.stdin.take());
        #[cfg(unix)]
        {
            let _ = Command::new("kill").args(["-TERM", &format!("-{}", p.child.id())]).stderr(Stdio::null()).status();
        }
        let _ = p.child.kill();
        std::thread::spawn(move || {
            let _ = p.child.wait();
        });
    }
}

/// Where the first whole sentence in `s` ends, if one does: after `.`, `!`, `?` or a line break
/// that's followed by more text.
fn sentence_end(s: &str) -> Option<usize> {
    let mut chars = s.char_indices().peekable();
    // Never inside a [tag].
    let mut depth = 0usize;
    while let Some((i, c)) = chars.next() {
        let next = chars.peek().map(|&(_, n)| n);
        match c {
            '[' => depth += 1,
            ']' => depth = depth.saturating_sub(1),
            _ => {}
        }
        let ends = depth == 0
            && match c {
                '\n' => true,
                '.' | '!' | '?' => next.is_some_and(char::is_whitespace),
                _ => false,
            };
        if ends && next.is_some() && s[..i].chars().any(char::is_alphanumeric) {
            return Some(i + c.len_utf8());
        }
    }
    None
}

#[derive(Debug, PartialEq)]
enum Tag {
    Point { x: f32, y: f32, w: f32, h: f32, label: String },
    Clear,
    Remember(String),
}

/// Pull `[point x,y,w,h label]`, `[clear]` and `[remember: fact]` out of a reply. Other bracketed
/// words, such as the voice's `[chuckle]`, stay.
fn take_tags(text: &str) -> (String, Vec<Tag>) {
    let mut out = String::with_capacity(text.len());
    let mut tags = Vec::new();
    let mut rest = text;
    while let Some(open) = rest.find('[') {
        let Some(close) = rest[open..].find(']').map(|c| open + c) else { break };
        let inner = rest[open + 1..close].trim();
        let lower = inner.to_ascii_lowercase();
        let tag = if lower == "clear" {
            Some(Tag::Clear)
        } else if let Some(fact) = lower.strip_prefix("remember").map(|_| inner["remember".len()..].trim_start_matches([':', ' ']).trim()) {
            (!fact.is_empty()).then(|| Tag::Remember(fact.to_string()))
        } else if lower.starts_with("point ") {
            let body = inner["point ".len()..].trim();
            let (nums, label) = body.split_once(char::is_whitespace).unwrap_or((body, ""));
            let n: Vec<f32> = nums.split(',').filter_map(|x| x.trim().parse().ok()).collect();
            (n.len() == 4).then(|| Tag::Point { x: n[0], y: n[1], w: n[2], h: n[3], label: label.trim().chars().take(40).collect() })
        } else {
            None
        };
        match tag {
            Some(t) => {
                tags.push(t);
                out.push_str(&rest[..open]);
            }
            None => out.push_str(&rest[..=close]),
        }
        rest = &rest[close + 1..];
    }
    out.push_str(rest);
    (out, tags)
}

/// Markdown and code marks read badly aloud.
fn clean(text: &str) -> String {
    let t: String = text.chars().filter(|c| !matches!(c, '*' | '#' | '`' | '_')).collect();
    t.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// Turn an agent's sign-in failure into the one thing to do about it.
fn explain(error: &str, agent: Option<Kind>) -> String {
    let e = error.to_ascii_lowercase();
    let signed_out = ["log in", "login", "logged out", "sign in", "authenticat", "api key", "unauthorized", "401"].iter().any(|w| e.contains(w));
    match agent {
        Some(k) if signed_out => format!("{} is signed out: run {} in Terminal and sign in", k.name(), k.program()),
        _ => error.to_string(),
    }
}

fn short(s: &str) -> String {
    let s = s.trim();
    if s.chars().count() > 90 { format!("{}…", s.chars().take(90).collect::<String>()) } else { s.to_string() }
}

#[cfg(test)]
mod tests {
    use super::{Tag, take_tags};

    #[test]
    fn tags_are_acted_on_and_not_spoken() {
        let (text, tags) = take_tags("Click Share [point 812,40,64,22 Click Share] up top. [chuckle] [remember: likes short answers][clear]");
        assert_eq!(text, "Click Share  up top. [chuckle] ");
        assert_eq!(
            tags,
            vec![
                Tag::Point { x: 812.0, y: 40.0, w: 64.0, h: 22.0, label: "Click Share".into() },
                Tag::Remember("likes short answers".into()),
                Tag::Clear,
            ]
        );
        let (text, tags) = take_tags("A [point 1,2] broken tag and [unclosed");
        assert_eq!(text, "A [point 1,2] broken tag and [unclosed");
        assert!(tags.is_empty());
    }
}
