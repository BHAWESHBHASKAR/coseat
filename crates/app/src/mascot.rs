//! Seat, coseat's mascot, in coseat's colours: a cream cushion of a creature with a lavender
//! backrest peeking out behind it, like the two tiles of the logo. It has arms and feet, so it
//! acts out what coseat is doing: a hand to its ear while it listens, a hand on its chin while it
//! thinks, gestures while it talks, a wave when you come near, arms up when it's done.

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

/// The logo's colours, and the darker ones drawn with them.
mod ink {
    use rune::Color;
    pub fn lavender() -> Color {
        Color::srgb(0xB7A5DB)
    }
    pub fn lilac() -> Color {
        Color::srgb(0xC9B8E8)
    }
    pub fn cream() -> Color {
        Color::srgb(0xF3EFE6)
    }
    /// Cream in shade, for the body's lower side.
    pub fn cream_shade() -> Color {
        Color::srgb(0xDCD3E6)
    }
    /// Deep plum for eyes and mouth.
    pub fn plum() -> Color {
        Color::srgb(0x3A2D57)
    }
    pub fn edge() -> Color {
        Color::srgb(0x8A78B4)
    }
    pub fn blush() -> Color {
        Color::srgb(0xF0A6C4)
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
    fn p(&self, x: f32, y: f32) -> [f32; 2] {
        let (lx, ly) = ((x - PIVOT.0) * self.sx, (y - PIVOT.1) * self.sy);
        let (rx, ry) = (lx * self.cos - ly * self.sin, lx * self.sin + ly * self.cos);
        [(rx + PIVOT.0) * self.k, (ry + PIVOT.1 + self.dy) * self.k]
    }

    fn len(&self, v: f32) -> f32 {
        v * self.k
    }
}

fn ellipse(tf: &Tf, cx: f32, cy: f32, rx: f32, ry: f32) -> Path {
    let mut p = Path::new();
    for i in 0..40 {
        let a = i as f32 * TAU / 40.0;
        let pt = tf.p(cx + a.cos() * rx, cy + a.sin() * ry);
        p = if i == 0 { p.move_to(pt) } else { p.line_to(pt) };
    }
    p.close()
}

/// A rounded rectangle; `r` is each corner's radius: top-left, top-right, bottom-right, bottom-left.
fn rrect(tf: &Tf, x0: f32, y0: f32, x1: f32, y1: f32, r: [f32; 4]) -> Path {
    let [tl, tr, br, bl] = r;
    Path::new()
        .move_to(tf.p(x0 + tl, y0))
        .line_to(tf.p(x1 - tr, y0))
        .quad_to(tf.p(x1, y0), tf.p(x1, y0 + tr))
        .line_to(tf.p(x1, y1 - br))
        .quad_to(tf.p(x1, y1), tf.p(x1 - br, y1))
        .line_to(tf.p(x0 + bl, y1))
        .quad_to(tf.p(x0, y1), tf.p(x0, y1 - bl))
        .line_to(tf.p(x0, y0 + tl))
        .quad_to(tf.p(x0, y0), tf.p(x0 + tl, y0))
        .close()
}

/// A soft round glow of `c` at `a` opacity.
fn glow(tf: &Tf, cx: f32, cy: f32, r: f32, c: Color, a: f32) -> (Path, Gradient) {
    let centre = tf.p(cx, cy);
    (
        ellipse(tf, cx, cy, r, r),
        Gradient::radial(centre, [tf.len(r), tf.len(r)], [(0.0, c.alpha(a)), (0.55, c.alpha(a * 0.45)), (1.0, c.alpha(0.0))]),
    )
}

/// An arm from the shoulder to the hand, as an outlined capsule.
fn arm(s: Shape, tf: &Tf, from: (f32, f32), to: (f32, f32)) -> Shape {
    let mid = ((from.0 + to.0) / 2.0, (from.1 + to.1) / 2.0 + 2.0);
    let path = Path::new().move_to(tf.p(from.0, from.1)).quad_to(tf.p(mid.0, mid.1), tf.p(to.0, to.1));
    s.stroke_path(&path, tf.len(13.0), LineCap::Round, ink::edge()).stroke_path(&path, tf.len(10.2), LineCap::Round, ink::cream())
}

/// Seat in a `size`-point square.
pub fn draw(p: &Pose, size: f32) -> Shape {
    let t = p.t;
    let speaking = p.status == Status::Speaking;
    let listening = matches!(p.status, Status::Listening | Status::Dictating);
    let thinking = p.status == Status::Thinking;
    let mood = if p.status == Status::Error { Mood::Sad } else { p.mood };
    let (gx, gy) = (p.gaze.0.clamp(-1.0, 1.0), p.gaze.1.clamp(-1.0, 1.0));

    // Body motion: breathe, hop when cheered, lean into what it's doing.
    let breathe = (t * 2.0).sin() * 0.015;
    let hop = -(t * 10.0).sin().abs() * 10.0 * p.bounce;
    let talk = if speaking { p.mouth * 0.04 } else { 0.0 };
    let lean = match mood {
        Mood::Curious => 0.09,
        Mood::Sad => -0.04,
        Mood::Sleepy => 0.07 + (t * 0.9).sin() * 0.02,
        _ if listening => -0.06,
        _ if thinking => 0.05,
        _ => (t * 0.7).sin() * 0.015 + gx * 0.03,
    };
    let slump = if matches!(mood, Mood::Sad | Mood::Sleepy) { 0.05 } else { 0.0 };
    let tf = Tf {
        k: size / 120.0,
        dy: hop,
        sx: 1.0 + breathe * 0.5 + talk * 0.5 + slump,
        sy: 1.0 - breathe * 0.5 + talk - slump,
        cos: lean.cos(),
        sin: lean.sin(),
    };
    let ground = Tf { k: tf.k, dy: 0.0, sx: 1.0, sy: 1.0, cos: 1.0, sin: 0.0 };

    let mut s = Shape::new();

    // Aura: lilac with your voice, lavender while thinking, soft while talking.
    let aura = if listening {
        Some((ink::lilac(), 0.45 + p.mic * 0.45))
    } else if thinking {
        Some((ink::lavender(), 0.5 + (t * 3.0).sin() * 0.12))
    } else if speaking {
        Some((ink::lilac(), 0.25 + p.mouth * 0.35))
    } else {
        None
    };
    if let Some((c, a)) = aura {
        let (path, g) = glow(&ground, 60.0, 68.0, 56.0, c, a);
        s = s.fill_path_gradient(&path, g);
    }

    // Shadow on the ground shrinks as it hops.
    let sh = 1.0 + hop / 40.0;
    s = s.fill_path_gradient(
        &ellipse(&ground, 60.0, 111.0, 30.0 * sh, 4.5 * sh),
        Gradient::radial(ground.p(60.0, 111.0), [ground.len(30.0 * sh), ground.len(5.0 * sh)], [(0.0, Color::BLACK.alpha(0.32)), (1.0, Color::BLACK.alpha(0.0))]),
    );

    // Feet: two lavender nubs, stepping when happy.
    for (i, x) in [47.0f32, 73.0].into_iter().enumerate() {
        let step = if p.bounce > 0.0 { ((t * 10.0) + i as f32 * PI).sin().max(0.0) * 3.0 * p.bounce } else { 0.0 };
        let foot = ellipse(&ground, x, 106.0 - step + hop, 9.5, 5.5);
        s = s.fill_path(&foot, ink::lavender()).stroke_path(&foot, ground.len(1.2), LineCap::Round, ink::edge());
    }

    // The backrest: the logo's lavender tile, peeking out behind and above.
    let back = rrect(&tf, 18.0, 28.0, 78.0, 86.0, [17.0; 4]);
    s = s.fill_path_gradient(&back, Gradient::linear(tf.p(18.0, 28.0), tf.p(78.0, 86.0), [(0.0, Color::srgb(0xCBBDEA)), (1.0, ink::lavender())]));
    s = s.stroke_path(&back, tf.len(1.4), LineCap::Round, ink::edge());

    // The body: the cream tile, lit from the top left.
    let body = rrect(&tf, 30.0, 40.0, 92.0, 102.0, [20.0; 4]);
    s = s.fill_path_gradient(
        &body,
        Gradient::radial(tf.p(46.0, 50.0), [tf.len(70.0), tf.len(70.0)], [(0.0, Color::WHITE), (0.45, ink::cream()), (1.0, ink::cream_shade())]),
    );
    // Where the two tiles overlap, the logo's lilac, kept to a band above the face.
    s = s.fill_path(&rrect(&tf, 30.0, 40.0, 78.0, 52.0, [20.0, 0.0, 10.0, 0.0]), ink::lilac().alpha(0.85));
    s = s.stroke_path(&body, tf.len(1.6), LineCap::Round, ink::edge());
    // A lilac seat cushion for a belly.
    s = s.fill_path(&rrect(&tf, 44.0, 89.0, 78.0, 97.0, [4.0; 4]), ink::lilac().alpha(0.7));

    // Cheeks.
    let blush = if mood == Mood::Happy { 0.6 } else { 0.35 };
    for x in [41.0f32, 81.0] {
        let (path, g) = glow(&tf, x, 77.0, 6.5, ink::blush(), blush);
        s = s.fill_path_gradient(&path, g);
    }

    // Eyes: tall plum ovals with catchlights.
    let blink = t % 4.1 > 3.97;
    let (ex, ey) = (gx * 3.0, 68.0 + gy * 2.2);
    let big = if listening || mood == Mood::Curious { 1.12 } else { 1.0 };
    for x in [50.0f32, 72.0] {
        let x = x + ex;
        match mood {
            Mood::Happy => {
                let arc = Path::new().move_to(tf.p(x - 5.5, ey + 2.0)).quad_to(tf.p(x, ey - 6.0), tf.p(x + 5.5, ey + 2.0));
                s = s.stroke_path(&arc, tf.len(2.6), LineCap::Round, ink::plum());
            }
            Mood::Sleepy => {
                let arc = Path::new().move_to(tf.p(x - 5.0, ey)).quad_to(tf.p(x, ey + 4.0), tf.p(x + 5.0, ey));
                s = s.stroke_path(&arc, tf.len(2.4), LineCap::Round, ink::plum());
            }
            _ if blink => {
                let lid = Path::new().move_to(tf.p(x - 5.0, ey + 1.0)).quad_to(tf.p(x, ey + 3.0), tf.p(x + 5.0, ey + 1.0));
                s = s.stroke_path(&lid, tf.len(2.4), LineCap::Round, ink::plum());
            }
            _ => {
                s = s.fill_path(&ellipse(&tf, x, ey, 4.6 * big, 6.4 * big), ink::plum());
                s = s.fill_path(&ellipse(&tf, x + 1.6 + gx * 0.6, ey - 2.4, 1.7 * big, 1.9 * big), Color::WHITE);
                s = s.fill_path(&ellipse(&tf, x - 1.6, ey + 2.6, 0.8, 0.8), Color::WHITE.alpha(0.75));
            }
        }
    }
    // Brows for worry, and for curiosity or listening.
    if mood == Mood::Sad || mood == Mood::Curious || listening {
        for (x, side) in [(50.0f32, -1.0f32), (72.0, 1.0)] {
            let tilt = if mood == Mood::Sad { 2.2 } else { -1.2 };
            let brow = Path::new().move_to(tf.p(x + ex - side * 4.5, 58.5 - tilt)).line_to(tf.p(x + ex + side * 4.5, 58.5 + tilt));
            s = s.stroke_path(&brow, tf.len(1.8), LineCap::Round, ink::plum().alpha(0.85));
        }
    }

    // Mouth.
    let (mx, my) = (61.0 + ex * 0.5, 80.0);
    let tongue = Color::srgb(0xE58BAA);
    if speaking {
        let m = p.mouth.clamp(0.0, 1.0);
        let (rx, ry) = (3.6 + m * 1.6, 1.3 + m * 4.6);
        s = s.fill_path(&ellipse(&tf, mx, my, rx, ry), ink::plum());
        if m > 0.3 {
            s = s.fill_path(&ellipse(&tf, mx, my + ry * 0.45, rx * 0.6, ry * 0.4), tongue);
        }
    } else if mood == Mood::Happy {
        let d = Path::new().move_to(tf.p(mx - 6.0, my - 1.5)).quad_to(tf.p(mx, my + 8.5), tf.p(mx + 6.0, my - 1.5)).close();
        s = s.fill_path(&d, ink::plum());
        s = s.fill_path(&ellipse(&tf, mx, my + 2.6, 3.0, 1.5), tongue);
    } else if listening {
        s = s.fill_path(&ellipse(&tf, mx, my, 2.3, 2.6 + p.mic * 1.4), ink::plum());
    } else if mood == Mood::Sleepy {
        s = s.fill_path(&ellipse(&tf, mx, my + 1.0, 1.6, 2.0), ink::plum());
    } else if mood == Mood::Sad {
        let frown = Path::new().move_to(tf.p(mx - 4.5, my + 2.0)).quad_to(tf.p(mx, my - 2.5), tf.p(mx + 4.5, my + 2.0));
        s = s.stroke_path(&frown, tf.len(2.2), LineCap::Round, ink::plum());
    } else if thinking {
        let hmm = Path::new().move_to(tf.p(mx - 3.0, my + 0.5)).line_to(tf.p(mx + 3.5, my - 0.8));
        s = s.stroke_path(&hmm, tf.len(2.2), LineCap::Round, ink::plum());
    } else {
        let smile = Path::new().move_to(tf.p(mx - 5.0, my - 1.0)).quad_to(tf.p(mx, my + 3.8), tf.p(mx + 5.0, my - 1.0));
        s = s.stroke_path(&smile, tf.len(2.2), LineCap::Round, ink::plum());
    }

    // Arms, by what it's doing.
    let (l_sh, r_sh) = ((31.0, 74.0), (91.0, 74.0));
    let swing = (t * 1.6).sin() * 1.5;
    let (lh, rh) = if p.bounce > 0.3 || (mood == Mood::Happy && p.bounce > 0.0) {
        ((16.0, 46.0 + (t * 10.0).sin() * 3.0), (104.0, 46.0 - (t * 10.0).sin() * 3.0))
    } else if mood == Mood::Curious {
        // A wave hello.
        ((22.0, 90.0 + swing), (106.0 + (t * 9.0).sin() * 5.0, 48.0))
    } else if listening {
        // A hand cupped to the ear.
        ((20.0, 56.0 - p.mic * 2.0), (100.0, 92.0 + swing))
    } else if thinking {
        // A hand on the chin.
        ((22.0, 92.0 + swing), (70.0, 90.0))
    } else if speaking {
        ((20.0, 84.0 - p.mouth * 4.0), (102.0, 78.0 - p.mouth * 10.0 + (t * 3.0).sin() * 2.0))
    } else if matches!(mood, Mood::Sad | Mood::Sleepy) {
        ((28.0, 98.0), (94.0, 98.0))
    } else {
        ((21.0, 92.0 + swing), (99.0, 92.0 - swing))
    };
    s = arm(s, &tf, l_sh, lh);
    s = arm(s, &tf, r_sh, rh);

    // Thinking: three lavender sparks orbit above.
    if thinking {
        for i in 0..3 {
            let a = t * 2.4 + i as f32 * TAU / 3.0;
            let (sx, sy) = (60.0 + a.cos() * 40.0, 22.0 + a.sin() * 8.0);
            let r = if a.sin() > 0.0 { 6.5 } else { 4.5 };
            let (path, g) = glow(&ground, sx, sy, r, Color::srgb(0x9C86D0), 0.95);
            s = s.fill_path_gradient(&path, g);
        }
    }

    // Listening: sound arcs by the cupped ear, swelling with your voice.
    if listening {
        for i in 0..2 {
            let r = (6.0 + i as f32 * 5.0) * (0.85 + p.mic * 0.5);
            let arc = Path::new().move_to(tf.p(12.0, 54.0 - r)).quad_to(tf.p(12.0 - r * 0.9, 54.0), tf.p(12.0, 54.0 + r));
            s = s.stroke_path(&arc, tf.len(2.0), LineCap::Round, ink::edge().alpha(0.9 - i as f32 * 0.35));
        }
    }

    // Sleepy: drifting z's.
    if mood == Mood::Sleepy {
        for i in 0..2 {
            let phase = (t * 0.6 + i as f32 * 0.5) % 1.0;
            let (zx, zy) = (90.0 + phase * 10.0, 30.0 - phase * 20.0);
            let z = 3.8 - i as f32;
            let path = Path::new().move_to(ground.p(zx - z, zy - z)).line_to(ground.p(zx + z, zy - z)).line_to(ground.p(zx - z, zy + z)).line_to(ground.p(zx + z, zy + z));
            s = s.stroke_path(&path, ground.len(1.6), LineCap::Round, ink::edge().alpha(0.9 * (1.0 - phase)));
        }
    }
    s
}
