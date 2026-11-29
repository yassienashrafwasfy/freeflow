#![forbid(unsafe_code)]
//! COCO detection JSON (`export.to_coco`), byte-identical to `json.dumps` of the
//! Python structure: `", "` and `": "` separators, `ensure_ascii` escapes, floats as
//! `repr`, whole-number floats as integers.

use std::collections::HashMap;
use std::fmt::Write;

use crate::model::Image;
use crate::pycompat::push_float_repr;

/// Largest magnitude printed as an integer on the fast path (`int(float)` is exact
/// there, and well inside `i64`).
const MAX_INTEGRAL: f64 = 9.0e15;

/// `export._num`: a whole-number float prints as an integer, anything else as `repr`.
fn push_num(out: &mut String, v: f64) -> Option<()> {
    if !v.is_finite() {
        return None;
    }
    if v.fract() == 0.0 {
        if v.abs() >= MAX_INTEGRAL {
            return None;
        }
        write!(out, "{}", v as i64).ok()
    } else {
        push_float_repr(out, v)
    }
}

/// `json.dumps` string: quotes, `ensure_ascii`, lowercase `\uXXXX`, surrogate pairs.
pub fn push_json_string(out: &mut String, s: &str) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            ' '..='~' => out.push(c),
            _ => {
                let mut units = [0u16; 2];
                for unit in c.encode_utf16(&mut units) {
                    let _ = write!(out, "\\u{unit:04x}");
                }
            }
        }
    }
    out.push('"');
}

/// `None` when Python must decide: class not in `classes` (KeyError), duplicate class
/// names, non-finite or huge numbers.
pub fn json(images: &[Image], classes: &[String]) -> Option<String> {
    let mut category_id: HashMap<&str, usize> = HashMap::with_capacity(classes.len());
    for (i, name) in classes.iter().enumerate() {
        if category_id.insert(name, i + 1).is_some() {
            return None; // Python keeps the last id at the first position: not worth mirroring
        }
    }
    let count: usize = images.iter().map(|i| i.annotations.len()).sum();
    let mut out = String::with_capacity(64 + images.len() * 80 + count * 130);
    out.push_str("{\"images\": [");
    for (n, image) in images.iter().enumerate() {
        if n > 0 {
            out.push_str(", ");
        }
        write!(out, "{{\"id\": {}, \"file_name\": ", n + 1).ok()?;
        push_json_string(&mut out, &image.file_name);
        write!(
            out,
            ", \"width\": {}, \"height\": {}}}",
            image.width, image.height
        )
        .ok()?;
    }
    out.push_str("], \"annotations\": [");
    let mut next_id = 1;
    for (n, image) in images.iter().enumerate() {
        for a in &image.annotations {
            if next_id > 1 {
                out.push_str(", ");
            }
            let category = *category_id.get(a.class_name.as_str())?;
            write!(
                out,
                "{{\"id\": {next_id}, \"image_id\": {}, \"category_id\": {category}, \"bbox\": [",
                n + 1
            )
            .ok()?;
            let r = &a.rect;
            for (k, v) in [r.x, r.y, r.w, r.h].into_iter().enumerate() {
                if k > 0 {
                    out.push_str(", ");
                }
                push_num(&mut out, v)?;
            }
            out.push_str("], \"area\": ");
            push_num(&mut out, r.w * r.h)?;
            out.push_str(", \"iscrowd\": 0}");
            next_id += 1;
        }
    }
    out.push_str("], \"categories\": [");
    for (i, name) in classes.iter().enumerate() {
        if i > 0 {
            out.push_str(", ");
        }
        write!(out, "{{\"id\": {}, \"name\": ", i + 1).ok()?;
        push_json_string(&mut out, name);
        out.push('}');
    }
    out.push_str("]}");
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::{Annotation, Rect};

    fn image(name: &str, boxes: &[(&str, f64, f64, f64, f64)]) -> Image {
        Image {
            file_name: name.into(),
            width: 64,
            height: 48,
            annotations: boxes
                .iter()
                .map(|&(c, x, y, w, h)| Annotation {
                    class_name: c.into(),
                    rect: Rect { x, y, w, h },
                })
                .collect(),
        }
    }

    #[test]
    fn matches_json_dumps_layout() {
        let classes = ["a".to_string(), "b".to_string()];
        let out = json(&[image("x.png", &[("b", 1.0, 2.5, 3.0, 4.0)])], &classes).unwrap();
        assert_eq!(
            out,
            "{\"images\": [{\"id\": 1, \"file_name\": \"x.png\", \"width\": 64, \"height\": 48}], \
             \"annotations\": [{\"id\": 1, \"image_id\": 1, \"category_id\": 2, \"bbox\": [1, 2.5, 3, 4], \
             \"area\": 12, \"iscrowd\": 0}], \"categories\": [{\"id\": 1, \"name\": \"a\"}, \
             {\"id\": 2, \"name\": \"b\"}]}"
        );
    }

    #[test]
    fn empty_dataset() {
        assert_eq!(
            json(&[], &[]).unwrap(),
            "{\"images\": [], \"annotations\": [], \"categories\": []}"
        );
    }

    #[test]
    fn escapes_like_json_dumps() {
        let mut s = String::new();
        push_json_string(&mut s, "a\"b\\c\n\t\u{1}\u{7f}é😀");
        assert_eq!(
            s,
            "\"a\\\"b\\\\c\\n\\t\\u0001\\u007f\\u00e9\\ud83d\\ude00\""
        );
    }

    #[test]
    fn declines_what_python_raises_or_prints_differently() {
        let classes = ["a".to_string()];
        assert!(json(&[image("x", &[("zzz", 0.0, 0.0, 1.0, 1.0)])], &classes).is_none());
        assert!(json(&[image("x", &[("a", f64::NAN, 0.0, 1.0, 1.0)])], &classes).is_none());
        assert!(json(&[image("x", &[("a", 1e300, 0.0, 1.0, 1.0)])], &classes).is_none());
        assert!(json(&[], &["a".to_string(), "a".to_string()]).is_none());
    }
}
