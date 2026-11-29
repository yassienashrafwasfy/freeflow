use freeflow_native::{voc, xml};
use std::time::Instant;

fn sample(n: usize) -> String {
    let mut s = String::from(
        "<annotation><filename>img_00001.png</filename><size><width>64</width><height>48</height><depth>3</depth></size>",
    );
    for i in 0..n {
        s.push_str(&format!(
            "<object><name>class{i}</name><bndbox><xmin>{}</xmin><ymin>{}</ymin><xmax>{}</xmax><ymax>{}</ymax></bndbox></object>",
            i + 1,
            i + 2,
            i + 20,
            i + 30
        ));
    }
    s.push_str("</annotation>");
    s
}

fn main() {
    let doc = sample(9);
    let bytes = doc.as_bytes();
    let runs = 100_000;
    println!("{} bytes", bytes.len());
    let t = Instant::now();
    let mut n = 0;
    for _ in 0..runs {
        n += xml::parse(&doc).map_or(0, |e| e.root().children().count());
    }
    println!("xml::parse {:?}/doc ({n})", t.elapsed() / runs);
    let t = Instant::now();
    for _ in 0..runs {
        n += voc::read(bytes).map_or(0, |d| d.boxes.len());
    }
    println!("voc::read {:?}/doc ({n})", t.elapsed() / runs);
}
