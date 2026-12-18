//! The pointer: a lavender ring around the element to use, with a short label. Click-through,
//! never focused, hidden from screenshots.

use rune::tok::type_;
use rune::{App, Cx, El, OverlayHandle, OverlayPlacement, OverlaySpec, col, el, row, text};

const PAD: f32 = 8.0;
const LABEL_H: f32 = 26.0;
const GAP: f32 = 6.0;
const LABEL_W: f32 = 280.0;

pub struct Pointer {
    pub label: String,
    pub ring: (f32, f32),
    /// The label goes under the ring when there is no room above it.
    pub below: bool,
}

/// coseat's lavender, deepened so it shows on any screen.
fn accent() -> rune::Color {
    rune::Color::srgb(0x8F78D6)
}

fn view(p: &Pointer, _: &mut Cx<Pointer>) -> El {
    let ring = el().key("ring").size(p.ring.0, p.ring.1).radius(10.0).border(3.0, accent());
    let chip = (!p.label.is_empty()).then(|| {
        row()
            .key("label")
            .h(LABEL_H)
            .px(10.0)
            .center()
            .radius(LABEL_H / 2.0)
            .fill(accent())
            .child(text(p.label.clone()).font(type_::LABEL).color(rune::Color::srgb(0xFFFFFF)))
    });
    let mut c = col().key("pointer").w_full().h_full().gap(GAP).center();
    match (chip, p.below) {
        (Some(chip), false) => c = c.child(chip).child(ring),
        (Some(chip), true) => c = c.child(ring).child(chip),
        (None, _) => c = c.child(ring),
    }
    c
}

pub fn install<S: 'static>(app: &mut App<S>) -> OverlayHandle<Pointer> {
    let p = app.overlay(
        OverlaySpec::new("pointer", (120.0, 120.0), view),
        Pointer { label: String::new(), ring: (80.0, 80.0), below: false },
    );
    p.set_exclude_from_capture(true);
    if let (Ok(x), Ok(y)) = (std::env::var("COSEAT_POINT_X"), std::env::var("COSEAT_POINT_Y")) {
        let (x, y) = (x.parse().unwrap_or(400.0), y.parse().unwrap_or(300.0));
        show(&p, x, y, 120.0, 28.0, "Click Share".into());
    } else {
        p.hide();
    }
    p
}

/// Ring the element at `x, y, w, h` (global screen points, as coseat's `see` reports frames).
pub fn show(p: &OverlayHandle<Pointer>, x: f32, y: f32, w: f32, h: f32, label: String) {
    let (rw, rh) = (w.max(12.0) + PAD * 2.0, h.max(12.0) + PAD * 2.0);
    let has_label = !label.is_empty();
    let width = if has_label { rw.max(LABEL_W) } else { rw };
    let extra = if has_label { LABEL_H + GAP } else { 0.0 };
    let below = has_label && y - PAD - extra < 0.0;
    let ox = x - PAD - (width - rw) / 2.0;
    let oy = if below { y - PAD } else { y - PAD - extra };
    p.update(move |s, _| {
        s.label = label;
        s.ring = (rw, rh);
        s.below = below;
    });
    p.resize((width, rh + extra));
    p.set_placement(Some(OverlayPlacement::Rect { x: ox, y: oy, width, height: rh + extra }));
    p.show();
}
