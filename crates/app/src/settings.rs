//! The settings window, opened from the menu bar: which agent answers, voice or text, the
//! shortcuts, opening at login, what coseat needs and how to fix it, and what it remembers.

use rune::tok::{radius, space, type_};
use rune::{Color, Cx, El, ScrollSpec, TextStyle, Tx, canvas, col, el, row, text};

const CAPTION: TextStyle = TextStyle::new(11.5, 400.0);

use crate::Coseat;
use crate::brain::Kind;
use crate::mascot::{self, Mood, Pose};
use crate::pill::Status;

/// What the window shows; refreshed each time it opens.
#[derive(Default)]
pub struct Panel {
    pub agent: Option<Kind>,
    pub installed: Vec<(Kind, bool)>,
    pub text_mode: bool,
    pub dictation: bool,
    pub login: bool,
    pub login_note: &'static str,
    pub facts: Vec<(i64, String)>,
    pub checks: Vec<Check>,
    /// A short line saying what just happened, such as "Copied".
    pub note: String,
}

pub struct Check {
    pub key: &'static str,
    pub label: &'static str,
    /// None: coseat can't tell from here.
    pub ok: Option<bool>,
    pub detail: String,
    pub fix: Option<Fix>,
}

#[derive(Clone)]
pub enum Fix {
    /// Open a System Settings pane or a web page.
    Open(&'static str, &'static str),
    /// Copy a command to paste in a terminal.
    Copy(&'static str, String),
}

const ACCENT: u32 = 0x8F78D6;

fn accent() -> Color {
    Color::srgb(ACCENT)
}

const MIC_PANE: &str = "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone";
const AX_PANE: &str = "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility";
const INPUT_PANE: &str = "x-apple.systempreferences:com.apple.preference.security?Privacy_ListenEvent";
const SCREEN_PANE: &str = "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture";

/// Look at what coseat needs, cheaply: files and programs only.
pub fn checks() -> Vec<Check> {
    use crate::paths::find;
    let mut v = Vec::new();
    let reader = find("coseat");
    v.push(Check {
        key: "check-eyes",
        label: "Screen reader",
        ok: Some(reader.is_some()),
        detail: if reader.is_some() { "coseat can read your screen".into() } else { "Not installed".into() },
        fix: reader.is_none().then(|| Fix::Copy("Copy install command", "uv tool install git+https://github.com/BHAWESHBHASKAR/coseat".into())),
    });
    v.push(Check {
        key: "check-screen",
        label: "Screen Recording",
        ok: None,
        detail: "Needed by the app that runs coseat's screen reader".into(),
        fix: Some(Fix::Open("Open settings", SCREEN_PANE)),
    });
    let hex = find("hex");
    v.push(Check {
        key: "check-ears",
        label: "Speech to text",
        ok: Some(hex.is_some()),
        detail: if hex.is_some() { "Hex, on this Mac".into() } else { "Install the Hex app for speech".into() },
        fix: None,
    });
    let voice = coseat_voice::model_dir();
    let have_voice = voice.join("onnx").is_dir() || std::fs::read_dir(&voice).is_ok_and(|mut d| d.next().is_some());
    v.push(Check {
        key: "check-voice",
        label: "Voice",
        ok: have_voice.then_some(true),
        detail: if have_voice { "Chatterbox Turbo, on this Mac".into() } else { "Downloads 0.7 GB the first time it speaks".into() },
        fix: None,
    });
    v.push(Check { key: "check-mic", label: "Microphone", ok: None, detail: "Allow coseat to hear you".into(), fix: Some(Fix::Open("Open settings", MIC_PANE)) });
    v.push(Check {
        key: "check-ax",
        label: "Accessibility",
        ok: None,
        detail: "Lets dictation type for you".into(),
        fix: Some(Fix::Open("Open settings", AX_PANE)),
    });
    v
}

/// Fill the panel from the app's current state.
pub fn refresh(s: &mut Coseat) {
    let Some(p) = s.parts.clone() else { return };
    let login = rune::login_item_status();
    s.panel = Panel {
        agent: p.brain.agent(),
        installed: Kind::ALL.into_iter().map(|k| (k, k.installed())).collect(),
        text_mode: p.ui.text_mode(),
        dictation: s.dictate_id.is_some(),
        login: login.is_enabled(),
        login_note: match login {
            rune::LoginItemStatus::RequiresApproval => "Needs your approval in System Settings › General › Login Items",
            s if !s.is_supported() => "Available when coseat runs as an app",
            _ => "",
        },
        facts: p.memory.list().unwrap_or_default(),
        checks: Vec::new(),
        note: String::new(),
    };
    // Off the UI thread: a file check can wait on a macOS permission prompt.
    let (keys_ok, dictating) = (s.shortcut_errors.is_empty(), s.dictate_id.is_some());
    let Some(handle) = s.handle.clone() else { return };
    std::thread::spawn(move || {
        let c = {
            let mut c = checks();
            c.insert(
                0,
                Check {
                    key: "check-keys",
                    label: "Shortcuts",
                    ok: Some(keys_ok),
                    detail: if keys_ok { "⌘⌘, ⌥⌥ and ⌃⌥Space are ready".into() } else { "Allow coseat in Input Monitoring, then quit and reopen it".into() },
                    fix: (!keys_ok).then_some(Fix::Open("Open settings", INPUT_PANE)),
                },
            );
            let hex_running = std::process::Command::new("pgrep").args(["-xq", "Hex"]).status().is_ok_and(|st| st.success());
            if hex_running && dictating {
                c.insert(
                    1,
                    Check {
                        key: "check-hex-keys",
                        label: "Two dictation apps",
                        ok: Some(false),
                        detail: "Hex is running and may also listen to ⌥⌥: turn off Dictate above, or change Hex's shortcut".into(),
                        fix: None,
                    },
                );
            }
            c
        };
        handle.update(move |s, _| s.panel.checks = c);
    });
}

/// Sample contents for headless snapshots (`COSEAT_SETTINGS_DEMO=1`).
pub fn demo() -> Panel {
    Panel {
        agent: Some(Kind::Claude),
        installed: vec![(Kind::Claude, true), (Kind::Codex, true), (Kind::Antigravity, false)],
        text_mode: false,
        dictation: true,
        login: true,
        login_note: "",
        facts: vec![(1, "Their name is Sam".into()), (2, "Learning Figma for a new job".into()), (3, "Likes short, one-step answers".into())],
        checks: checks(),
        note: "Claude Code answers from now on".into(),
    }
}

fn card(t: &rune::tok::Theme, key: &str, title: &str, rows: Vec<El>) -> El {
    let hair = 1.0;
    let mut c = col().key("card").padding(space::S1).fill(t.card).radius(radius::LG).border(hair, t.card_border);
    for (i, r) in rows.into_iter().enumerate() {
        if i > 0 {
            c = c.child(el().key(format!("sep{i}")).h(hair).mx(space::S3).fill(t.separator).a11y_hidden());
        }
        c = c.child(r);
    }
    col().key(key).gap(space::S2).child(text(title).key("header").font(type_::SECTION).color(t.text_secondary).ml(space::S3)).child(c)
}

fn line(t: &rune::tok::Theme, key: impl Into<String>, label: impl Into<String>, detail: impl Into<String>, control: Option<El>) -> El {
    let (label, detail) = (label.into(), detail.into());
    let mut words = col().key("words").gap(2.0).grow(1.0).min_w(0.0).child(text(label.clone()).key("label").font(type_::BODY).color(t.text));
    if !detail.is_empty() {
        words = words.child(text(detail).key("detail").wrap().font(CAPTION).color(t.text_secondary));
    }
    row().key(key.into()).min_h(44.0).py(space::S2).px(space::S3).gap(space::S3).center_y().label(label).child(words).children(control)
}

fn button(t: &rune::tok::Theme, key: &'static str, label: impl Into<String>, primary: bool, f: impl Fn(&mut Coseat, &mut Tx) + 'static) -> El {
    let label = label.into();
    let (fill, ink) = if primary { (accent(), Color::WHITE) } else { (t.control_track, t.text) };
    row()
        .key(key)
        .role("button")
        .label(label.clone())
        .focusable(true)
        .h(28.0)
        .px(space::S3)
        .center()
        .radius(radius::MD)
        .fill(fill)
        .hover(if primary { Color::WHITE.alpha(0.12) } else { t.hover })
        .press(t.press)
        .on_press(f)
        .child(text(label).font(type_::LABEL).color(ink).a11y_hidden())
}

fn switch(t: &rune::tok::Theme, on: bool) -> El {
    let (w, h, k) = (38.0, 22.0, 18.0);
    let inset = (h - k) / 2.0;
    el().key("switch")
        .size(w, h)
        .radius(h / 2.0)
        .fill(if on { accent() } else { t.control_off })
        .motion(rune::tok::motion::SNAPPY)
        .a11y_hidden()
        .child(el().key("knob").size(k, k).absolute(if on { w - k - inset } else { inset }, inset).radius(k / 2.0).fill(t.knob))
}

fn toggle_row(t: &rune::tok::Theme, key: &'static str, label: &str, detail: &str, on: bool, f: fn(&mut Coseat, &mut Tx)) -> El {
    line(t, key, label, detail, Some(switch(t, on))).role("switch").checked(on).focusable(true).radius(radius::MD).hover(t.hover).on_press(f)
}

/// A row of choices, the chosen one filled.
fn choices(t: &rune::tok::Theme, key: &'static str, items: Vec<(&'static str, String, bool, bool)>, pick: fn(&mut Coseat, &str, &mut Tx)) -> El {
    let mut r = row().key(key).role("radiogroup").gap(2.0).padding(2.0).radius(radius::MD).fill(t.control_track);
    for (id, name, chosen, enabled) in items {
        let mut seg = row()
            .key(id)
            .role("radio")
            .label(name.clone())
            .checked(chosen)
            .h(26.0)
            .px(space::S3)
            .center()
            .radius(radius::SM)
            .fill(if chosen { accent() } else { Color::TRANSPARENT })
            .child(text(name).font(type_::LABEL).color(if chosen { Color::WHITE } else if enabled { t.text } else { t.text_secondary.alpha(0.5) }).a11y_hidden());
        if enabled && !chosen {
            seg = seg.focusable(true).hover(t.hover).on_press(move |s: &mut Coseat, tx: &mut Tx| pick(s, id, tx));
        }
        r = r.child(seg);
    }
    r
}

fn keycap(t: &rune::tok::Theme, k: &str) -> El {
    row().key("keycap").h(24.0).px(space::S2).center().radius(radius::SM).border(1.0, t.card_border).fill(t.bg).child(text(k.to_string()).font(type_::LABEL).color(t.text))
}

fn pick_agent(s: &mut Coseat, id: &str, _: &mut Tx) {
    let (Some(p), Some(kind)) = (s.parts.clone(), Kind::from_id(id)) else { return };
    s.panel.note = match p.brain.set_agent(kind) {
        Ok(()) => format!("{} answers from now on", kind.name()),
        Err(e) => format!("{e:#}"),
    };
    s.panel.agent = p.brain.agent();
}

fn pick_mode(s: &mut Coseat, id: &str, _: &mut Tx) {
    let Some(p) = s.parts.clone() else { return };
    p.ui.set_text_mode(id == "text");
    s.panel.text_mode = p.ui.text_mode();
}

fn flip_dictation(s: &mut Coseat, _: &mut Tx) {
    let on = s.dictate_id.is_none();
    crate::set_dictation(s, on);
    s.panel.dictation = s.dictate_id.is_some();
}

fn flip_login(s: &mut Coseat, _: &mut Tx) {
    let target = !s.panel.login;
    match rune::set_login_item(target) {
        Ok(status) => {
            s.panel.login = status.is_enabled();
            s.panel.note = if s.panel.login { "coseat opens when you log in".into() } else { "coseat won't open at login".into() };
        }
        Err(e) => s.panel.note = format!("Couldn't change that: {e}"),
    }
}

fn run_fix(s: &mut Coseat, fix: &Fix) {
    match fix {
        Fix::Open(_, url) => {
            let _ = std::process::Command::new("open").arg(url).spawn();
        }
        Fix::Copy(_, cmd) => {
            use std::io::Write;
            let copied = std::process::Command::new("pbcopy")
                .stdin(std::process::Stdio::piped())
                .spawn()
                .and_then(|mut c| {
                    c.stdin.take().map(|mut i| i.write_all(cmd.as_bytes())).transpose()?;
                    c.wait()
                })
                .is_ok_and(|st| st.success());
            s.panel.note = if copied { "Copied: paste it in Terminal".into() } else { cmd.clone() };
        }
    }
}

fn forget(s: &mut Coseat, id: i64) {
    let Some(p) = s.parts.clone() else { return };
    if p.memory.forget(id).unwrap_or(false) {
        s.panel.note = "Forgotten".into();
    }
    s.panel.facts = p.memory.list().unwrap_or_default();
}

fn forget_all(s: &mut Coseat, _: &mut Tx) {
    let Some(p) = s.parts.clone() else { return };
    s.panel.note = match p.memory.clear() {
        Ok(n) => format!("Forgot {n} things"),
        Err(e) => format!("{e:#}"),
    };
    s.panel.facts = p.memory.list().unwrap_or_default();
}

pub fn view(s: &Coseat, cx: &mut Cx<Coseat>) -> El {
    let dark = cx.system_dark();
    let t = rune::tok::theme(dark);
    let tr = &t;
    let pn = &s.panel;

    let face = Pose { status: Status::Idle, mood: Mood::Happy, t: 0.5, mic: 0.0, mouth: 0.0, gaze: (0.15, 0.1), bounce: 0.0 };
    let agent_line = match pn.agent {
        Some(k) => format!("Answering with {}", k.name()),
        None => "No agent installed".into(),
    };
    let header = row()
        .key("hero")
        .gap(space::S3)
        .center_y()
        .px(space::S3)
        .child(canvas(mascot::draw(&face, 64.0)).key("face").size(64.0, 64.0))
        .child(
            col()
                .key("title")
                .gap(2.0)
                .child(text("coseat").font(TextStyle::new(22.0, 650.0)).color(t.text))
                .child(text(agent_line).key("agent-line").font(CAPTION).color(t.text_secondary)),
        );

    let agents: Vec<_> = pn.installed.iter().map(|&(k, ok)| (k.id(), k.name().to_string(), pn.agent == Some(k), ok)).collect();
    let missing: Vec<&str> = pn.installed.iter().filter(|(_, ok)| !ok).map(|(k, _)| k.name()).collect();
    let brain = card(
        tr,
        "brain",
        "Brain",
        vec![
            line(tr, "agent", "Agent", if missing.is_empty() { String::new() } else { format!("Not installed: {}", missing.join(", ")) }, Some(choices(tr, "agents", agents, pick_agent))),
            line(
                tr,
                "answers",
                "Answers",
                "Spoken aloud, or shown in the middle of the screen",
                Some(choices(tr, "modes", vec![("voice", "Voice".into(), !pn.text_mode, true), ("text", "Text".into(), pn.text_mode, true)], pick_mode)),
            ),
        ],
    );

    let shortcuts = card(
        tr,
        "shortcuts",
        "Shortcuts",
        vec![
            line(tr, "sc-ask", "Ask coseat", "Double-tap and hold Command, speak, let go. Tap twice quickly for hands-free.", Some(keycap(tr, "⌘ ⌘"))),
            toggle_row(tr, "sc-dictate", "Dictate with ⌥ ⌥", "Double-tap Option to type what you say. Turn off if another app uses it, such as Hex.", pn.dictation, flip_dictation),
            line(tr, "sc-quick", "Ask without Seat", "Hold, speak, let go", Some(keycap(tr, "⌃ ⌥ Space"))),
            line(tr, "sc-stop", "Stop", "While coseat listens, thinks, talks or points", Some(keycap(tr, "Esc"))),
        ],
    );

    let general = card(tr, "general", "General", vec![toggle_row(tr, "login", "Open at login", pn.login_note, pn.login, flip_login)]);

    let mut check_rows = Vec::new();
    for c in &pn.checks {
        let (mark, color) = match c.ok {
            Some(true) => ("✓", Color::srgb(0x3FA66B)),
            Some(false) => ("!", Color::srgb(0xD9534F)),
            None => ("·", t.text_secondary),
        };
        let fix = c.fix.clone().map(|f| {
            let label = match &f {
                Fix::Open(l, _) | Fix::Copy(l, _) => *l,
            };
            button(tr, c.key, label, c.ok == Some(false), move |s: &mut Coseat, _: &mut Tx| run_fix(s, &f))
        });
        let status = row().key("mark").size(22.0, 22.0).center().radius(11.0).fill(color.alpha(0.15)).child(text(mark).font(type_::LABEL).color(color));
        check_rows.push(row().key(format!("row-{}", c.key)).gap(space::S2).center_y().pl(space::S2).child(status).child(line(tr, c.key, c.label, c.detail.clone(), fix).grow(1.0)));
    }
    let health = card(tr, "health", "What coseat needs", check_rows);

    let mut memory_rows: Vec<El> = pn
        .facts
        .iter()
        .map(|(id, fact)| {
            let id = *id;
            line(tr, format!("fact-{id}"), fact.clone(), "", Some(button(tr, "forget", "Forget", false, move |s: &mut Coseat, _: &mut Tx| forget(s, id))))
        })
        .collect();
    if memory_rows.is_empty() {
        memory_rows.push(line(tr, "no-facts", "Nothing yet", "coseat remembers things you tell it, such as your name or the apps you use", None));
    } else {
        memory_rows.push(row().key("forget-all-row").px(space::S3).py(space::S2).justify_end().child(button(tr, "forget-all", "Forget everything", false, forget_all)));
    }
    let memory = card(tr, "memory", "What coseat remembers", memory_rows);

    let footer = row()
        .key("footer")
        .px(space::S3)
        .center_y()
        .justify_between()
        .child(text(pn.note.clone()).key("note").font(CAPTION).color(accent()))
        .child(button(tr, "quit", "Quit coseat", false, |_, tx: &mut Tx| tx.quit()));

    let insets = cx.chrome_insets();
    col()
        .key("window")
        .role("window")
        .fill(t.bg)
        .child(row().key("titlebar").h(38.0).w_full().pl(insets.leading.max(space::S3)).center_y().window_drag())
        .child(
            col()
                .key("content")
                .grow(1.0)
                .min_h(0.0)
                .scroll(ScrollSpec::default())
                .px(space::S6)
                .pb(space::S6)
                .gap(space::S6)
                .child(header)
                .child(brain)
                .child(shortcuts)
                .child(general)
                .child(health)
                .child(memory)
                .child(footer),
        )
}
