//! Seat, coseat's mascot: a tall, soft lavender plush with a cream face shaped like the logo's
//! tile, tiny bead eyes, and the coseat emblem (two overlapping tiles) held in its paws. The
//! emblem is its status light: the tiles orbit each other while it thinks, and glow with your
//! voice while it listens and with its own while it talks. The face stays small and calm.

use std::f32::consts::{PI, TAU};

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

/// The logo's colours, and the shades drawn with them.
mod ink {
    use rune::Color;
    pub fn lavender() -> Color {
        Color::srgb(0xB7A5DB)
    }
    pub fn lavender_light() -> Color {
        Color::srgb(0xD8CEF1)
    }
    pub fn lavender_deep() -> Color {
        Color::srgb(0x8D78C6)
    }
    pub fn lilac() -> Color {
        Color::srgb(0xC9B8E8)
    }
    pub fn cream() -> Color {
        Color::srgb(0xF3EFE6)
    }
    pub fn plum() -> Color {
        Color::srgb(0x2E2347)
    }
    pub fn blush() -> Color {
        Color::srgb(0xF2A3C0)
    }
}

/// Places design points (a 120-point box, feet near y = 108) on the canvas: scale, lean, squash, hop.
struct Tf {
    k: f32,
    dy: f32,
    sx: f32,
    sy: f32,
    cos: f32,
    sin: f32,
}

const PIVOT: (f32, f32) = (60.0, 108.0);

impl Tf {
    fn flat(k: f32) -> Self {
        Self { k, dy: 0.0, sx: 1.0, sy: 1.0, cos: 1.0, sin: 0.0 }
    }

    fn p(&self, x: f32, y: f32) -> [f32; 2] {
        let (lx, ly) = ((x - PIVOT.0) * self.sx, (y - PIVOT.1) * self.sy);
        let (rx, ry) = (lx * self.cos - ly * self.sin, lx * self.sin + ly * self.cos);
        [(rx + PIVOT.0) * self.k, (ry + PIVOT.1 + self.dy) * self.k]
    }

    fn len(&self, v: f32) -> f32 {
        v * self.k
    }
}

fn poly(tf: &Tf, pts: &[(f32, f32)]) -> Path {
    let mut p = Path::new();
    for (i, &(x, y)) in pts.iter().enumerate() {
        p = if i == 0 { p.move_to(tf.p(x, y)) } else { p.line_to(tf.p(x, y)) };
    }
    p.close()
}

fn ellipse(tf: &Tf, cx: f32, cy: f32, rx: f32, ry: f32) -> Path {
    let pts: Vec<_> = (0..36).map(|i| i as f32 * TAU / 36.0).map(|a| (cx + a.cos() * rx, cy + a.sin() * ry)).collect();
    poly(tf, &pts)
}

/// A squircle, the logo tile's shape, turned by `rot`.
fn squircle(tf: &Tf, cx: f32, cy: f32, a: f32, b: f32, rot: f32) -> Path {
    let (c, s) = (rot.cos(), rot.sin());
    let pts: Vec<_> = (0..48)
        .map(|i| i as f32 * TAU / 48.0)
        .map(|t| {
            let (x, y) = (a * t.cos().signum() * t.cos().abs().powf(0.62), b * t.sin().signum() * t.sin().abs().powf(0.62));
            (cx + x * c - y * s, cy + x * s + y * c)
        })
        .collect();
    poly(tf, &pts)
}

/// The body's outline: a tall bean, round on top, a little wider and flatter at the bottom, with
/// a soft fuzzy edge.
fn body_outline(fuzz: f32) -> Vec<(f32, f32)> {
    let n = 150;
    (0..n)
        .map(|i| {
            let a = i as f32 * TAU / n as f32;
            // Top half is a dome; bottom half widens and flattens.
            let (sx, sy) = if a.sin() < 0.0 { (31.0, 46.0) } else { (34.0, 30.0) };
            let (x, y) = (a.cos(), a.sin());
            let flat = if y > 0.0 { y.abs().powf(0.75).copysign(y) } else { y };
            let r = 1.0 + fuzz * (0.6 * (i as f32 * 2.9).sin() + 0.4 * (i as f32 * 7.7).sin());
            (60.0 + x * sx * r, 64.0 + flat * sy * r)
        })
        .collect()
}

/// A cheap repeatable "random" number in 0..1.
fn hash(i: u32) -> f32 {
    let x = i.wrapping_mul(2_654_435_761) ^ 0x9E37_79B9;
    let x = (x ^ (x >> 15)).wrapping_mul(0x2C1B_3C6D);
    ((x ^ (x >> 12)) & 0xFFFF) as f32 / 65535.0
}

fn glow(tf: &Tf, cx: f32, cy: f32, r: f32, c: Color, a: f32) -> (Path, Gradient) {
    (ellipse(tf, cx, cy, r, r), Gradient::radial(tf.p(cx, cy), [tf.len(r), tf.len(r)], [(0.0, c.alpha(a)), (0.5, c.alpha(a * 0.4)), (1.0, c.alpha(0.0))]))
}

/// Seat in a `size`-point square.
pub fn draw(p: &Pose, size: f32) -> Shape {
    let t = p.t;
    let speaking = p.status == Status::Speaking;
    let listening = matches!(p.status, Status::Listening | Status::Dictating);
    let thinking = p.status == Status::Thinking;
    let mood = if p.status == Status::Error { Mood::Sad } else { p.mood };
    let (gx, gy) = (p.gaze.0.clamp(-1.0, 1.0), p.gaze.1.clamp(-1.0, 1.0));
    let detail = size >= 64.0;

    // Motion: slow breathing, a hop when cheered, a lean that says what it's doing.
    let breathe = (t * 1.8).sin() * 0.018;
    let hop = -(t * 9.0).sin().abs() * 9.0 * p.bounce;
    let talk = if speaking { p.mouth * 0.035 } else { 0.0 };
    let lean = match mood {
        Mood::Curious => 0.11,
        Mood::Sad => -0.05,
        Mood::Sleepy => 0.08 + (t * 0.8).sin() * 0.025,
        _ if listening => -0.07,
        _ if thinking => 0.04 + (t * 1.1).sin() * 0.02,
        _ => (t * 0.6).sin() * 0.02 + gx * 0.035,
    };
    let slump = if matches!(mood, Mood::Sad | Mood::Sleepy) { 0.04 } else { 0.0 };
    let tf = Tf { k: size / 120.0, dy: hop, sx: 1.0 + breathe * 0.6 + slump, sy: 1.0 - breathe * 0.4 + talk - slump, cos: lean.cos(), sin: lean.sin() };
    let ground = Tf::flat(tf.k);

    let mut s = Shape::new();

    // The emblem's light, which also washes the world around it.
    let light = if listening {
        0.45 + p.mic * 0.55
    } else if thinking {
        0.55 + (t * 4.0).sin() * 0.15
    } else if speaking {
        0.35 + p.mouth * 0.6
    } else if mood == Mood::Sleepy {
        0.08
    } else {
        0.22 + (t * 1.8).sin() * 0.05
    };
    if light > 0.3 {
        let (path, g) = glow(&ground, 60.0, 72.0, 58.0, ink::lilac(), (light - 0.3) * 0.9);
        s = s.fill_path_gradient(&path, g);
    }

    // Shadow on the ground, smaller while it's in the air.
    let sh = 1.0 + hop / 40.0;
    s = s.fill_path_gradient(
        &ellipse(&ground, 60.0, 102.5, 30.0 * sh, 4.2 * sh),
        Gradient::radial(ground.p(60.0, 102.5), [ground.len(30.0 * sh), ground.len(4.5 * sh)], [(0.0, Color::BLACK.alpha(0.3)), (1.0, Color::BLACK.alpha(0.0))]),
    );

    // Feet peeking out from under the fluff.
    for (i, x) in [48.0f32, 72.0].into_iter().enumerate() {
        let step = if p.bounce > 0.0 { ((t * 9.0) + i as f32 * PI).sin().max(0.0) * 2.5 * p.bounce } else { 0.0 };
        s = s.fill_path(&ellipse(&tf, x, 97.5 - step, 8.5, 5.0), ink::lavender_deep());
    }

    // The body: fluffy lavender, lit from the upper left, darker underneath.
    let outline = body_outline(if detail { 0.012 } else { 0.0 });
    let body = poly(&tf, &outline);
    s = s.fill_path_gradient(
        &body,
        Gradient::radial(tf.p(46.0, 34.0), [tf.len(86.0), tf.len(86.0)], [(0.0, ink::lavender_light()), (0.42, ink::lavender()), (1.0, ink::lavender_deep())]),
    );
    if detail {
        // Plush: short tufts of fur, lighter on the lit side.
        for i in 0..90u32 {
            let (u, v) = (hash(i * 2), hash(i * 2 + 1));
            let x = 32.0 + u * 56.0;
            let y = 22.0 + v * 80.0;
            // Keep inside the bean, and off the face.
            let inside = ((x - 60.0) / 30.0).powi(2) + ((y - 64.0) / if y < 64.0 { 44.0 } else { 30.0 }).powi(2) < 0.9;
            let on_face = ((x - 60.0) / 23.0).powi(2) + ((y - 47.0) / 19.0).powi(2) < 1.0;
            if !inside || on_face {
                continue;
            }
            let ang = PI / 2.0 + (x - 60.0) * 0.02 + (hash(i + 500) - 0.5) * 0.8;
            let len = 2.2 + hash(i + 900) * 1.6;
            let lit = x + y < 105.0;
            let c = if lit { Color::WHITE.alpha(0.22) } else { ink::lavender_deep().alpha(0.35) };
            let tuft = Path::new().move_to(tf.p(x, y)).line_to(tf.p(x + ang.cos() * len, y + ang.sin() * len));
            s = s.stroke_path(&tuft, tf.len(1.0), LineCap::Round, c);
        }
    }

    // The face: the logo's cream tile, set into the hood with a soft shadow round it.
    let (fx, fy) = (60.0 + gx * 1.2, 47.0 + gy * 0.8);
    s = s.fill_path(&squircle(&tf, fx, fy + 1.2, 20.5, 17.0, 0.0), ink::lavender_deep().alpha(0.55));
    s = s.fill_path_gradient(
        &squircle(&tf, fx, fy, 19.0, 15.5, 0.0),
        Gradient::radial(tf.p(fx - 6.0, fy - 7.0), [tf.len(30.0), tf.len(30.0)], [(0.0, Color::srgb(0xFFFDF8)), (0.6, ink::cream()), (1.0, Color::srgb(0xE6DDD0))]),
    );

    // Cheeks.
    let blush = if mood == Mood::Happy { 0.7 } else { 0.45 };
    for x in [fx - 11.5, fx + 11.5] {
        let (path, g) = glow(&tf, x, fy + 5.5, 4.6, ink::blush(), blush);
        s = s.fill_path_gradient(&path, g);
    }

    // Eyes: tiny plum beads, wide apart; they're what make it calm.
    let blink = t % 4.6 > 4.47;
    let (ex, ey) = (gx * 2.0, fy - 1.0 + gy * 1.4);
    let big = if listening || mood == Mood::Curious { 1.2 } else { 1.0 };
    for x in [fx - 8.0, fx + 8.0] {
        let x = x + ex;
        match mood {
            Mood::Happy => {
                let arc = Path::new().move_to(tf.p(x - 3.2, ey + 1.2)).quad_to(tf.p(x, ey - 3.4), tf.p(x + 3.2, ey + 1.2));
                s = s.stroke_path(&arc, tf.len(1.8), LineCap::Round, ink::plum());
            }
            Mood::Sleepy => {
                let arc = Path::new().move_to(tf.p(x - 3.0, ey)).quad_to(tf.p(x, ey + 2.4), tf.p(x + 3.0, ey));
                s = s.stroke_path(&arc, tf.len(1.6), LineCap::Round, ink::plum());
            }
            _ if blink => {
                let lid = Path::new().move_to(tf.p(x - 2.8, ey + 0.5)).line_to(tf.p(x + 2.8, ey + 0.5));
                s = s.stroke_path(&lid, tf.len(1.6), LineCap::Round, ink::plum());
            }
            _ => {
                s = s.fill_path(&ellipse(&tf, x, ey, 2.5 * big, 2.9 * big), ink::plum());
                s = s.fill_path(&ellipse(&tf, x + 0.9, ey - 1.0, 0.8 * big, 0.8 * big), Color::WHITE.alpha(0.9));
            }
        }
    }
    if mood == Mood::Sad {
        for (x, side) in [(fx - 8.0, -1.0f32), (fx + 8.0, 1.0)] {
            let brow = Path::new().move_to(tf.p(x + ex - side * 3.0, ey - 6.5)).line_to(tf.p(x + ex + side * 3.0, ey - 4.8));
            s = s.stroke_path(&brow, tf.len(1.3), LineCap::Round, ink::plum().alpha(0.8));
        }
    }

    // Mouth: small.
    let (mx, my) = (fx + ex * 0.4, fy + 6.2);
    if speaking {
        let m = p.mouth.clamp(0.0, 1.0);
        s = s.fill_path(&ellipse(&tf, mx, my + 0.5, 1.9 + m * 1.2, 0.8 + m * 2.8), ink::plum());
    } else if mood == Mood::Happy {
        let d = Path::new().move_to(tf.p(mx - 3.4, my - 0.6)).quad_to(tf.p(mx, my + 4.6), tf.p(mx + 3.4, my - 0.6)).close();
        s = s.fill_path(&d, ink::plum());
    } else if listening {
        s = s.fill_path(&ellipse(&tf, mx, my + 0.4, 1.3, 1.5 + p.mic * 0.8), ink::plum());
    } else if mood == Mood::Sad {
        let frown = Path::new().move_to(tf.p(mx - 2.6, my + 1.4)).quad_to(tf.p(mx, my - 1.0), tf.p(mx + 2.6, my + 1.4));
        s = s.stroke_path(&frown, tf.len(1.4), LineCap::Round, ink::plum());
    } else if !matches!(mood, Mood::Sleepy) {
        let smile = Path::new().move_to(tf.p(mx - 2.8, my - 0.4)).quad_to(tf.p(mx, my + 2.2), tf.p(mx + 2.8, my - 0.4));
        s = s.stroke_path(&smile, tf.len(1.4), LineCap::Round, ink::plum());
    }

    // The emblem, held up in front: two tiles. Thinking spins them round each other; it's raised
    // to show you when you hover, and lowered when sad or sleepy.
    let lift = match mood {
        Mood::Curious => -6.0,
        Mood::Sad | Mood::Sleepy => 4.0,
        _ if p.bounce > 0.2 => -8.0 * p.bounce,
        _ => 0.0,
    };
    let (cx, cy) = (60.0, 78.0 + lift);
    let spin = if thinking { t * 2.6 } else { 0.0 };
    let r = 5.6;
    let (a1, a2) = (spin + PI * 1.25, spin + PI * 0.25);
    let (t1, t2) = ((cx + a1.cos() * r, cy + a1.sin() * r), (cx + a2.cos() * r, cy + a2.sin() * r));
    let (path, g) = glow(&tf, cx, cy, 15.0 + light * 6.0, Color::WHITE, 0.35 + light * 0.5);
    s = s.fill_path_gradient(&path, g);
    let tilt = if thinking { spin * 0.5 } else { (t * 1.2).sin() * 0.06 };
    s = s.fill_path(&squircle(&tf, t1.0, t1.1, 8.2, 8.2, tilt), ink::cream());
    s = s.fill_path(&squircle(&tf, t2.0, t2.1, 8.2, 8.2, tilt), ink::cream().mix(Color::WHITE, 0.4));
    // Where they overlap, the logo's lilac.
    s = s.fill_path(&squircle(&tf, cx, cy, 3.0, 3.0, tilt), ink::lilac().mix(ink::lavender(), light * 0.5));

    // Paws holding it, one waving hello when you come near.
    let wave = mood == Mood::Curious;
    let left = (cx - 15.5, cy + 2.0);
    let right = if wave { (88.0 + (t * 8.0).sin() * 3.0, 54.0) } else { (cx + 15.5, cy + 2.0) };
    for (x, y) in [left, right] {
        s = s.fill_path_gradient(
            &ellipse(&tf, x, y, 5.4, 5.8),
            Gradient::radial(tf.p(x - 2.0, y - 2.0), [tf.len(8.0), tf.len(8.0)], [(0.0, ink::lavender_light()), (1.0, ink::lavender())]),
        );
    }

    // Sound rings off the emblem while it listens.
    if listening {
        for i in 0..2 {
            let rr = 14.0 + i as f32 * 6.0 + p.mic * 5.0;
            s = s.stroke_path(&ellipse(&tf, cx, cy, rr, rr), tf.len(1.2), LineCap::Round, Color::WHITE.alpha((0.5 - i as f32 * 0.22) * (0.4 + p.mic)));
        }
    }

    // Sleepy: drifting z's.
    if mood == Mood::Sleepy {
        for i in 0..2 {
            let phase = (t * 0.55 + i as f32 * 0.5) % 1.0;
            let (zx, zy) = (88.0 + phase * 10.0, 24.0 - phase * 16.0);
            let z = 3.4 - i as f32 * 0.9;
            let path = Path::new().move_to(ground.p(zx - z, zy - z)).line_to(ground.p(zx + z, zy - z)).line_to(ground.p(zx - z, zy + z)).line_to(ground.p(zx + z, zy + z));
            s = s.stroke_path(&path, ground.len(1.5), LineCap::Round, ink::lavender_deep().alpha(0.9 * (1.0 - phase)));
        }
    }
    s
}
