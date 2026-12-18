//! coseat: a menu-bar tutor and dictation app.
//!
//! - **⌥⌥ Dictate:** double-tap Option and hold while you speak; the words are typed where
//!   your cursor is. Double-tap and let go for hands-free: it stops when you go quiet.
//! - **⌘⌘ coseat:** double-tap Command to open the coseat panel (Seat the mascot, what it's
//!   doing, the conversation). Hold and speak, or let go for hands-free. It looks at your screen,
//!   circles where to go, and talks you through it. Double-tap again to stop it.
//! - **⌃⌥Space:** hold to ask without opening the panel.
//!
//! Commands on stdin drive it without a microphone: `ask <question>`, `say <text>`,
//! `point x y w h [label]`, `clear`, `open`, `close`, `stop`, `quit`.
//! `coseat memory [forget N | clear]` lists or deletes what it remembers.
//! `coseat teach-mcp` is the MCP server the agent starts; it talks to the running app.

#![forbid(unsafe_code)]

mod brain;
mod ears;
mod mascot;
mod memory;
mod panel;
mod paths;
mod pill;
mod pointer;
mod teach;
mod typer;
mod ui;
mod voice;

use std::io::BufRead;
use std::sync::Arc;
use std::sync::mpsc::{self, Sender};
use std::time::{Duration, Instant};

use rune::{App, AppSpec, Cx, El, GlobalShortcutEvent, ShortcutModifier, ShortcutPhase, Tray, TrayEvent, TraySpec, Tx, col, text};

use crate::brain::Brain;
use crate::ears::{Ears, EarsCmd, Purpose};
use crate::memory::Memory;
use crate::panel::Action;
use crate::ui::Ui;
use crate::voice::VoiceCmd;

/// A double-tap released sooner than this means hands-free, not hold-to-talk.
const TAP: Duration = Duration::from_millis(450);

#[derive(Clone)]
struct Parts {
    ui: Ui,
    ears: Ears,
    voice: Sender<VoiceCmd>,
    brain: Brain,
}

#[derive(Default)]
struct Coseat {
    parts: Option<Parts>,
    /// When the current hold began, per shortcut.
    dictate_down: Option<Instant>,
    ask_down: Option<Instant>,
}

fn view(_: &Coseat, cx: &mut Cx<Coseat>) -> El {
    let t = rune::tok::theme(cx.system_dark());
    col().w_full().h_full().center().fill(t.bg).child(text("coseat").font(rune::tok::type_::TITLE).color(t.text))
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
    let _ = p.voice.send(VoiceCmd::Warm);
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
            p.ui.open_panel();
            start_ask(&p, false);
            s.ask_down = Some(Instant::now());
        }
        ShortcutPhase::Released => key_up(&p, s.ask_down.take()),
    }
}

/// ⌃⌥Space: hold to ask, no panel.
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

fn commands(p: Parts) {
    for line in std::io::stdin().lock().lines() {
        let Ok(line) = line else { break };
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
            "open" => p.ui.open_panel(),
            "close" => p.ui.close_panel(),
            "listen" => {
                p.ui.open_panel();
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
            "quit" => std::process::exit(0),
            "" => {}
            other => eprintln!("coseat: unknown command {other:?} (ask | say | point | clear | open | close | listen | dictate | stop | quit)"),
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
    let mut app = App::new(AppSpec::<Coseat>::new("coseat", (360.0, 240.0), Coseat::default, view))
        .keep_running()
        .windowless()
        .accessory()
        .global_double_press_hold(dictate_key, on_dictate)
        .global_double_press_hold(coseat_key, on_coseat)
        .global_shortcut_hold("ctrl+alt+space", on_quick_ask);
    let pill = pill::install(&mut app);
    let pointer = pointer::install(&mut app);
    let panel = panel::install(&mut app, hint.clone());
    let ui = Ui::new(pill, pointer, panel.clone());

    let mut tray_keep = None;
    if !headless {
        let memory = match Memory::open() {
            Ok(m) => Arc::new(m),
            Err(e) => {
                eprintln!("coseat: memory unavailable: {e:#}");
                std::process::exit(1);
            }
        };
        if let Err(e) = teach::serve(ui.clone(), memory.clone()) {
            eprintln!("coseat: cannot serve teach tools: {e:#}");
            std::process::exit(1);
        }
        let voice = voice::spawn(ui.clone());
        let brain = Brain::new(ui.clone(), voice.clone(), memory);
        let (heard_brain, heard_ui) = (brain.clone(), ui.clone());
        let ears = ears::spawn(ui.clone(), move |purpose, text| match purpose {
            Purpose::Ask => heard_brain.ask(text),
            Purpose::Dictate => {
                if let Err(e) = typer::type_text(&text) {
                    heard_ui.error(format!("{e:#}: allow coseat in System Settings › Privacy › Accessibility"));
                }
            }
        });
        let parts = Parts { ui, ears, voice, brain };
        let agent = parts.brain.agent_name();

        let p = parts.clone();
        app.handle().update(move |s, _| s.parts = Some(p));

        // The panel's buttons.
        let (tx, rx) = mpsc::channel::<Action>();
        panel.update(move |s, _| s.actions = Some(tx));
        let panel_parts = parts.clone();
        std::thread::spawn(move || {
            for action in rx {
                let p = &panel_parts;
                match action {
                    Action::Close => {
                        stop(p);
                        p.ears.send(EarsCmd::Cancel);
                        p.ui.close_panel();
                    }
                    Action::Talk if p.ears.recording() => p.ears.send(EarsCmd::Stop),
                    Action::Talk => start_ask(p, true),
                }
            }
        });

        let quit = app.handle();
        let tray_parts = parts.clone();
        let spec = TraySpec::new("com.coseat.app", "coseat", pill::tray_icon())
            .tooltip(format!("coseat ({agent}): {hint}"))
            .menu(vec![
                rune::TrayItem::action("open", format!("Open coseat ({coseat_name})")),
                rune::TrayItem::action("stop", "Stop talking"),
                rune::TrayItem::Separator,
                rune::TrayItem::action("quit", "Quit coseat"),
            ]);
        match Tray::new(spec, move |event| {
            if let TrayEvent::Menu(id) = event {
                match id.as_str() {
                    "open" => tray_parts.ui.open_panel(),
                    "stop" => {
                        stop(&tray_parts);
                        tray_parts.ui.settle();
                    }
                    "quit" => quit.quit(),
                    _ => {}
                }
            }
        }) {
            Ok(t) => tray_keep = Some(t),
            Err(e) => eprintln!("coseat: menu-bar icon unavailable: {e}"),
        }

        std::thread::spawn(move || commands(parts));
        eprintln!("coseat: running with {agent}. {coseat_name} opens coseat, {dictate_name} dictates. Or type: ask <question>");
    }

    app.run();
    drop(tray_keep);
    let _ = std::fs::remove_file(paths::socket_path());
}
