//! Seat, coseat's mascot: a glossy jelly creature with two seat-back ears. Drawn fresh each
//! frame from what coseat is doing, where your pointer is, and how it feels.

use std::f32::consts::TAU;

use rune::{Color, LineCap, Path, Shape, ShapeGradient as Gradient};

use crate::pill::Status;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Mood {
    Neutral,
    Happy,
    Sad,
    Curious,
    Sleepy,
}

/// Everything one frame of Seat depends on.
pub struct Pose {
    pub status: Status,
    pub mood: Mood,
    /// Seconds since start, for idle motion.
    pub t: f32,
    /// Mic level, 0 to 1.
    pub mic: f32,
    /// Speech loudness right now, 0 to 1: drives the mouth.
    pub mouth: f32,
    /// Where to look: unit-ish vector, x right, y down.
    pub gaze: (f32, f32),
    /// 0 to 1, fading out after a bounce-worthy moment.
    pub bounce: f32,
}

fn c(l: f32, ch: f32, h: f32) -> Color {
    rune::oklch(l, ch, h)
}

fn ellipse(cx: f32, cy: f32, rx: f32, ry: f32) -> Path {
    let mut p = Path::new();
    for i in 0..48 {
        let a = i as f32 * TAU / 48.0;
        let pt = [cx + a.cos() * rx, cy + a.sin() * ry];
        p = if i == 0 { p.move_to(pt) } else { p.line_to(pt) };
    }
    p.close()
}

/// A soft jelly outline that wobbles slowly.
fn blob(cx: f32, cy: f32, rx: f32, ry: f32, wobble: f32, t: f32) -> Path {
    let mut p = Path::new();
    for i in 0..72 {
        let a = i as f32 * TAU / 72.0;
        let w = 1.0 + wobble * ((3.0 * a + t * 1.7).sin() + 0.6 * (2.0 * a - t * 1.1).sin());
        // A slightly flatter bottom, so it sits.
        let sy = if a.sin() > 0.0 { 0.97 } else { 1.0 };
        let pt = [cx + a.cos() * rx * w, cy + a.sin() * ry * w * sy];
        p = if i == 0 { p.move_to(pt) } else { p.line_to(pt) };
    }
    p.close()
}

fn radial(cx: f32, cy: f32, r: f32, stops: &[(f32, Color)]) -> Gradient {
    Gradient::radial([cx, cy], [r, r], stops)
}

/// Seat in a `size`-point square.
pub fn draw(p: &Pose, size: f32) -> Shape {
    let k = size / 120.0;
    let t = p.t;
    let ink = c(0.27, 0.05, 35.0);
    let (gx, gy) = (p.gaze.0.clamp(-1.0, 1.0), p.gaze.1.clamp(-1.0, 1.0));

    let speaking = p.status == Status::Speaking;
    let listening = matches!(p.status, Status::Listening | Status::Dictating);
    let thinking = p.status == Status::Thinking;
    let mood = if p.status == Status::Error { Mood::Sad } else { p.mood };

    // Motion: breathing, talking bob, happy bounce, and a lean toward where it looks.
    let breathe = (t * 2.1).sin() * 0.012;
    let squash = if speaking { p.mouth * 0.05 } else { 0.0 } + breathe;
    let hop = -(t * 11.0).sin().abs() * 9.0 * p.bounce;
    let bob = if speaking { -p.mouth * 2.0 } else { 0.0 } + hop;
    let (cx, cy) = (60.0 + gx * 2.0, 66.0 + bob + gy * 1.0);
    let (rx, ry) = (35.0 * (1.0 + squash), 32.0 * (1.0 - squash));
    let (cx, cy, rx, ry) = (cx * k, cy * k, rx * k, ry * k);

    let mut s = Shape::new();

    // Aura: warm while listening (with your voice), violet while thinking, soft while talking.
    let (aura, strength) = if listening {
        (c(0.8, 0.16, 50.0), 0.35 + p.mic * 0.45)
    } else if thinking {
        (c(0.72, 0.16, 295.0), 0.3 + (t * 3.0).sin() * 0.1)
    } else if speaking {
        (c(0.82, 0.13, 70.0), 0.2 + p.mouth * 0.3)
    } else {
        (c(0.8, 0.12, 60.0), 0.12)
    };
    s = s.fill_path_gradient(
        &ellipse(cx, cy, 58.0 * k, 58.0 * k),
        radial(cx, cy, 58.0 * k, &[(0.0, aura.alpha(strength)), (0.6, aura.alpha(strength * 0.45)), (1.0, aura.alpha(0.0))]),
    );

    // Ground shadow shrinks as it hops.
    let sh = 1.0 + hop / 30.0;
    s = s.fill_path_gradient(
        &ellipse(60.0 * k, 104.0 * k, 30.0 * k * sh, 5.5 * k * sh),
        radial(60.0 * k, 104.0 * k, 30.0 * k * sh, &[(0.0, Color::BLACK.alpha(0.35)), (1.0, Color::BLACK.alpha(0.0))]),
    );

    let body = [(0.0, c(0.93, 0.07, 75.0)), (0.45, c(0.8, 0.15, 58.0)), (1.0, c(0.6, 0.17, 38.0))];

    // Ears: the two seat-backs. They perk up with your voice and droop when sad or sleepy.
    let droop = match mood {
        Mood::Sad | Mood::Sleepy => 4.0,
        Mood::Curious | Mood::Happy => -2.0,
        Mood::Neutral => 0.0,
    };
    for side in [-1.0f32, 1.0] {
        let perk = if listening { p.mic * 3.0 + (t * 9.0 + side).sin() * p.mic * 1.5 } else { 0.0 };
        let ex = cx + side * 17.0 * k + side * droop * 0.4 * k;
        let ey = cy - 27.0 * k + (droop - perk) * k;
        s = s.fill_path_gradient(
            &blob(ex, ey, 9.5 * k, 8.5 * k, 0.015, t + side),
            radial(ex - 3.0 * k, ey - 4.0 * k, 14.0 * k, &body),
        );
    }

    // Body with light from the top left.
    let wob = if speaking { 0.012 + p.mouth * 0.01 } else { 0.01 };
    s = s.fill_path_gradient(
        &blob(cx, cy, rx, ry, wob, t),
        radial(cx - 12.0 * k, cy - 16.0 * k, 52.0 * k, &body),
    );
    // Rim light on the lower right, and a glossy highlight on the upper left.
    s = s.fill_path_gradient(
        &ellipse(cx + 14.0 * k, cy + 16.0 * k, 16.0 * k, 10.0 * k),
        radial(cx + 14.0 * k, cy + 16.0 * k, 16.0 * k, &[(0.0, c(0.85, 0.12, 70.0).alpha(0.35)), (1.0, c(0.85, 0.12, 70.0).alpha(0.0))]),
    );
    s = s.fill_path_gradient(
        &ellipse(cx - 15.0 * k, cy - 18.0 * k, 10.0 * k, 6.5 * k),
        radial(cx - 15.0 * k, cy - 18.0 * k, 10.0 * k, &[(0.0, Color::WHITE.alpha(0.7)), (1.0, Color::WHITE.alpha(0.0))]),
    );

    // Cheeks blush more when happy.
    let blush = if mood == Mood::Happy { 0.55 } else { 0.32 };
    for side in [-1.0f32, 1.0] {
        let (bx, by) = (cx + side * 21.0 * k, cy + 7.0 * k);
        s = s.fill_path_gradient(
            &ellipse(bx, by, 6.5 * k, 4.0 * k),
            radial(bx, by, 6.5 * k, &[(0.0, c(0.72, 0.16, 15.0).alpha(blush)), (1.0, c(0.72, 0.16, 15.0).alpha(0.0))]),
        );
    }

    // Eyes.
    let blink = t % 4.3 > 4.16 || (mood == Mood::Sleepy && t % 2.6 > 1.6);
    let big = if listening || mood == Mood::Curious { 1.1 } else { 1.0 };
    for side in [-1.0f32, 1.0] {
        let ex = cx + side * 11.5 * k + gx * 1.5 * k;
        let ey = cy - 5.0 * k + gy * 1.0 * k;
        if mood == Mood::Happy {
            let arc = Path::new().move_to([ex - 6.0 * k, ey + 2.0 * k]).quad_to([ex, ey - 6.0 * k], [ex + 6.0 * k, ey + 2.0 * k]);
            s = s.stroke_path(&arc, 2.6 * k, LineCap::Round, ink);
            continue;
        }
        if blink {
            let lid = Path::new().move_to([ex - 6.5 * k, ey]).quad_to([ex, ey + 3.0 * k], [ex + 6.5 * k, ey]);
            s = s.stroke_path(&lid, 2.2 * k, LineCap::Round, ink);
            continue;
        }
        let open = if mood == Mood::Sleepy { 0.5 } else { 1.0 };
        let (erx, ery) = (8.0 * k * big, 9.5 * k * big * open);
        let ey = ey + (1.0 - open) * 3.0 * k;
        s = s.fill_path_gradient(
            &ellipse(ex, ey, erx, ery),
            radial(ex - 1.5 * k, ey - 2.0 * k, 11.0 * k, &[(0.0, Color::WHITE), (0.75, c(0.97, 0.01, 80.0)), (1.0, c(0.86, 0.02, 70.0))]),
        );
        // Iris and pupil follow the gaze, staying inside the eye.
        let (ix, iy) = (ex + gx * 3.0 * k, ey + gy * 3.2 * k * open);
        let ir = 5.4 * k * big;
        let iry = (ir * open).min(ery - 1.0 * k);
        s = s.fill_path_gradient(
            &ellipse(ix, iy, ir, iry),
            radial(ix, iy + 1.5 * k, ir, &[(0.0, c(0.22, 0.04, 40.0)), (0.7, c(0.3, 0.06, 45.0)), (1.0, c(0.4, 0.08, 50.0))]),
        );
        s = s.fill_path(&ellipse(ix, iy, 2.9 * k * big, 2.9 * k * big * open), c(0.12, 0.01, 40.0));
        // Catchlights.
        s = s.fill_path(&ellipse(ix + 1.9 * k, iy - 2.2 * k * open, 1.8 * k, 1.8 * k * open), Color::WHITE);
        s = s.fill_path(&ellipse(ix - 1.7 * k, iy + 1.7 * k * open, 0.8 * k, 0.8 * k * open), Color::WHITE.alpha(0.8));
        if mood == Mood::Sleepy {
            let lid = Path::new().move_to([ex - 8.0 * k, ey - ery + 0.5 * k]).line_to([ex + 8.0 * k, ey - ery + 0.5 * k]);
            s = s.stroke_path(&lid, 2.0 * k, LineCap::Round, ink);
        }
    }

    // Brows: worried when sad, raised when curious or listening.
    if matches!(mood, Mood::Sad | Mood::Curious) || listening {
        for side in [-1.0f32, 1.0] {
            let bx = cx + side * 11.5 * k;
            let by = cy - 17.5 * k;
            let tilt = if mood == Mood::Sad { 2.5 } else { -1.0 };
            let brow = Path::new()
                .move_to([bx - side * 4.5 * k, by - tilt * k])
                .line_to([bx + side * 4.5 * k, by + tilt * k]);
            s = s.stroke_path(&brow, 1.8 * k, LineCap::Round, ink.alpha(0.8));
        }
    }

    // Mouth.
    let (mx, my) = (cx + gx * 1.0 * k, cy + 11.5 * k);
    let mouth_dark = c(0.24, 0.06, 25.0);
    let tongue = c(0.68, 0.13, 15.0);
    if speaking {
        let m = p.mouth.clamp(0.0, 1.0);
        let (mrx, mry) = ((4.5 + m * 1.8) * k, (1.4 + m * 5.6) * k);
        s = s.fill_path(&ellipse(mx, my, mrx, mry), mouth_dark);
        if m > 0.25 {
            s = s.fill_path(&ellipse(mx, my + mry * 0.45, mrx * 0.6, mry * 0.4), tongue);
        }
    } else if mood == Mood::Happy {
        let d = Path::new().move_to([mx - 7.0 * k, my - 1.5 * k]).quad_to([mx, my + 10.0 * k], [mx + 7.0 * k, my - 1.5 * k]).close();
        s = s.fill_path(&d, mouth_dark);
        s = s.fill_path(&ellipse(mx, my + 3.0 * k, 3.5 * k, 1.8 * k), tongue);
    } else if listening {
        s = s.fill_path(&ellipse(mx, my, 2.6 * k, (2.8 + p.mic * 1.5) * k), mouth_dark);
    } else if mood == Mood::Sleepy {
        s = s.fill_path(&ellipse(mx, my, 1.8 * k, 2.2 * k), mouth_dark);
    } else if mood == Mood::Sad {
        let frown = Path::new().move_to([mx - 5.0 * k, my + 2.0 * k]).quad_to([mx, my - 2.5 * k], [mx + 5.0 * k, my + 2.0 * k]);
        s = s.stroke_path(&frown, 2.2 * k, LineCap::Round, ink);
    } else if thinking {
        let hmm = Path::new().move_to([mx - 2.0 * k, my + 0.5 * k]).line_to([mx + 4.5 * k, my - 0.8 * k]);
        s = s.stroke_path(&hmm, 2.2 * k, LineCap::Round, ink);
    } else {
        let smile = Path::new().move_to([mx - 5.5 * k, my - 1.0 * k]).quad_to([mx, my + 4.0 * k], [mx + 5.5 * k, my - 1.0 * k]);
        s = s.stroke_path(&smile, 2.2 * k, LineCap::Round, ink);
    }

    // Thinking: three glowing sparks orbit the head.
    if thinking {
        for i in 0..3 {
            let a = t * 2.4 + i as f32 * TAU / 3.0;
            let (sx, sy) = (cx + a.cos() * 44.0 * k, cy - 6.0 * k + a.sin() * 14.0 * k);
            let front = a.sin() > 0.0;
            let r = if front { 3.2 } else { 2.2 } * k;
            let col = c(0.85, 0.12, 295.0);
            s = s.fill_path_gradient(&ellipse(sx, sy, r * 2.2, r * 2.2), radial(sx, sy, r * 2.2, &[(0.0, col.alpha(0.9)), (0.4, col.alpha(0.5)), (1.0, col.alpha(0.0))]));
        }
    }

    // Listening: sound arcs beside the head that swell with your voice.
    if listening {
        for side in [-1.0f32, 1.0] {
            for i in 0..2 {
                let r = (8.0 + i as f32 * 6.0) * k * (0.8 + p.mic * 0.6);
                let ax = cx + side * (rx + 6.0 * k);
                let arc = Path::new()
                    .move_to([ax, cy - r])
                    .quad_to([ax + side * r * 0.9, cy], [ax, cy + r]);
                s = s.stroke_path(&arc, 2.0 * k, LineCap::Round, c(0.82, 0.14, 55.0).alpha(0.75 - i as f32 * 0.3));
            }
        }
    }

    // Sleepy: drifting z's.
    if mood == Mood::Sleepy {
        for i in 0..2 {
            let phase = (t * 0.6 + i as f32 * 0.5) % 1.0;
            let (zx, zy) = (cx + (26.0 + phase * 10.0) * k, cy - (30.0 + phase * 22.0) * k);
            let z = (4.0 - i as f32) * k;
            let path = Path::new().move_to([zx - z, zy - z]).line_to([zx + z, zy - z]).line_to([zx - z, zy + z]).line_to([zx + z, zy + z]);
            s = s.stroke_path(&path, 1.6 * k, LineCap::Round, Color::WHITE.alpha(0.8 * (1.0 - phase)));
        }
    }
    s
}
