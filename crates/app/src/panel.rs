//! The coseat panel: Seat the mascot, what coseat is doing right now, and the conversation.
//! A floating, clickable card in the top-right corner that never takes focus.

use std::sync::mpsc::Sender;

use rune::tok::type_;
use rune::{Align, App, Cx, El, OverlayHandle, OverlaySpec, ScreenEdge, TextStyle, Tx, canvas, col, el, row, text};

use crate::mascot;
use crate::pill::Status;

pub const WIDTH: f32 = 360.0;
pub const HEIGHT: f32 = 240.0;
const LOG_LEN: usize = 8;

#[derive(Clone, Copy, Debug)]
pub enum Action {
    Close,
    Talk,
}

pub struct Panel {
    pub status: Status,
    /// What coseat is doing now: "Looking at the screen", "Pointing at Share".
    pub activity: String,
    /// (said by the user, text), oldest first.
    pub log: Vec<(bool, String)>,
    pub level: f32,
    pub t: f64,
    pub actions: Option<Sender<Action>>,
    pub hint: String,
}

impl Panel {
    pub fn push(&mut self, you: bool, text: String) {
        self.log.push((you, text));
        let extra = self.log.len().saturating_sub(LOG_LEN);
        self.log.drain(..extra);
    }

    fn act(&self, a: Action) {
        if let Some(tx) = &self.actions {
            let _ = tx.send(a);
        }
    }
}

fn status_line(p: &Panel) -> String {
    match p.status {
        Status::Listening => "Listening…".into(),
        Status::Dictating => "Dictating…".into(),
        Status::Thinking if !p.activity.is_empty() => format!("{}…", p.activity),
        Status::Thinking => "Thinking…".into(),
        Status::Speaking => "Speaking".into(),
        Status::Error => p.activity.clone(),
        Status::Idle => "Ready".into(),
    }
}

fn button(key: &'static str, label: String, primary: bool, f: fn(&mut Panel, &mut Tx)) -> El {
    let (bg, fg) = if primary {
        (rune::oklch(0.74, 0.16, 55.0), rune::oklch(0.18, 0.0, 0.0))
    } else {
        (rune::oklch(0.3, 0.0, 0.0), rune::oklch(0.9, 0.0, 0.0))
    };
    row().key(key).role("button").label(label.clone()).h(30.0).px(12.0).center().radius(15.0).fill(bg).on_press(f).child(
        text(label).font(type_::LABEL).color(fg),
    )
}

fn bubble(you: bool, msg: &str) -> El {
    let (bg, fg) = if you {
        (rune::oklch(0.36, 0.03, 55.0), rune::oklch(0.95, 0.0, 0.0))
    } else {
        (rune::oklch(0.27, 0.0, 0.0), rune::oklch(0.93, 0.0, 0.0))
    };
    let b = col().max_w(WIDTH - 80.0).px(10.0).py(7.0).radius(12.0).fill(bg).child(
        text(msg.to_string()).w_full().wrap().font(TextStyle::new(13.0, 450.0)).color(fg),
    );
    let r = row().w_full();
    if you { r.child(el().grow(1.0)).child(b) } else { r.child(b).child(el().grow(1.0)) }
}

fn view(p: &Panel, _: &mut Cx<Panel>) -> El {
    let talking = matches!(p.status, Status::Listening);
    let header = row()
        .key("header")
        .w_full()
        .gap(12.0)
        .center_y()
        .child(canvas(mascot::draw(p.status, p.t as f32, p.level, 64.0)).key("seat").size(64.0, 64.0))
        .child(
            col()
                .grow(1.0)
                .gap(2.0)
                .child(text("coseat").font(TextStyle::new(16.0, 650.0)).color(rune::oklch(0.97, 0.0, 0.0)))
                .child(text(status_line(p)).key("status").w_full().wrap().font(TextStyle::new(13.0, 450.0)).color(rune::oklch(0.75, 0.0, 0.0))),
        )
        .child(
            row().key("close").role("button").label("Close").size(26.0, 26.0).center().radius(13.0).fill(rune::oklch(0.3, 0.0, 0.0))
                .on_press(|p: &mut Panel, _tx: &mut Tx| p.act(Action::Close))
                .child(text("×").font(TextStyle::new(15.0, 500.0)).color(rune::oklch(0.85, 0.0, 0.0))),
        );
    let mut log = col().key("log").w_full().gap(8.0);
    if p.log.is_empty() {
        log = log.child(
            text("Ask me how to do something in any app. I'll look at your screen, show you where to go, and talk you through it.")
                .w_full().wrap().font(TextStyle::new(13.0, 450.0)).color(rune::oklch(0.7, 0.0, 0.0)),
        );
    }
    // The newest few fit; older ones scroll away.
    for (you, msg) in p.log.iter().skip(p.log.len().saturating_sub(4)) {
        log = log.child(bubble(*you, msg));
    }
    let footer = row()
        .key("footer")
        .w_full()
        .gap(10.0)
        .center_y()
        .child(text(p.hint.clone()).grow(1.0).font(TextStyle::new(12.0, 450.0)).color(rune::oklch(0.6, 0.0, 0.0)))
        .child(button("talk", if talking { "Send".into() } else { "Talk".into() }, true, |p: &mut Panel, _tx: &mut Tx| p.act(Action::Talk)));
    col()
        .key("panel")
        .w_full()
        .px(16.0)
        .py(16.0)
        .gap(14.0)
        .radius(20.0)
        .fill(rune::oklch(0.17, 0.0, 0.0).alpha(0.94))
        .border(1.0, rune::oklch(0.32, 0.0, 0.0))
        .child(header)
        .child(log)
        .child(footer)
}

fn poll(p: &mut Panel, t: f64, _: &mut Tx) -> bool {
    p.t = t;
    // Keep animating while something is happening; at rest Seat holds still and costs nothing.
    p.status != Status::Idle
}

pub fn install<S: 'static>(app: &mut App<S>, hint: String) -> OverlayHandle<Panel> {
    // `COSEAT_PANEL=listening|thinking|speaking|idle` opens it with sample content, for headless snapshots.
    let demo = std::env::var("COSEAT_PANEL").ok();
    let status = match demo.as_deref() {
        Some("listening") => Status::Listening,
        Some("thinking") => Status::Thinking,
        Some("speaking") => Status::Speaking,
        _ => Status::Idle,
    };
    let mut panel = Panel { status, activity: String::new(), log: Vec::new(), level: 0.5, t: 1.0, actions: None, hint };
    if demo.is_some() {
        panel.activity = "Looking at the screen".into();
        panel.push(true, "How do I share this document?".into());
        panel.push(false, "Click the Share button I circled at the top right, then pick who to send it to.".into());
    }
    let handle = app.overlay(
        OverlaySpec::new("panel", (WIDTH, HEIGHT), view).edge(ScreenEdge::Top).align(Align::End).margin(44.0).inset(16.0).interactive(true).poll(poll).fit_content_height(),
        panel,
    );
    handle.set_exclude_from_capture(true);
    if demo.is_none() {
        handle.hide();
    }
    handle
}
