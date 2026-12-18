//! coseat: a menu-bar tutor. Hold the hotkey, ask out loud, and it looks at your screen, circles
//! where to go, and talks you through it.
//!
//! Hotkey down: listen (and warm up the agent and voice). Hotkey up: transcribe with Hex, ask
//! the agent, which looks through coseat, points through `coseat-teach`, and speaks. A quick
//! tap stops whatever coseat is doing.
//!
//! `coseat` runs the app. Commands on stdin drive it without a microphone: `ask <question>`,
//! `say <text>`, `point x y w h [label]`, `clear`, `press`, `release`, `quit`.
//! `coseat memory [forget N | clear]` lists or deletes what it remembers.
//! `coseat teach-mcp` is the MCP server the agent starts; it talks to the running app.

#![forbid(unsafe_code)]

mod brain;
mod ears;
mod memory;
mod paths;
mod pill;
mod pointer;
mod teach;
mod ui;
mod voice;

use std::io::BufRead;
use std::sync::Arc;
use std::sync::mpsc::Sender;

use rune::{App, AppSpec, Cx, El, GlobalShortcutEvent, ShortcutPhase, Tray, TrayEvent, TraySpec, Tx, col, text};

use crate::brain::Brain;
use crate::ears::EarsCmd;
use crate::memory::Memory;
use crate::pill::Status;
use crate::ui::Ui;
use crate::voice::VoiceCmd;

/// Hold to talk. Overridable with `COSEAT_HOTKEY`, e.g. `alt+space`.
const DEFAULT_HOTKEY: &str = "ctrl+alt+space";

#[derive(Clone)]
struct Parts {
    ui: Ui,
    ears: Sender<EarsCmd>,
    voice: Sender<VoiceCmd>,
    brain: Brain,
}

#[derive(Default)]
struct Coseat {
    parts: Option<Parts>,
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

fn press(p: &Parts) {
    stop(p);
    p.ui.set(Status::Listening);
    let _ = p.ears.send(EarsCmd::Start);
    let _ = p.voice.send(VoiceCmd::Warm);
    p.brain.warm();
}

fn release(p: &Parts) {
    p.ui.set(Status::Thinking);
    let _ = p.ears.send(EarsCmd::Stop);
}

fn on_hotkey(s: &mut Coseat, ev: GlobalShortcutEvent, _: &mut Tx) {
    if let Some(p) = &s.parts {
        match ev.phase {
            ShortcutPhase::Pressed => press(p),
            ShortcutPhase::Released => release(p),
        }
    }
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
            "press" => press(&p),
            "release" => release(&p),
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
            "stop" => {
                stop(&p);
                p.ui.settle();
            }
            "quit" => std::process::exit(0),
            "" => {}
            other => eprintln!("coseat: unknown command {other:?} (ask | say | point | clear | stop | press | release | quit)"),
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
    let headless = args.iter().any(|a| {
        matches!(a.as_str(), "--snap" | "--tree" | "--script" | "--list-scenes" | "--list-windows" | "--strip" | "--video" | "--html")
    });
    if !headless && teach::running() {
        eprintln!("coseat is already running.");
        std::process::exit(0);
    }

    let hotkey: &'static str = Box::leak(std::env::var("COSEAT_HOTKEY").unwrap_or_else(|_| DEFAULT_HOTKEY.into()).into_boxed_str());
    let mut app = App::new(AppSpec::<Coseat>::new("coseat", (360.0, 240.0), Coseat::default, view))
        .keep_running()
        .windowless()
        .accessory()
        .global_shortcut_hold(hotkey, on_hotkey);
    let pill = pill::install(&mut app);
    let pointer = pointer::install(&mut app);
    let ui = Ui::new(pill, pointer);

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
        let heard_brain = brain.clone();
        let ears = ears::spawn(ui.clone(), move |text| heard_brain.ask(text));
        let parts = Parts { ui, ears, voice, brain };
        let agent = parts.brain.agent_name();

        let p = parts.clone();
        app.handle().update(move |s, _| s.parts = Some(p));

        let quit = app.handle();
        let tray_parts = parts.clone();
        let spec = TraySpec::new("com.coseat.app", "coseat", pill::tray_icon())
            .tooltip(format!("coseat ({agent}): hold {hotkey} and ask"))
            .menu(vec![
                rune::TrayItem::action("stop", "Stop talking"),
                rune::TrayItem::Separator,
                rune::TrayItem::action("quit", "Quit coseat"),
            ]);
        match Tray::new(spec, move |event| {
            if let TrayEvent::Menu(id) = event {
                match id.as_str() {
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
        eprintln!("coseat: running with {agent}. Hold {hotkey}, ask, let go. Or type: ask <question>");
    }

    app.run();
    drop(tray_keep);
    let _ = std::fs::remove_file(paths::socket_path());
}
