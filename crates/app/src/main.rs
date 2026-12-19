//! coseat: a menu-bar tutor and dictation app.
//!
//! - **⌥⌥ Dictate:** double-tap Option and hold while you speak; the words are typed where
//!   your cursor is. Double-tap and let go for hands-free: it stops when you go quiet.
//! - **⌘⌘ coseat:** double-tap Command to bring up Seat, the mascot. Hold and speak, or let go
//!   for hands-free. It looks at your screen, circles where to go, and talks you through it.
//!   Double-tap again to stop it. Click Seat to talk; hover it to switch voice or text answers.
//! - **⌃⌥Space:** hold to ask without bringing up Seat.
//! - **Esc:** while coseat listens, thinks, talks or points, stops it. Only then: the rest of
//!   the time Esc belongs to your apps.
//!
//! Settings… in the menu bar picks the agent, voice or text, opening at login and the dictation
//! shortcut, checks what coseat needs, and lists what it remembers.
//! Answers are spoken, or in text mode shown in the middle of the screen.
//!
//! Commands on stdin, or from `coseat ctl <command>` while it runs, drive it without a
//! microphone: `ask <question>`, `say <text>`, `point x y w h [label]`, `clear`, `open`,
//! `close`, `mode voice|text`, `agent claude|codex|antigravity`, `settings`, `stop`, `quit`.
//! `coseat memory [forget N | clear]` lists or deletes what it remembers.
//! `coseat teach-mcp` is the MCP server the agent starts; it talks to the running app.

#![forbid(unsafe_code)]

mod brain;
mod caption;
mod ears;
mod mascot;
mod memory;
mod paths;
mod pill;
mod pointer;
mod prefs;
mod seat;
mod settings;
mod teach;
mod typer;
mod ui;
mod voice;

use std::io::BufRead;
use std::sync::Arc;
use std::sync::mpsc::{self, Sender};
use std::time::{Duration, Instant};

use rune::{App, AppHandle, AppSpec, GlobalShortcutEvent, Shortcut, ShortcutId, ShortcutModifier, ShortcutPhase, Tray, TrayEvent, TraySpec, Tx};

use crate::brain::Brain;
use crate::ears::{Ears, EarsCmd, Purpose};
use crate::memory::Memory;
use crate::seat::{Action, Live};
use crate::ui::Ui;
use crate::voice::VoiceCmd;

/// A double-tap released sooner than this means hands-free, not hold-to-talk.
const TAP: Duration = Duration::from_millis(450);

#[derive(Clone)]
pub(crate) struct Parts {
    pub ui: Ui,
    ears: Ears,
    voice: Sender<VoiceCmd>,
    pub brain: Brain,
    pub memory: Arc<Memory>,
}

#[derive(Default)]
pub(crate) struct Coseat {
    pub parts: Option<Parts>,
    pub handle: Option<AppHandle<Coseat>>,
    /// The ⌥⌥ registration while dictation is on.
    pub dictate_id: Option<ShortcutId>,
    dictate_key: Option<ShortcutModifier>,
    /// The settings window's contents.
    pub panel: settings::Panel,
    /// Shortcuts the system refused, as words for the settings window.
    pub shortcut_errors: Vec<String>,
    /// Keeps Seat's eyes on the pointer.
    pointer_watch: Option<rune::DesktopPointerSubscription>,
    /// When the current hold began, per shortcut.
    dictate_down: Option<Instant>,
    ask_down: Option<Instant>,
}

fn initial() -> Coseat {
    let mut s = Coseat::default();
    if std::env::var_os("COSEAT_SETTINGS_DEMO").is_some() {
        s.panel = settings::demo();
    }
    s
}

/// Turn the ⌥⌥ dictation shortcut on or off, and keep the choice.
pub(crate) fn set_dictation(s: &mut Coseat, on: bool) {
    let (Some(handle), Some(key)) = (s.handle.clone(), s.dictate_key) else { return };
    if on && s.dictate_id.is_none() {
        match handle.register_double_press_hold(key, on_dictate) {
            Ok(id) => s.dictate_id = Some(id),
            Err(e) => eprintln!("coseat: dictation shortcut unavailable: {e}"),
        }
    } else if !on && let Some(id) = s.dictate_id.take() {
        let _ = handle.unregister_shortcut(id);
    }
    crate::prefs::set_dictation(on);
}

/// Hold Esc only while there is something to stop, so it keeps working in every app otherwise.
fn watch_escape(handle: AppHandle<Coseat>, ui: Ui) {
    let esc: Shortcut = match "escape".parse() {
        Ok(k) => k,
        Err(e) => return eprintln!("coseat: Esc unavailable: {e}"),
    };
    std::thread::Builder::new()
        .name("coseat-esc".into())
        .spawn(move || {
            let mut id: Option<ShortcutId> = None;
            loop {
                std::thread::sleep(Duration::from_millis(120));
                let busy = ui.busy() || ui.pointing();
                if busy && id.is_none() {
                    id = handle
                        .register_shortcut(esc.clone(), |s: &mut Coseat, _: &mut Tx| {
                            if let Some(p) = &s.parts {
                                eprintln!("coseat: stopped with Esc");
                                stop(p);
                                p.ears.send(EarsCmd::Cancel);
                                p.ui.settle();
                            }
                        })
                        .map_err(|e| eprintln!("coseat: Esc unavailable: {e}"))
                        .ok();
                } else if !busy && let Some(i) = id.take() {
                    let _ = handle.unregister_shortcut(i);
                }
            }
        })
        .expect("esc thread");
}

/// Stop speech, pointing and the answer in progress; start a new turn.
fn stop(p: &Parts) {
    p.ui.new_turn();
    p.brain.interrupt();
    p.ui.clear_pointer();
}

fn start_ask(p: &Parts, hands_free: bool) {
    stop(p);
    p.ui.listening(Purpose::Ask);
    p.ears.send(EarsCmd::Start { purpose: Purpose::Ask, hands_free });
    if !p.ui.text_mode() {
        let _ = p.voice.send(VoiceCmd::Warm);
    }
    p.brain.warm();
}

fn start_dictation(p: &Parts) {
    p.ui.listening(Purpose::Dictate);
    p.ears.send(EarsCmd::Start { purpose: Purpose::Dictate, hands_free: false });
}

/// Key up: a long hold sends now; a quick double-tap keeps listening hands-free.
fn key_up(p: &Parts, down: Option<Instant>) {
    match down {
        Some(t) if t.elapsed() < TAP => p.ears.send(EarsCmd::HandsFree),
        Some(_) => p.ears.send(EarsCmd::Stop),
        None => {}
    }
}

fn on_dictate(s: &mut Coseat, ev: GlobalShortcutEvent, _: &mut Tx) {
    let Some(p) = s.parts.clone() else { return };
    match ev.phase {
        ShortcutPhase::Pressed if p.ears.recording() => {
            p.ears.send(EarsCmd::Stop);
            s.dictate_down = None;
        }
        ShortcutPhase::Pressed => {
            start_dictation(&p);
            s.dictate_down = Some(Instant::now());
        }
        ShortcutPhase::Released => key_up(&p, s.dictate_down.take()),
    }
}

fn on_coseat(s: &mut Coseat, ev: GlobalShortcutEvent, _: &mut Tx) {
    let Some(p) = s.parts.clone() else { return };
    match ev.phase {
        ShortcutPhase::Pressed if p.ears.recording() => {
            p.ears.send(EarsCmd::Stop);
            s.ask_down = None;
        }
        ShortcutPhase::Pressed => {
            p.ui.open_seat();
            start_ask(&p, false);
            s.ask_down = Some(Instant::now());
        }
        ShortcutPhase::Released => key_up(&p, s.ask_down.take()),
    }
}

/// ⌃⌥Space: hold to ask, without Seat.
fn on_quick_ask(s: &mut Coseat, ev: GlobalShortcutEvent, _: &mut Tx) {
    let Some(p) = s.parts.clone() else { return };
    match ev.phase {
        ShortcutPhase::Pressed => start_ask(&p, false),
        ShortcutPhase::Released => p.ears.send(EarsCmd::Stop),
    }
}

fn modifier(var: &str, default: ShortcutModifier) -> (ShortcutModifier, &'static str) {
    let m = match std::env::var(var).as_deref() {
        Ok("alt" | "option") => ShortcutModifier::Alt,
        Ok("right-alt" | "right-option") => ShortcutModifier::RightAlt,
        Ok("cmd" | "command") => ShortcutModifier::Super,
        Ok("right-cmd" | "right-command") => ShortcutModifier::RightSuper,
        Ok("ctrl" | "control") => ShortcutModifier::Ctrl,
        Ok("shift") => ShortcutModifier::Shift,
        _ => default,
    };
    let name = match m {
        ShortcutModifier::Alt | ShortcutModifier::LeftAlt => "⌥⌥",
        ShortcutModifier::RightAlt => "right ⌥⌥",
        ShortcutModifier::Super | ShortcutModifier::LeftSuper => "⌘⌘",
        ShortcutModifier::RightSuper => "right ⌘⌘",
        ShortcutModifier::Ctrl | ShortcutModifier::LeftCtrl | ShortcutModifier::RightCtrl => "⌃⌃",
        _ => "⇧⇧",
    };
    (m, name)
}

fn memory_cli(args: &[String]) -> anyhow::Result<()> {
    let m = Memory::open()?;
    match args.first().map(String::as_str) {
        Some("clear") => println!("Forgot {} facts.", m.clear()?),
        Some("forget") => {
            let id: i64 = args.get(1).and_then(|a| a.parse().ok()).ok_or_else(|| anyhow::anyhow!("usage: coseat memory forget N"))?;
            println!("{}", if m.forget(id)? { "Forgotten." } else { "No such memory." });
        }
        _ => {
            let b = m.brief();
            print!("{}", if b.is_empty() { "coseat remembers nothing yet.\n".to_string() } else { b });
        }
    }
    Ok(())
}

/// Run command lines from stdin and from `coseat ctl`.
fn commands(p: Parts, handle: AppHandle<Coseat>, lines: mpsc::Receiver<String>) {
    for line in lines {
        let line = line.trim().to_string();
        let (cmd, rest) = line.split_once(' ').unwrap_or((line.as_str(), ""));
        match cmd {
            "ask" if !rest.is_empty() => {
                stop(&p);
                p.brain.ask(rest.to_string());
            }
            "say" if !rest.is_empty() => voice::say(&p.voice, &p.ui, p.ui.epoch(), rest.to_string()),
            "point" => {
                let mut w = rest.split_whitespace();
                let n: Vec<f32> = w.by_ref().take(4).filter_map(|x| x.parse().ok()).collect();
                if n.len() == 4 {
                    p.ui.point(n[0], n[1], n[2], n[3], w.collect::<Vec<_>>().join(" "));
                } else {
                    eprintln!("coseat: point x y w h [label]");
                }
            }
            "clear" => p.ui.clear_pointer(),
            "open" => p.ui.open_seat(),
            "close" => p.ui.close_seat(),
            "mode" => match rest {
                "text" => p.ui.set_text_mode(true),
                "voice" => p.ui.set_text_mode(false),
                _ => p.ui.set_text_mode(!p.ui.text_mode()),
            },
            "listen" => {
                p.ui.open_seat();
                start_ask(&p, true);
            }
            "dictate" => {
                start_dictation(&p);
                p.ears.send(EarsCmd::HandsFree);
            }
            "stop" => {
                stop(&p);
                p.ears.send(EarsCmd::Cancel);
                p.ui.settle();
            }
            "agent" => match brain::Kind::from_id(rest) {
                Some(k) => {
                    if let Err(e) = p.brain.set_agent(k) {
                        p.ui.error(format!("{e:#}"));
                    }
                }
                None => eprintln!("coseat: agent claude|codex|antigravity"),
            },
            "settings" => {
                handle.update(|s, _| settings::refresh(s));
                handle.open();
                handle.focus();
            }
            "quit" => {
                handle.quit();
                std::thread::sleep(Duration::from_secs(2));
                std::process::exit(0);
            }
            "" => {}
            other => eprintln!("coseat: unknown command {other:?} (ask | say | point | clear | open | close | mode | agent | settings | listen | dictate | stop | quit)"),
        }
    }
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        Some("teach-mcp") => {
            if let Err(e) = teach::run_stdio() {
                eprintln!("coseat teach-mcp: {e:#}");
                std::process::exit(1);
            }
            return;
        }
        Some("ctl") => {
            if let Err(e) = teach::control(&args[1..].join(" ")) {
                eprintln!("coseat: {e:#}");
                std::process::exit(1);
            }
            return;
        }
        Some("memory") => {
            if let Err(e) = memory_cli(&args[1..]) {
                eprintln!("coseat: {e:#}");
                std::process::exit(1);
            }
            return;
        }
        _ => {}
    }
    let headless = rune::is_headless();
    if !headless && teach::running() {
        eprintln!("coseat is already running.");
        std::process::exit(0);
    }

    let (dictate_key, dictate_name) = modifier("COSEAT_DICTATE_KEY", ShortcutModifier::Alt);
    let (coseat_key, coseat_name) = modifier("COSEAT_KEY", ShortcutModifier::Super);
    let hint = format!("Hold {coseat_name} to talk · {dictate_name} to dictate");
    let mut app = App::new(AppSpec::<Coseat>::new("coseat", (560.0, 760.0), initial, settings::view))
        .keep_running()
        .windowless()
        .accessory()
        .allow_unmodified_shortcuts()
        .global_double_press_hold(coseat_key, on_coseat)
        .global_shortcut_hold("ctrl+alt+space", on_quick_ask);
    let pill = pill::install(&mut app);
    let pointer = pointer::install(&mut app);
    let caption = caption::install(&mut app);
    let live = Live::default();
    let seat = seat::install(&mut app, live.clone(), ui::saved_text_mode());
    let ui = Ui::new(pill, pointer, seat.clone(), caption, live);

    let mut tray_keep = None;
    if !headless {
        let memory = match Memory::open() {
            Ok(m) => Arc::new(m),
            Err(e) => {
                eprintln!("coseat: memory unavailable: {e:#}");
                std::process::exit(1);
            }
        };
        let (lines_tx, lines) = mpsc::channel::<String>();
        let stdin_lines = lines_tx.clone();
        std::thread::spawn(move || {
            for line in std::io::stdin().lock().lines().map_while(Result::ok) {
                if stdin_lines.send(line).is_err() {
                    break;
                }
            }
        });
        if let Err(e) = teach::serve(ui.clone(), memory.clone(), lines_tx) {
            eprintln!("coseat: cannot serve teach tools: {e:#}");
            std::process::exit(1);
        }
        let voice = voice::spawn(ui.clone());
        let brain = Brain::new(ui.clone(), voice.clone(), memory.clone());
        let (heard_brain, heard_ui) = (brain.clone(), ui.clone());
        let ears = ears::spawn(ui.clone(), move |purpose, text| match purpose {
            Purpose::Ask => heard_brain.ask(text),
            Purpose::Dictate => {
                if let Err(e) = typer::type_text(&text) {
                    heard_ui.error(format!("{e:#}: allow coseat in System Settings › Privacy › Accessibility"));
                }
            }
        });
        let parts = Parts { ui, ears, voice, brain, memory };
        let agent = parts.brain.agent_name();

        let p = parts.clone();
        let p_err = parts.ui.clone();
        let handle = app.handle();
        app.handle().update(move |s, _| {
            // Once running, on the UI thread: the screen size, and the pointer for Seat's eyes.
            if let Some(d) = rune::displays().into_iter().find(|d| d.primary) {
                let scale = d.scale.max(1.0) as f32;
                *p.ui.live.screen.lock().unwrap_or_else(|e| e.into_inner()) = Some((d.size.0 as f32 / scale, d.size.1 as f32 / scale));
            }
            let ui = p.ui.clone();
            match handle.observe_desktop_pointer(move |ev| ui.pointer_moved(ev.x, ev.y)) {
                Ok(sub) => s.pointer_watch = Some(sub),
                Err(e) => eprintln!("coseat: Seat can't follow the pointer: {e}"),
            }
            s.parts = Some(p);
            s.handle = Some(handle.clone());
            s.dictate_key = Some(dictate_key);
            if crate::prefs::dictation() {
                set_dictation(s, true);
            }
            for e in handle.take_shortcut_errors() {
                eprintln!("coseat: shortcut unavailable: {e}");
                s.shortcut_errors.push(e.to_string());
            }
            if !s.shortcut_errors.is_empty() {
                p_err.error("Shortcuts need permission: open coseat's Settings");
            }
        });
        watch_escape(app.handle(), parts.ui.clone());

        // Seat's buttons.
        let (tx, rx) = mpsc::channel::<Action>();
        seat.update(move |s, _| s.actions = Some(tx));
        let seat_parts = parts.clone();
        std::thread::spawn(move || {
            for action in rx {
                let p = &seat_parts;
                match action {
                    Action::Close => {
                        stop(p);
                        p.ears.send(EarsCmd::Cancel);
                        p.ui.close_seat();
                    }
                    Action::Talk if p.ears.recording() => p.ears.send(EarsCmd::Stop),
                    Action::Talk => start_ask(p, true),
                    Action::ToggleMode => p.ui.set_text_mode(!p.ui.text_mode()),
                }
            }
        });

        let quit = app.handle();
        let window = app.handle();
        let tray_parts = parts.clone();
        let spec = TraySpec::new("com.coseat.app", "coseat", pill::tray_icon())
            .tooltip(format!("coseat ({agent}): {hint}"))
            .menu(vec![
                rune::TrayItem::action("open", format!("Open coseat ({coseat_name})")),
                rune::TrayItem::action("mode", "Switch answers: voice / text"),
                rune::TrayItem::action("settings", "Settings…"),
                rune::TrayItem::action("stop", "Stop talking"),
                rune::TrayItem::Separator,
                rune::TrayItem::action("quit", "Quit coseat"),
            ]);
        match Tray::new(spec, move |event| {
            if let TrayEvent::Menu(id) = event {
                match id.as_str() {
                    "open" => tray_parts.ui.open_seat(),
                    "mode" => tray_parts.ui.set_text_mode(!tray_parts.ui.text_mode()),
                    "stop" => {
                        stop(&tray_parts);
                        tray_parts.ui.settle();
                    }
                    "settings" => {
                        window.update(|s, _| settings::refresh(s));
                        window.open();
                        window.focus();
                    }
                    "quit" => quit.quit(),
                    _ => {}
                }
            }
        }) {
            Ok(t) => tray_keep = Some(t),
            Err(e) => eprintln!("coseat: menu-bar icon unavailable: {e}"),
        }

        let cmd_handle = app.handle();
        std::thread::spawn(move || commands(parts, cmd_handle, lines));
        eprintln!("coseat: running with {agent}. {coseat_name} opens coseat, {dictate_name} dictates. Or type: ask <question>");
    }

    app.run();
    // Only the instance that serves the socket removes it; snapshots and `ctl` leave it alone.
    if tray_keep.is_some() || !headless {
        let _ = std::fs::remove_file(paths::socket_path());
    }
    drop(tray_keep);
}
