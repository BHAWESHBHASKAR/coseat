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
    /// Recording for dictation: the words get typed, not answered.
    Dictating,
}

pub struct Pill {
    pub status: Status,
    /// What went wrong, shown with `Status::Error`.
    pub note: String,
    /// Recent mic levels, 0 to 1, newest last.
    pub levels: Vec<f32>,
}

const BARS: usize = 12;

impl Pill {
    pub fn push_level(&mut self, level: f32) {
        self.levels.push(level);
        let extra = self.levels.len().saturating_sub(BARS);
        self.levels.drain(..extra);
    }
}

fn view(p: &Pill, _: &mut Cx<Pill>) -> El {
    let (label, dot) = match p.status {
        Status::Listening => ("Listening", rune::Color::srgb(0xF0A6C4)),
        Status::Thinking => ("Thinking", rune::Color::srgb(0xB7A5DB)),
        Status::Speaking => ("Speaking", rune::Color::srgb(0xC9B8E8)),
        Status::Error => (p.note.as_str(), rune::oklch(0.65, 0.2, 30.0)),
        Status::Dictating => ("Dictating", rune::Color::srgb(0x9C86D0)),
        Status::Idle => ("", rune::oklch(0.5, 0.0, 0.0)),
    };
    let listening = matches!(p.status, Status::Listening | Status::Dictating);
    let mut meter = row().key("meter").h(20.0).gap(2.0).center_y();
    if listening {
        for i in 0..BARS {
            let l = p.levels.get(p.levels.len().wrapping_sub(BARS - i)).copied().unwrap_or(0.0);
            meter = meter.child(el().size(3.0, 3.0 + l * 17.0).radius(1.5).fill(dot));
        }
    }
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
            .fill(rune::Color::srgb(0x2A2040))
            .border(1.0, rune::Color::srgb(0xB7A5DB).alpha(0.4))
            .child(el().key("dot").size(8.0, 8.0).radius(4.0).fill(dot))
            .child(text("coseat").key("name").font(type_::LABEL).color(rune::Color::srgb(0xB7A5DB)))
            .child(text(label.to_string()).key("status").font(type_::LABEL).color(rune::Color::srgb(0xF3EFE6)))
            .children(listening.then_some(meter)),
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
        Ok("dictating") => Status::Dictating,
        _ => Status::Idle,
    };
    let note = if status == Status::Error { "Speech needs the Hex app".to_string() } else { String::new() };
    let pill = app.overlay(OverlaySpec::new("pill", (520.0, 44.0), view).margin(12.0), Pill { status, note, levels: vec![0.2, 0.5, 0.9, 0.6, 0.3, 0.7, 1.0, 0.5, 0.3, 0.6, 0.4, 0.2] });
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
