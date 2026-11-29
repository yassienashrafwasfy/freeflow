//! FreeFlow native accelerator.
//!
//! Pure Rust cores (`xml`, `voc`, `yolo`, `coco`, `pycompat`) hold the logic and are
//! unit-tested without Python; the `python` feature adds the thin PyO3 layer. Every
//! function returns `None` to mean "I decline, run the Python reference": the extension
//! never raises for bad input and never produces a result the Python code would not.

pub mod coco;
pub mod model;
pub mod pycompat;
pub mod voc;
pub mod xml;
pub mod yolo;

#[cfg(feature = "python")]
mod python;
