//! coseat: a menu-bar app. Hold the hotkey, ask, and it talks you through it.
//!
//! This is the shell: menu-bar icon, hold-to-talk hotkey, a status pill at the top of the
//! screen, and the voice. Listening and the agent come next; for now releasing the hotkey
//! speaks a fixed line so the whole path can be checked.
//!
//! `coseat` runs it. Commands on stdin drive it without the keyboard: `press`, `release`,
//! `say <text>`, `quit`. `coseat --snap pill.png --window pill --scene speaking` renders the
//! pill headless.

#![forbid(unsafe_code)]

mod pill;
mod voice;

use std::io::BufRead;
use std::sync::mpsc::Sender;

use rune::{App, AppSpec, Cx, El, GlobalShortcutEvent, OverlayHandle, ShortcutPhase, Tray, TrayEvent, TraySpec, Tx, col, text};

use crate::pill::{Pill, Status};
use crate::voice::VoiceCmd;

/// Hold to talk. Overridable with `COSEAT_HOTKEY`, e.g. `alt+space`.
const DEFAULT_HOTKEY: &str = "ctrl+alt+space";
const SMOKE_LINE: &str = "[chuckle] Hi, I'm coseat. I heard you. Soon I'll be able to see your screen and walk you through it.";

struct Coseat {
    pill: Option<OverlayHandle<Pill>>,
    voice: Option<Sender<VoiceCmd>>,
}

fn init() -> Coseat {
    Coseat { pill: None, voice: None }
}

/// coseat has no main window yet; this is what `open` would show.
fn view(_: &Coseat, cx: &mut Cx<Coseat>) -> El {
    let t = rune::tok::theme(cx.system_dark());
    col().w_full().h_full().center().fill(t.bg).child(text("coseat").font(rune::tok::type_::TITLE).color(t.text))
}

fn set_pill(s: &Coseat, status: Status) {
    if let Some(p) = &s.pill {
        if status == Status::Idle {
            p.hide();
        } else {
            p.update(move |pill, _| pill.status = status);
            p.show();
        }
    }
}

fn press(s: &mut Coseat) {
    if let Some(v) = &s.voice {
        let _ = v.send(VoiceCmd::Stop);
    }
    set_pill(s, Status::Listening);
}

fn release(s: &mut Coseat) {
    set_pill(s, Status::Thinking);
    if let Some(v) = &s.voice {
        let _ = v.send(VoiceCmd::Say(SMOKE_LINE.to_string()));
    }
}

fn on_hotkey(s: &mut Coseat, ev: GlobalShortcutEvent, _: &mut Tx) {
    match ev.phase {
        ShortcutPhase::Pressed => press(s),
        ShortcutPhase::Released => release(s),
    }
}

fn main() {
    let hotkey = std::env::var("COSEAT_HOTKEY").unwrap_or_else(|_| DEFAULT_HOTKEY.to_string());
    let hotkey: &'static str = Box::leak(hotkey.into_boxed_str());
    let headless = std::env::args().any(|a| {
        matches!(a.as_str(), "--snap" | "--tree" | "--script" | "--list-scenes" | "--list-windows" | "--strip" | "--video" | "--html")
    });

    let mut app = App::new(AppSpec::<Coseat> { ..AppSpec::new("coseat", (360.0, 240.0), init, view) })
        .keep_running()
        .windowless()
        .accessory()
        .global_shortcut_hold(hotkey, on_hotkey);
    let pill = pill::install(&mut app);
    let handle = app.handle();

    if !headless {
        let voice = voice::spawn(pill.clone());
        let p = pill.clone();
        handle.update(move |s, _| {
            s.pill = Some(p);
            s.voice = Some(voice);
        });
    } else {
        let p = pill.clone();
        handle.update(move |s, _| s.pill = Some(p));
    }

    let mut tray_keep = None;
    if !headless {
        let quit = app.handle();
        let ask = app.handle();
        let spec = TraySpec::new("com.coseat.app", "coseat", pill::tray_icon())
            .tooltip(format!("coseat: hold {hotkey} and ask"))
            .menu(vec![
                rune::TrayItem::action("ask", "Say hello"),
                rune::TrayItem::Separator,
                rune::TrayItem::action("quit", "Quit coseat"),
            ]);
        match Tray::new(spec, move |event| {
            if let TrayEvent::Menu(id) = event {
                match id.as_str() {
                    "ask" => ask.update(|s, _| release(s)),
                    "quit" => quit.quit(),
                    _ => {}
                }
            }
        }) {
            Ok(t) => tray_keep = Some(t),
            Err(e) => eprintln!("coseat: menu-bar icon unavailable: {e}"),
        }

        let cmd = app.handle();
        std::thread::spawn(move || {
            for line in std::io::stdin().lock().lines() {
                let Ok(line) = line else { break };
                let line = line.trim().to_string();
                match line.split_once(' ').map_or((line.as_str(), ""), |(a, b)| (a, b)) {
                    ("press", _) => cmd.update(|s, _| press(s)),
                    ("release", _) => cmd.update(|s, _| release(s)),
                    ("say", t) if !t.is_empty() => {
                        let t = t.to_string();
                        cmd.update(move |s, _| {
                            set_pill(s, Status::Thinking);
                            if let Some(v) = &s.voice {
                                let _ = v.send(VoiceCmd::Say(t));
                            }
                        });
                    }
                    ("quit", _) => cmd.quit(),
                    ("", _) => {}
                    (other, _) => eprintln!("coseat: unknown command {other:?} (press | release | say <text> | quit)"),
                }
            }
        });
        eprintln!("coseat: running. Hold {hotkey} and let go, or type press / release / say <text> / quit");
    }

    app.run();
    drop(tray_keep);
}
