//! Seat, coseat's mascot: a warm blob with big eyes that shows what coseat is doing.

use std::f32::consts::TAU;

use rune::{Color, LineCap, Path, Shape};

use crate::pill::Status;

fn ellipse(cx: f32, cy: f32, rx: f32, ry: f32) -> Path {
    let mut p = Path::new();
    for i in 0..40 {
        let a = i as f32 * TAU / 40.0;
        let pt = [cx + a.cos() * rx, cy + a.sin() * ry];
        p = if i == 0 { p.move_to(pt) } else { p.line_to(pt) };
    }
    p.close()
}

fn rgb(r: f32, g: f32, b: f32, a: f32) -> Color {
    Color { r, g, b, a }
}

/// Seat at time `t` (seconds) in a `size`-point square. `level` is the mic level, 0 to 1.
pub fn draw(status: Status, t: f32, level: f32, size: f32) -> Shape {
    let k = size / 72.0;
    let (cx, cy) = (36.0 * k, 38.0 * k);
    let body = match status {
        Status::Error => rune::oklch(0.66, 0.19, 28.0),
        _ => rune::oklch(0.74, 0.17, 52.0),
    };
    let ink = rgb(0.13, 0.1, 0.09, 1.0);
    let white = rgb(1.0, 0.98, 0.95, 1.0);
    let mut s = Shape::new();

    // Listening: rings that grow with the voice.
    if matches!(status, Status::Listening | Status::Dictating) {
        for i in 0..2 {
            let r = (27.0 + 5.0 + i as f32 * 5.0 + level * 6.0) * k;
            s = s.stroke_path(&ellipse(cx, cy, r, r * 0.94), 2.0 * k, LineCap::Round, rune::oklch(0.74, 0.17, 52.0).alpha(0.55 - i as f32 * 0.25));
        }
    }

    // Body breathes; it bobs while speaking.
    let bob = if status == Status::Speaking { (t * 9.0).sin() * 1.2 * k } else { 0.0 };
    let breathe = 1.0 + (t * 2.2).sin() * 0.015;
    let (rx, ry) = (27.0 * k * breathe, 25.0 * k / breathe);
    s = s.fill_path(&ellipse(cx, cy + bob, rx, ry), body);
    // Two little seat-back bumps on top: the "two seats" in the logo.
    s = s.fill_path(&ellipse(cx - 11.0 * k, cy - 21.0 * k + bob, 7.0 * k, 6.0 * k), body);
    s = s.fill_path(&ellipse(cx + 11.0 * k, cy - 21.0 * k + bob, 7.0 * k, 6.0 * k), body);

    // Eyes: blink every few seconds; wide when listening.
    let blink_phase = t % 3.7;
    let open = if blink_phase > 3.58 { 0.15 } else { 1.0 };
    let eye_ry = if matches!(status, Status::Listening | Status::Dictating) { 8.0 } else { 7.0 } * k * open;
    let (look_x, look_y) = match status {
        Status::Thinking => (2.0 + (t * 1.5).sin() * 1.5, -2.5),
        Status::Speaking => (0.0, 0.5),
        Status::Error => (0.0, 1.5),
        _ => ((t * 0.7).sin() * 1.0, 0.0),
    };
    for side in [-1.0, 1.0] {
        let ex = cx + side * 10.5 * k;
        let ey = cy - 4.0 * k + bob;
        s = s.fill_path(&ellipse(ex, ey, 6.0 * k, eye_ry), white);
        if open > 0.5 {
            s = s.fill_path(&ellipse(ex + look_x * k, ey + look_y * k + 0.5 * k, 3.2 * k, 3.4 * k), ink);
            s = s.fill_path(&ellipse(ex + look_x * k + 1.2 * k, ey + look_y * k - 1.0 * k, 1.0 * k, 1.0 * k), white);
        }
    }

    // Mouth: moves while speaking, a small "o" while listening, a smile otherwise.
    let my = cy + 10.0 * k + bob;
    match status {
        Status::Speaking => {
            let talk = ((t * 13.0).sin().abs() * 0.6 + (t * 7.3).sin().abs() * 0.4).clamp(0.1, 1.0);
            s = s.fill_path(&ellipse(cx, my, 4.5 * k, (1.2 + talk * 3.6) * k), ink);
        }
        Status::Listening | Status::Dictating => {
            s = s.fill_path(&ellipse(cx, my, 2.4 * k, 2.4 * k), ink);
        }
        Status::Error => {
            s = s.line([cx - 4.0 * k, my + 1.0 * k], [cx + 4.0 * k, my + 1.0 * k], 2.0 * k, LineCap::Round, ink);
        }
        _ => {
            let smile = Path::new().move_to([cx - 5.0 * k, my - 1.0 * k]).quad_to([cx, my + 3.5 * k], [cx + 5.0 * k, my - 1.0 * k]);
            s = s.stroke_path(&smile, 2.0 * k, LineCap::Round, ink);
        }
    }

    // Thinking: three dots rising beside the head.
    if status == Status::Thinking {
        for i in 0..3 {
            let lift = ((t * 4.0 - i as f32 * 0.7).sin() * 0.5 + 0.5) * 3.0 * k;
            let x = cx + (30.0 + i as f32 * 6.0) * k;
            s = s.fill_path(&ellipse(x - 26.0 * k, cy - 30.0 * k - lift, 2.0 * k, 2.0 * k), rgb(1.0, 1.0, 1.0, 0.85));
        }
    }
    s
}
