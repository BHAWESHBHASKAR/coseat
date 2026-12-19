//! Text answers, in the middle of the screen: one calm card that fills in as coseat writes and
//! fades away once you've had time to read it. Click-through, hidden from screenshots.

use rune::{Align, App, Cx, El, OverlayHandle, OverlayPlacement, OverlaySpec, ScreenEdge, TextStyle, canvas, col, row, text};

use crate::mascot::{self, Mood, Pose};
use crate::pill::Status;

pub const WIDTH: f32 = 680.0;

pub struct Caption {
    pub text: String,
}

fn view(c: &Caption, _: &mut Cx<Caption>) -> El {
    // A tiny Seat signs the card, so it's clear who's talking.
    let face = Pose { status: Status::Idle, mood: Mood::Happy, t: 0.5, mic: 0.0, mouth: 0.0, gaze: (0.2, 0.1), bounce: 0.0 };
    // Short answers get a snug card; long ones wrap at WIDTH.
    let words_w = (c.text.chars().count() as f32 * 10.4 + 8.0).min(WIDTH - 98.0);
    col().key("caption-area").w_full().center_y().child(
        row()
            .key("caption")
            .role("status")
            .label(c.text.clone())
            .w(words_w + 98.0)
            .gap(14.0)
            .px(22.0)
            .py(18.0)
            .radius(24.0)
            .fill(rune::Color::srgb(0x221A33).alpha(0.95))
            .border(1.0, rune::Color::srgb(0xB7A5DB).alpha(0.45))
            .child(canvas(mascot::draw(&face, 40.0)).key("face").size(40.0, 40.0))
            .child(text(c.text.clone()).key("words").w(words_w).wrap().font(TextStyle::new(20.0, 520.0)).color(rune::Color::srgb(0xF3EFE6))),
    )
}

pub fn install<S: 'static>(app: &mut App<S>) -> OverlayHandle<Caption> {
    // `COSEAT_CAPTION=<text>` shows it, for snapshots.
    let demo = std::env::var("COSEAT_CAPTION").ok();
    let handle = app.overlay(
        OverlaySpec::new("caption", (WIDTH + 40.0, 120.0), view).edge(ScreenEdge::Top).align(Align::Center).margin(360.0).fit_content_height(),
        Caption { text: demo.clone().unwrap_or_default() },
    );
    handle.set_exclude_from_capture(true);
    if demo.is_none() {
        handle.hide();
    }
    handle
}

/// Centre the card on a screen of `height` points, for text of `chars` characters.
pub fn center(handle: &OverlayHandle<Caption>, height: f32, chars: usize) {
    let lines = (chars as f32 / 52.0).ceil().clamp(1.0, 8.0);
    let card = 36.0 + lines * 27.0;
    let margin = ((height - card) / 2.0 - 40.0).max(60.0);
    handle.set_placement(Some(OverlayPlacement::Edge { edge: ScreenEdge::Top, margin, align: Align::Center, inset: 0.0 }));
}
