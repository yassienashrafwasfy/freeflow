//! The PyO3 layer: argument extraction and result conversion only.
//!
//! Extraction is strict and duck-typed on exact builtin types (`str`, `int`, `float`):
//! anything else (a subclass, a bool, a numpy scalar, a lone surrogate) yields `None`
//! so the Python reference runs and behaves exactly as it always did.

use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyFloat, PyInt, PyList, PyString, PyTuple};

use crate::model::{Annotation, Image, Rect};
use crate::voc::{self, VocBox};
use crate::{coco, yolo};

/// `(is_annotation, filename, (width, height) | None, [(name, x, y, w, h), ...])`
type VocRead = (bool, String, Option<(i64, i64)>, Vec<VocBox>);

#[pyo3::pymodule]
mod freeflow_native {
    use super::*;

    /// Read one Pascal VOC annotation file; `None` when the Python parser must decide.
    #[pyfunction]
    fn voc_read(py: Python<'_>, data: &[u8]) -> Option<VocRead> {
        py.detach(|| voc::read(data))
            .map(|d| (d.is_annotation, d.filename, d.size, d.boxes))
    }

    /// The Pascal VOC XML of an `AnnotatedImage`; `None` when Python must write it.
    #[pyfunction]
    fn voc_write(image: &Bound<'_, PyAny>) -> Option<String> {
        voc::write(&extract_image(image)?)
    }

    /// The YOLO label text of an `AnnotatedImage`; `None` when Python must write it.
    #[pyfunction]
    fn yolo_text(image: &Bound<'_, PyAny>, classes: &Bound<'_, PyAny>) -> Option<String> {
        yolo::text(&extract_image(image)?, &extract_classes(classes)?)
    }

    /// Parse one YOLO label file against `class_count` classes; `None` when the
    /// Python parser must decide.
    #[pyfunction]
    fn yolo_read(py: Python<'_>, data: &[u8], class_count: usize) -> Option<Vec<yolo::YoloBox>> {
        py.detach(|| yolo::read(data, class_count))
    }

    /// The COCO JSON of a sequence of `AnnotatedImage`; `None` when Python must write it.
    #[pyfunction]
    fn coco_json(
        py: Python<'_>,
        images: &Bound<'_, PyAny>,
        classes: &Bound<'_, PyAny>,
    ) -> Option<String> {
        let classes = extract_classes(classes)?;
        let mut parsed = Vec::new();
        for item in plain_sequence(images)? {
            parsed.push(extract_image(&item.ok()?)?);
        }
        py.detach(|| coco::json(&parsed, &classes))
    }
}

/// A Python `str`, exactly of that type (lone surrogates fail to convert: declined).
fn exact_str(value: &Bound<'_, PyAny>) -> Option<String> {
    value
        .is_exact_instance_of::<PyString>()
        .then(|| value.extract::<String>().ok())
        .flatten()
}

/// A Python `int` that fits `i64`, exactly of that type (no bools or subclasses).
fn exact_int(value: &Bound<'_, PyAny>) -> Option<i64> {
    value
        .is_exact_instance_of::<PyInt>()
        .then(|| value.extract::<i64>().ok())
        .flatten()
}

/// A Python `float`, exactly of that type (no ints, bools or subclasses).
fn exact_float(value: &Bound<'_, PyAny>) -> Option<f64> {
    value
        .is_exact_instance_of::<PyFloat>()
        .then(|| value.extract::<f64>().ok())
        .flatten()
}

/// Iterates a `list` or `tuple` only: anything else (a generator, say) could not be
/// read again if the Python reference has to run after this function declined.
fn plain_sequence<'py>(value: &Bound<'py, PyAny>) -> Option<Bound<'py, pyo3::types::PyIterator>> {
    (value.is_exact_instance_of::<PyList>() || value.is_exact_instance_of::<PyTuple>())
        .then(|| value.try_iter().ok())
        .flatten()
}

fn extract_classes(classes: &Bound<'_, PyAny>) -> Option<Vec<String>> {
    plain_sequence(classes)?
        .map(|c| exact_str(&c.ok()?))
        .collect()
}

fn extract_rect(boxed: &Bound<'_, PyAny>) -> Option<Rect> {
    let py = boxed.py();
    Some(Rect {
        x: exact_float(&boxed.getattr(intern!(py, "x")).ok()?)?,
        y: exact_float(&boxed.getattr(intern!(py, "y")).ok()?)?,
        w: exact_float(&boxed.getattr(intern!(py, "w")).ok()?)?,
        h: exact_float(&boxed.getattr(intern!(py, "h")).ok()?)?,
    })
}

/// An `AnnotatedImage` (`file_name`, `width`, `height`, `annotations`).
fn extract_image(image: &Bound<'_, PyAny>) -> Option<Image> {
    let py = image.py();
    let mut annotations = Vec::new();
    for item in plain_sequence(&image.getattr(intern!(py, "annotations")).ok()?)? {
        let item = item.ok()?;
        annotations.push(Annotation {
            class_name: exact_str(&item.getattr(intern!(py, "class_name")).ok()?)?,
            rect: extract_rect(&item.getattr(intern!(py, "box")).ok()?)?,
        });
    }
    Some(Image {
        file_name: exact_str(&image.getattr(intern!(py, "file_name")).ok()?)?,
        width: exact_int(&image.getattr(intern!(py, "width")).ok()?)?,
        height: exact_int(&image.getattr(intern!(py, "height")).ok()?)?,
        annotations,
    })
}
