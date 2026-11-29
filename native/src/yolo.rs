//! YOLO label text for one image (`export.to_yolo_txt`).

use std::fmt::Write;

use crate::model::{Image, exact_f64};
use crate::pycompat::{IntText, parse_float, parse_int, push_fixed6};

/// One valid label line: `(line number, class index, x, y, w, h)` with the box already
/// converted from centre to top-left, still normalised to `[0, 1]` units.
pub type YoloBox = (usize, usize, f64, f64, f64, f64);

/// Parse a label file (`importers._yolo_boxes`). Only plain ASCII text without any
/// problem is handled; wrong token counts, unreadable or non-finite numbers, unknown
/// classes, non-positive sizes, odd characters or invalid UTF-8 return `None`, and the
/// Python parser then reports them with their exact text.
pub fn read(data: &[u8], class_count: usize) -> Option<Vec<YoloBox>> {
    let data = data.strip_prefix(b"\xEF\xBB\xBF").unwrap_or(data);
    if !data
        .iter()
        .all(|&b| matches!(b, b'\t' | b'\n' | b'\r' | b' '..=b'~'))
    {
        return None;
    }
    let text = std::str::from_utf8(data).ok()?;
    let mut boxes = Vec::new();
    let mut line_no = 0;
    let mut rest = text;
    while !rest.is_empty() {
        line_no += 1;
        let end = rest.find(['\n', '\r']).unwrap_or(rest.len());
        let (line, tail) = rest.split_at(end);
        rest = match tail.as_bytes() {
            [b'\r', b'\n', ..] => &tail[2..],
            [_, ..] => &tail[1..],
            [] => tail,
        };
        let mut tokens = line.split([' ', '\t']).filter(|t| !t.is_empty());
        let Some(first) = tokens.next() else {
            continue; // blank line
        };
        let mut numbers = [0.0_f64; 4];
        for slot in &mut numbers {
            *slot = parse_float(tokens.next()?)?;
        }
        if tokens.next().is_some() {
            return None;
        }
        let [cx, cy, w, h] = numbers;
        let index = match parse_int(first) {
            IntText::Value(i) => usize::try_from(i).ok().filter(|&i| i < class_count)?,
            _ => return None,
        };
        if !(cx.is_finite() && cy.is_finite() && w.is_finite() && h.is_finite()) || w <= 0.0 || h <= 0.0 {
            return None;
        }
        boxes.push((line_no, index, cx - w / 2.0, cy - h / 2.0, w, h));
    }
    Some(boxes)
}

/// `"<class index> cx cy w h"` per annotation, normalised and with six decimals,
/// joined by `\n`. `None` when Python must decide: unknown class (ValueError), zero
/// or huge image size, non-finite values.
pub fn text(image: &Image, classes: &[String]) -> Option<String> {
    let width = exact_f64(image.width).filter(|w| *w != 0.0)?;
    let height = exact_f64(image.height).filter(|h| *h != 0.0)?;
    let mut out = String::with_capacity(image.annotations.len() * 42);
    for (n, a) in image.annotations.iter().enumerate() {
        let index = classes.iter().position(|c| *c == a.class_name)?;
        if n > 0 {
            out.push('\n');
        }
        let r = &a.rect;
        write!(out, "{index}").ok()?;
        for v in [r.cx() / width, r.cy() / height, r.w / width, r.h / height] {
            out.push(' ');
            push_fixed6(&mut out, v)?;
        }
    }
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::{Annotation, Rect};

    fn image(width: i64, height: i64, boxes: &[(&str, f64, f64, f64, f64)]) -> Image {
        Image {
            file_name: "a.png".into(),
            width,
            height,
            annotations: boxes
                .iter()
                .map(|&(c, x, y, w, h)| Annotation { class_name: c.into(), rect: Rect { x, y, w, h } })
                .collect(),
        }
    }

    #[test]
    fn writes_normalised_lines() {
        let classes = ["a".to_string(), "b".to_string()];
        let img = image(100, 50, &[("b", 10.0, 5.0, 20.0, 10.0), ("a", 0.0, 0.0, 100.0, 50.0)]);
        assert_eq!(
            text(&img, &classes).unwrap(),
            "1 0.200000 0.200000 0.200000 0.200000\n0 0.500000 0.500000 1.000000 1.000000"
        );
    }

    #[test]
    fn no_annotations_no_text() {
        assert_eq!(text(&image(1, 1, &[]), &[]).unwrap(), "");
    }

    #[test]
    fn declines_what_python_raises_or_prints_differently() {
        let classes = ["a".to_string()];
        assert!(text(&image(1, 1, &[("x", 0.0, 0.0, 1.0, 1.0)]), &classes).is_none());
        assert!(text(&image(0, 1, &[("a", 0.0, 0.0, 1.0, 1.0)]), &classes).is_none());
        assert!(text(&image(1, 1, &[("a", f64::NAN, 0.0, 1.0, 1.0)]), &classes).is_none());
        assert!(text(&image(1, 1, &[("a", 0.0, 0.0, f64::INFINITY, 1.0)]), &classes).is_none());
    }
}
