//! The status pill at the top of the screen, and the menu-bar icon.

use rune::tok::{space, type_};
use rune::{App, Cx, El, OverlayHandle, OverlaySpec, ScreenEdge, TrayIcon, el, row, text};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Status {
    Idle,
    Listening,
    Thinking,
    Speaking,
    Error,
}

pub struct Pill {
    pub status: Status,
    /// What went wrong, shown with `Status::Error`.
    pub note: String,
}

fn view(p: &Pill, _: &mut Cx<Pill>) -> El {
    let (label, dot) = match p.status {
        Status::Listening => ("Listening", rune::oklch(0.68, 0.19, 25.0)),
        Status::Thinking => ("Thinking", rune::oklch(0.8, 0.14, 80.0)),
        Status::Speaking => ("Speaking", rune::oklch(0.75, 0.15, 150.0)),
        Status::Error => (p.note.as_str(), rune::oklch(0.65, 0.2, 30.0)),
        Status::Idle => ("", rune::oklch(0.5, 0.0, 0.0)),
    };
    row().key("pill-area").w_full().h_full().center().child(
        row()
            .key("pill")
            .role("status")
            .label(label)
            .h(36.0)
            .px(space::S3)
            .gap(space::S2)
            .center()
            .radius(18.0)
            .fill(rune::oklch(0.2, 0.0, 0.0))
            .border(1.0, rune::oklch(0.32, 0.0, 0.0))
            .child(el().key("dot").size(8.0, 8.0).radius(4.0).fill(dot))
            .child(text("coseat").key("name").font(type_::LABEL).color(rune::oklch(0.7, 0.0, 0.0)))
            .child(text(label.to_string()).key("status").font(type_::LABEL).color(rune::oklch(0.94, 0.0, 0.0))),
    )
}

/// One pill at the top centre of the screen; hidden until there is something to show.
pub fn install<S: 'static>(app: &mut App<S>) -> OverlayHandle<Pill> {
    // `COSEAT_PILL=listening|thinking|speaking|error` sets the starting state, for headless snapshots.
    let status = match std::env::var("COSEAT_PILL").as_deref() {
        Ok("listening") => Status::Listening,
        Ok("thinking") => Status::Thinking,
        Ok("speaking") => Status::Speaking,
        Ok("error") => Status::Error,
        _ => Status::Idle,
    };
    let note = if status == Status::Error { "Speech needs the Hex app".to_string() } else { String::new() };
    let pill = app.overlay(OverlaySpec::new("pill", (520.0, 44.0), view).margin(12.0), Pill { status, note });
    pill.set_edge(ScreenEdge::Top);
    pill.set_exclude_from_capture(true);
    if status == Status::Idle {
        pill.hide();
    }
    pill
}

/// Two overlapping rings, "two seats": a macOS template image so it suits light and dark bars.
pub fn tray_icon() -> TrayIcon {
    const SIZE: u32 = 44;
    let mut px = vec![0u8; (SIZE * SIZE * 4) as usize];
    let c = (SIZE as f32 - 1.0) * 0.5;
    for y in 0..SIZE {
        for x in 0..SIZE {
            let ring = |cx: f32| {
                let d = ((x as f32 - cx).powi(2) + (y as f32 - c).powi(2)).sqrt();
                (1.6 - (d - 9.5).abs()).clamp(0.0, 1.0)
            };
            let a = (ring(c - 6.0).max(ring(c + 6.0)) * 255.0).round() as u8;
            let i = ((y * SIZE + x) * 4) as usize;
            px[i..i + 4].copy_from_slice(&[0, 0, 0, a]);
        }
    }
    TrayIcon::rgba(SIZE, SIZE, px).template(true)
}
