#![forbid(unsafe_code)]
//! A deliberately small, strict XML reader.
//!
//! It accepts only plain documents: an optional XML declaration, comments outside the
//! root element, ASCII element and attribute names without namespaces, the five
//! predefined entities and numeric character references. Anything else (DOCTYPE,
//! custom entities, CDATA, processing instructions, comments inside elements,
//! namespaces, non-ASCII names, malformed markup, excessive depth or size) makes
//! [`parse`] return `None`, and the caller falls back to the Python reference
//! implementation (defusedxml/expat), which then reports the exact same error as
//! before. The reader never expands entities beyond one character, so it is immune
//! to entity-expansion attacks by construction.
//!
//! Contract: if [`parse`] returns `Some`, expat accepts the same document and the
//! element tree (names, direct text, children) is the one `xml.etree` builds. The
//! differential tests in `tests/` and `backend/tests/unit/test_native_differential.py`
//! check this against the real parser.

use std::borrow::Cow;

/// Nesting deeper than this is declined (a valid VOC file is 4 levels deep).
const MAX_DEPTH: usize = 64;
/// More elements than this is declined; bounds memory regardless of input size.
const MAX_ELEMENTS: usize = 500_000;
/// Longest attribute count per element that is checked for duplicates.
const MAX_ATTRIBUTES: usize = 64;

const NONE: u32 = u32::MAX;

#[derive(Debug)]
struct Node<'a> {
    name: &'a str,
    /// Character data before the first child element (`Element.text` in `xml.etree`),
    /// or `None` when there is none.
    text: Option<Cow<'a, str>>,
    first_child: u32,
    last_child: u32,
    next_sibling: u32,
}

/// A parsed document: the elements live in one flat vector (no allocation per element).
#[derive(Debug)]
pub struct Document<'a> {
    nodes: Vec<Node<'a>>,
}

impl<'a> Document<'a> {
    pub fn root(&self) -> Element<'_, 'a> {
        Element {
            doc: self,
            index: 0,
        }
    }
}

/// A read-only view of one element.
#[derive(Debug, Clone, Copy)]
pub struct Element<'d, 'a> {
    doc: &'d Document<'a>,
    index: usize,
}

impl<'d, 'a> Element<'d, 'a> {
    fn node(&self) -> &'d Node<'a> {
        &self.doc.nodes[self.index]
    }

    pub fn name(&self) -> &'a str {
        self.node().name
    }

    pub fn children(&self) -> impl Iterator<Item = Element<'d, 'a>> + use<'d, 'a> {
        let doc = self.doc;
        let mut next = self.node().first_child;
        std::iter::from_fn(move || {
            (next != NONE).then(|| {
                let index = next as usize;
                next = doc.nodes[index].next_sibling;
                Element { doc, index }
            })
        })
    }

    pub fn child(&self, name: &str) -> Option<Element<'d, 'a>> {
        self.children().find(|c| c.name() == name)
    }

    pub fn children_named<'n>(
        &self,
        name: &'n str,
    ) -> impl Iterator<Item = Element<'d, 'a>> + use<'d, 'a, 'n> {
        self.children().filter(move |c| c.name() == name)
    }

    /// `findtext(name)`: text of the first child called `name`, `""` if it has none,
    /// `None` when there is no such child.
    pub fn child_text(&self, name: &str) -> Option<&'d str> {
        self.child(name).map(|c| c.text_or_empty())
    }

    pub fn text(&self) -> Option<&'d str> {
        self.node().text.as_deref()
    }

    pub fn text_or_empty(&self) -> &'d str {
        self.text().unwrap_or("")
    }
}

/// `true` for the characters the XML 1.0 `Char` production allows.
pub fn is_xml_char(c: char) -> bool {
    matches!(c, '\t' | '\n' | '\r' | '\u{20}'..='\u{D7FF}' | '\u{E000}'..='\u{FFFD}' | '\u{10000}'..='\u{10FFFF}')
}

/// Every character is an XML `Char` (a vectorisable byte scan for pure ASCII text).
fn all_xml_chars(s: &str) -> bool {
    if s.is_ascii() {
        s.bytes().fold(true, |ok, b| {
            ok & ((b >= 0x20) | matches!(b, b'\t' | b'\n' | b'\r'))
        })
    } else {
        s.chars().all(is_xml_char)
    }
}

fn is_space(b: u8) -> bool {
    matches!(b, b' ' | b'\t' | b'\n' | b'\r')
}

fn is_name_start(b: u8) -> bool {
    b.is_ascii_alphabetic() || b == b'_'
}

fn is_name_byte(b: u8) -> bool {
    b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-' | b'.')
}

struct Parser<'a> {
    src: &'a str,
    bytes: &'a [u8],
    pos: usize,
}

/// Parse `src` (already decoded, without byte-order mark). `None` means "declined".
pub fn parse(src: &str) -> Option<Document<'_>> {
    if !all_xml_chars(src) || src.starts_with('\u{FEFF}') {
        return None;
    }
    let mut p = Parser {
        src,
        bytes: src.as_bytes(),
        pos: 0,
    };
    p.declaration()?;
    p.misc()?;
    let root = p.element_tree()?;
    p.misc()?;
    (p.pos == p.bytes.len()).then_some(root)
}

impl<'a> Parser<'a> {
    fn peek(&self) -> Option<u8> {
        self.bytes.get(self.pos).copied()
    }

    fn starts_with(&self, s: &str) -> bool {
        self.bytes[self.pos..].starts_with(s.as_bytes())
    }

    fn skip_space(&mut self) -> usize {
        let start = self.pos;
        while self.peek().is_some_and(is_space) {
            self.pos += 1;
        }
        self.pos - start
    }

    fn expect(&mut self, b: u8) -> Option<()> {
        (self.peek() == Some(b)).then(|| self.pos += 1)
    }

    fn keyword(&mut self, s: &str) -> Option<()> {
        self.starts_with(s).then(|| self.pos += s.len())
    }

    fn name(&mut self) -> Option<&'a str> {
        let start = self.pos;
        if !self.peek().is_some_and(is_name_start) {
            return None;
        }
        while self.peek().is_some_and(is_name_byte) {
            self.pos += 1;
        }
        Some(&self.src[start..self.pos])
    }

    /// `= "value"` with either quote; returns the raw value.
    fn quoted_value(&mut self) -> Option<&'a str> {
        self.skip_space();
        self.expect(b'=')?;
        self.skip_space();
        let quote = self.peek().filter(|q| matches!(q, b'"' | b'\''))?;
        self.pos += 1;
        let start = self.pos;
        while self.peek()? != quote {
            self.pos += 1;
        }
        let value = &self.src[start..self.pos];
        self.pos += 1;
        Some(value)
    }

    /// The optional `<?xml version="1.0" encoding=".." standalone=".."?>` at offset 0.
    fn declaration(&mut self) -> Option<()> {
        if !self.starts_with("<?") {
            return Some(());
        }
        self.keyword("<?xml")?;
        if self.skip_space() == 0 {
            return None;
        }
        self.keyword("version")?;
        (self.quoted_value()? == "1.0").then_some(())?;
        let mut gap = self.skip_space();
        if gap > 0 && self.starts_with("encoding") {
            self.keyword("encoding")?;
            let enc = self.quoted_value()?;
            let mut chars = enc.bytes();
            let first_ok = chars.next().is_some_and(|b| b.is_ascii_alphabetic());
            let rest_ok =
                chars.all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'));
            (first_ok && rest_ok).then_some(())?;
            gap = self.skip_space();
        }
        if gap > 0 && self.starts_with("standalone") {
            self.keyword("standalone")?;
            matches!(self.quoted_value()?, "yes" | "no").then_some(())?;
            self.skip_space();
        }
        self.keyword("?>")
    }

    /// Whitespace and comments (before and after the root element).
    fn misc(&mut self) -> Option<()> {
        loop {
            self.skip_space();
            if self.starts_with("<!--") {
                self.pos += 4;
                let end = self.src[self.pos..].find("-->")? + self.pos;
                let body = &self.src[self.pos..end];
                if body.contains("--") || body.ends_with('-') {
                    return None;
                }
                self.pos = end + 3;
            } else {
                return Some(());
            }
        }
    }

    /// Reads the tag after `<`; returns whether the element is empty (`/>`).
    fn start_tag(&mut self) -> Option<(&'a str, bool)> {
        let name = self.name()?;
        let mut seen: [&str; MAX_ATTRIBUTES] = [""; MAX_ATTRIBUTES];
        let mut count = 0;
        loop {
            let gap = self.skip_space();
            match self.peek()? {
                b'>' => {
                    self.pos += 1;
                    return Some((name, false));
                }
                b'/' => {
                    self.pos += 1;
                    self.expect(b'>')?;
                    return Some((name, true));
                }
                _ => {}
            }
            if gap == 0 {
                return None;
            }
            let attr = self.name()?;
            if attr.starts_with("xmlns") || count == MAX_ATTRIBUTES || seen[..count].contains(&attr)
            {
                return None;
            }
            seen[count] = attr;
            count += 1;
            let value = self.quoted_value()?;
            if value.bytes().any(|b| b == b'<' || b == b'&') {
                return None;
            }
        }
    }

    fn element_tree(&mut self) -> Option<Document<'a>> {
        self.expect(b'<')?;
        let mut nodes: Vec<Node<'a>> = Vec::with_capacity(64);
        let mut stack: Vec<usize> = Vec::with_capacity(8);
        loop {
            // positioned just after '<' of a start tag
            let (name, empty) = self.start_tag()?;
            if nodes.len() >= MAX_ELEMENTS || stack.len() >= MAX_DEPTH {
                return None;
            }
            let index = nodes.len();
            nodes.push(Node {
                name,
                text: None,
                first_child: NONE,
                last_child: NONE,
                next_sibling: NONE,
            });
            if let Some(&parent) = stack.last() {
                let last = nodes[parent].last_child;
                if last == NONE {
                    nodes[parent].first_child = index as u32;
                } else {
                    nodes[last as usize].next_sibling = index as u32;
                }
                nodes[parent].last_child = index as u32;
            }
            if empty {
                if stack.is_empty() {
                    return Some(Document { nodes });
                }
            } else {
                stack.push(index);
            }
            // content until the next start tag (or the end of the root)
            loop {
                let top = *stack.last()?;
                let text = self.char_data()?;
                if nodes[top].first_child == NONE && !text.is_empty() {
                    nodes[top].text = Some(text);
                }
                self.expect(b'<')?;
                if self.peek()? == b'/' {
                    self.pos += 1;
                    let closing = self.name()?;
                    self.skip_space();
                    self.expect(b'>')?;
                    stack.pop();
                    if nodes[top].name != closing {
                        return None;
                    }
                    if stack.is_empty() {
                        return Some(Document { nodes });
                    }
                } else {
                    break; // a child start tag follows
                }
            }
        }
    }

    /// Character data up to the next `<`, with line ends normalised and references
    /// resolved. `None` when the data is not plain well-formed text.
    fn char_data(&mut self) -> Option<Cow<'a, str>> {
        let start = self.pos;
        let rest = &self.bytes[start..];
        let len = rest.iter().position(|&b| b == b'<')?;
        let raw = &self.src[start..start + len];
        self.pos = start + len;
        if raw.contains("]]>") {
            return None;
        }
        if !raw.bytes().any(|b| b == b'&' || b == b'\r') {
            return Some(Cow::Borrowed(raw));
        }
        let mut out = String::with_capacity(raw.len());
        let mut chars = raw.char_indices().peekable();
        while let Some((i, c)) = chars.next() {
            match c {
                '\r' => {
                    if chars.peek().is_some_and(|&(_, n)| n == '\n') {
                        chars.next();
                    }
                    out.push('\n');
                }
                '&' => {
                    let tail = &raw[i + 1..];
                    let semi = tail.find(';')?;
                    out.push(resolve_reference(&tail[..semi])?);
                    let skip = tail[..=semi].chars().count();
                    for _ in 0..skip {
                        chars.next();
                    }
                }
                _ => out.push(c),
            }
        }
        Some(Cow::Owned(out))
    }
}

/// `lt`, `#65`, `#x41`, ... (without `&` and `;`).
fn resolve_reference(body: &str) -> Option<char> {
    match body {
        "lt" => Some('<'),
        "gt" => Some('>'),
        "amp" => Some('&'),
        "quot" => Some('"'),
        "apos" => Some('\''),
        _ => {
            let digits = body.strip_prefix('#')?;
            let code = match digits.strip_prefix('x') {
                Some(hex) if !hex.is_empty() && hex.bytes().all(|b| b.is_ascii_hexdigit()) => {
                    u32::from_str_radix(hex, 16).ok()?
                }
                None if !digits.is_empty() && digits.bytes().all(|b| b.is_ascii_digit()) => {
                    digits.parse::<u32>().ok()?
                }
                _ => return None,
            };
            char::from_u32(code).filter(|&c| is_xml_char(c))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ok(src: &str) -> Document<'_> {
        parse(src).unwrap_or_else(|| panic!("declined: {src:?}"))
    }

    #[test]
    fn reads_nested_elements_and_text() {
        let doc = ok("<a><b>x</b><c/><b>y</b></a>");
        let root = doc.root();
        assert_eq!(root.name(), "a");
        assert_eq!(root.children().count(), 3);
        assert_eq!(root.child_text("b"), Some("x"));
        assert_eq!(root.child_text("c"), Some(""));
        assert_eq!(root.child_text("d"), None);
        assert_eq!(root.children_named("b").count(), 2);
    }

    #[test]
    fn text_is_only_what_precedes_the_first_child() {
        let root = ok("<a>head<b/>tail</a>");
        assert_eq!(root.root().text(), Some("head"));
    }

    #[test]
    fn resolves_references_and_line_ends() {
        let root = ok("<a>&lt;&amp;&#65;&#x42;&apos;\r\n\r|</a>");
        assert_eq!(root.root().text(), Some("<&AB'\n\n|"));
    }

    #[test]
    fn accepts_declaration_attributes_and_comments_outside_the_root() {
        ok("<?xml version=\"1.0\" encoding=\"utf-8\"?>\n<!-- c --><a x='1' y=\"2\"/>\n<!-- d -->");
        ok("<?xml version='1.0' standalone='yes'?><a/>");
    }

    #[test]
    fn declines_everything_unusual() {
        for src in [
            "",
            "   ",
            "<a>",
            "<a></b>",
            "<a/><b/>",
            "<a/>x",
            "<!DOCTYPE a><a/>",
            "<!DOCTYPE a [<!ENTITY e \"x\">]><a>&e;</a>",
            "<a>&e;</a>",
            "<a>&#0;</a>",
            "<a>&#xD800;</a>",
            "<a>&#;</a>",
            "<a>&amp</a>",
            "<a><![CDATA[x]]></a>",
            "<a><!-- c --></a>",
            "<a><?pi x?></a>",
            "<a>]]></a>",
            "<a b='1' b='2'/>",
            "<a xmlns='u'/>",
            "<a:b/>",
            "<a b=1/>",
            "<a b='<'/>",
            "<a b='&amp;'/>",
            "<a b='1'c='2'/>",
            " <?xml version=\"1.0\"?><a/>",
            "<?xml version=\"1.1\"?><a/>",
            "<?xml?><a/>",
            "<?xml version=\"1.0\" encoding=\"\"?><a/>",
            "<a>\u{1}</a>",
            "<a>\u{FFFE}</a>",
            "\u{FEFF}<a/>",
            "<é/>",
            "<a><!-- -- --></a>",
            "<!-- -- --><a/>",
            "<!-- x ---><a/>",
            "<a></a >x",
            "<1/>",
        ] {
            assert!(parse(src).is_none(), "should decline {src:?}");
        }
    }

    #[test]
    fn declines_depth_and_size_bombs() {
        let deep = format!("{}{}", "<a>".repeat(100), "</a>".repeat(100));
        assert!(parse(&deep).is_none());
        let wide = format!("<a>{}</a>", "<b/>".repeat(MAX_ELEMENTS));
        assert!(parse(&wide).is_none());
        assert!(parse(&format!("<a>{}</a>", "<b/>".repeat(10))).is_some());
    }

    #[test]
    fn closing_tag_may_have_trailing_space() {
        ok("<a></a >");
    }
}
