//! Plain Rust mirrors of `export.Annotation` / `export.AnnotatedImage`.

/// A box in pixels, top-left origin (`geometry.Box`).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Rect {
    pub x: f64,
    pub y: f64,
    pub w: f64,
    pub h: f64,
}

impl Rect {
    pub fn x2(&self) -> f64 {
        self.x + self.w
    }

    pub fn y2(&self) -> f64 {
        self.y + self.h
    }

    pub fn cx(&self) -> f64 {
        self.x + self.w / 2.0
    }

    pub fn cy(&self) -> f64 {
        self.y + self.h / 2.0
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct Annotation {
    pub class_name: String,
    pub rect: Rect,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Image {
    pub file_name: String,
    pub width: i64,
    pub height: i64,
    pub annotations: Vec<Annotation>,
}

/// An integer that converts to `f64` without rounding (what Python's `int / float`
/// arithmetic would also get exactly right).
pub fn exact_f64(v: i64) -> Option<f64> {
    (v.unsigned_abs() <= 1 << 53).then_some(v as f64)
}
