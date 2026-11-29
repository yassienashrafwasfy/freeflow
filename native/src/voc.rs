#![forbid(unsafe_code)]
//! Pascal VOC: read one annotation file and write one.
//!
//! Reading mirrors `importers._voc_boxes`, `_voc_size` and `_voc_image`'s filename
//! lookup; writing mirrors `export.to_voc_xml`. Both only answer for input the Python
//! code would accept without a problem; everything else is declined (`None`).

use crate::model::Image;
use crate::pycompat::{self, IntText};
use crate::xml::{self, Element};

/// Longest class name accepted (`importers.MAX_CLASS_NAME`), in characters.
pub const MAX_CLASS_NAME: usize = 100;

/// One validated `<object>`: class name and top-left corner plus size.
pub type VocBox = (String, f64, f64, f64, f64);

#[derive(Debug, PartialEq)]
pub struct VocDocument {
    /// `false`: well-formed XML whose root is not `<annotation>` ("some other file").
    pub is_annotation: bool,
    /// `<filename>` text, stripped ("" when absent).
    pub filename: String,
    /// `<size>` width and height when both are integers (`importers._voc_size` before
    /// the positivity check, which stays in Python).
    pub size: Option<(i64, i64)>,
    pub boxes: Vec<VocBox>,
}

/// UTF-8 decode like `bytes.decode("utf-8-sig")`: drop one leading BOM, reject
/// invalid sequences.
pub fn decode(data: &[u8]) -> Option<&str> {
    let data = data.strip_prefix(b"\xEF\xBB\xBF").unwrap_or(data);
    std::str::from_utf8(data).ok()
}

pub fn read(data: &[u8]) -> Option<VocDocument> {
    let src = decode(data)?;
    let document = xml::parse(src)?;
    let root = document.root();
    if root.name() != "annotation" {
        return Some(VocDocument {
            is_annotation: false,
            filename: String::new(),
            size: None,
            boxes: Vec::new(),
        });
    }
    let filename = pycompat::py_strip(root.child_text("filename").unwrap_or("")).to_string();
    let size = size_of(root)?;
    let mut boxes = Vec::new();
    for object in root.children_named("object") {
        boxes.push(read_object(object)?);
    }
    Some(VocDocument {
        is_annotation: true,
        filename,
        size,
        boxes,
    })
}

/// `findtext("size/width")`: the first `width` under *any* `size` child, in order.
fn nested_text<'d>(root: Element<'d, '_>, outer: &str, inner: &str) -> &'d str {
    root.children_named(outer)
        .find_map(|o| o.child(inner))
        .map_or("", |e| e.text_or_empty())
}

/// Outer `None`: unsure, decline. Inner `None`: Python's `_voc_size` gives `None`.
#[allow(clippy::option_option)]
fn size_of(root: Element<'_, '_>) -> Option<Option<(i64, i64)>> {
    let width = match pycompat::parse_int(nested_text(root, "size", "width")) {
        IntText::Value(w) => w,
        IntText::Invalid => return Some(None),
        IntText::Unsure => return None,
    };
    match pycompat::parse_int(nested_text(root, "size", "height")) {
        IntText::Value(h) => Some(Some((width, h))),
        IntText::Invalid => Some(None),
        IntText::Unsure => None,
    }
}

/// A class name that `importers._clean_class_name` accepts, stripped.
fn clean_name(raw: &str) -> Option<&str> {
    let name = pycompat::py_strip(raw);
    let count = name.chars().take(MAX_CLASS_NAME + 1).count();
    (count > 0 && count <= MAX_CLASS_NAME && !name.contains('\0')).then_some(name)
}

fn read_object(object: Element<'_, '_>) -> Option<VocBox> {
    let name = clean_name(object.child_text("name").unwrap_or(""))?;
    let bnd = object.child("bndbox")?;
    let mut corner = [0.0_f64; 4];
    for (slot, tag) in corner.iter_mut().zip(["xmin", "ymin", "xmax", "ymax"]) {
        let value = pycompat::parse_float(bnd.child_text(tag).unwrap_or(""))?;
        if !value.is_finite() {
            return None;
        }
        *slot = value;
    }
    let [x1, y1, x2, y2] = corner;
    if x2 <= x1 || y2 <= y1 {
        return None;
    }
    Some((name.to_string(), x1, y1, x2 - x1, y2 - y1))
}

fn escape_into(out: &mut String, text: &str) {
    for c in text.chars() {
        match c {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            _ => out.push(c),
        }
    }
}

fn text_element(out: &mut String, tag: &str, text: &str) {
    out.push('<');
    out.push_str(tag);
    if text.is_empty() {
        out.push_str(" />"); // what `ElementTree` writes for empty elements
        return;
    }
    out.push('>');
    escape_into(out, text);
    out.push_str("</");
    out.push_str(tag);
    out.push('>');
}

/// `export.to_voc_xml`. `None` when a coordinate is not finite or too large for the
/// fast path (Python then raises or prints the exact big integer).
pub fn write(image: &Image) -> Option<String> {
    let mut out = String::with_capacity(160 + image.annotations.len() * 150);
    out.push_str("<annotation>");
    text_element(&mut out, "filename", &image.file_name);
    out.push_str("<size>");
    text_element(&mut out, "width", &image.width.to_string());
    text_element(&mut out, "height", &image.height.to_string());
    out.push_str("<depth>3</depth></size>");
    for a in &image.annotations {
        out.push_str("<object>");
        text_element(&mut out, "name", &a.class_name);
        out.push_str("<bndbox>");
        let r = &a.rect;
        let corners = [
            ("xmin", r.x),
            ("ymin", r.y),
            ("xmax", r.x2()),
            ("ymax", r.y2()),
        ];
        for (tag, v) in corners {
            text_element(&mut out, tag, &pycompat::round_to_string(v)?);
        }
        out.push_str("</bndbox></object>");
    }
    out.push_str("</annotation>");
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::{Annotation, Rect};

    fn image(name: &str, width: i64, height: i64, boxes: &[(&str, f64, f64, f64, f64)]) -> Image {
        Image {
            file_name: name.into(),
            width,
            height,
            annotations: boxes
                .iter()
                .map(|&(c, x, y, w, h)| Annotation {
                    class_name: c.into(),
                    rect: Rect { x, y, w, h },
                })
                .collect(),
        }
    }

    const SAMPLE: &str = "<annotation><filename> a.jpg </filename><size><width>64</width>\
        <height>48</height></size><object><name> cat </name><bndbox><xmin>1</xmin><ymin>2.5</ymin>\
        <xmax>11</xmax><ymax>12.5</ymax></bndbox></object></annotation>";

    #[test]
    fn reads_a_plain_annotation() {
        let doc = read(SAMPLE.as_bytes()).unwrap();
        assert!(doc.is_annotation);
        assert_eq!(doc.filename, "a.jpg");
        assert_eq!(doc.size, Some((64, 48)));
        assert_eq!(doc.boxes, vec![("cat".to_string(), 1.0, 2.5, 10.0, 10.0)]);
    }

    #[test]
    fn other_roots_are_reported_not_parsed() {
        let doc = read(b"<other><object/></other>").unwrap();
        assert!(!doc.is_annotation);
        assert!(doc.boxes.is_empty());
    }

    #[test]
    fn declines_anything_that_would_be_a_problem() {
        let bad = [
            "<annotation><object><bndbox/></object></annotation>",
            "<annotation><object><name>a</name></object></annotation>",
            "<annotation><object><name>a</name><bndbox><xmin>x</xmin></bndbox></object></annotation>",
            "<annotation><object><name>a</name><bndbox><xmin>2</xmin><ymin>0</ymin><xmax>1</xmax><ymax>1</ymax></bndbox></object></annotation>",
            "<annotation><object><name>a</name><bndbox><xmin>nan</xmin><ymin>0</ymin><xmax>1</xmax><ymax>1</ymax></bndbox></object></annotation>",
            "<annotation><object><name>a</name><bndbox><xmin>0</xmin><ymin>0</ymin><xmax>1e999</xmax><ymax>1</ymax></bndbox></object></annotation>",
            "<annotation><size><width>1_0</width></size></annotation>",
            "<!DOCTYPE annotation><annotation/>",
        ];
        for xml in bad {
            assert!(read(xml.as_bytes()).is_none(), "{xml}");
        }
        assert!(read(b"\xff<annotation/>").is_none());
    }

    #[test]
    fn handles_byte_order_mark_and_unreadable_sizes() {
        let mut data = b"\xEF\xBB\xBF".to_vec();
        data.extend_from_slice(b"<annotation><size><width></width></size></annotation>");
        let doc = read(&data).unwrap();
        assert_eq!(doc.size, None);
        let mut twice = b"\xEF\xBB\xBF\xEF\xBB\xBF".to_vec();
        twice.extend_from_slice(b"<annotation/>");
        assert!(read(&twice).is_none());
    }

    #[test]
    fn size_comes_from_the_first_size_element_that_has_the_field() {
        let doc = read(
            b"<annotation><size><depth>3</depth></size><size><width>5</width><height>6</height></size></annotation>",
        )
        .unwrap();
        assert_eq!(doc.size, Some((5, 6)));
    }

    #[test]
    fn writes_what_elementtree_writes() {
        let text = write(&image(
            "x&y.png",
            640,
            480,
            &[("a<&>b", 0.5, 1.5, 2.0, 3.0)],
        ))
        .unwrap();
        assert_eq!(
            text,
            "<annotation><filename>x&amp;y.png</filename><size><width>640</width><height>480</height>\
             <depth>3</depth></size><object><name>a&lt;&amp;&gt;b</name><bndbox><xmin>0</xmin>\
             <ymin>2</ymin><xmax>2</xmax><ymax>4</ymax></bndbox></object></annotation>"
        );
        assert!(
            write(&image("", 1, 1, &[]))
                .unwrap()
                .contains("<filename />")
        );
        assert!(write(&image("a", 1, 1, &[("a", f64::NAN, 0.0, 1.0, 1.0)])).is_none());
    }
}
