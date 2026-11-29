#![forbid(unsafe_code)]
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
