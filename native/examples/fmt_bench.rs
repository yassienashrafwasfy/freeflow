use freeflow_native::pycompat::{float_repr, format_fixed6};
use std::time::Instant;

fn main() {
    let mut s: u64 = 88172645463325252;
    let mut vals = Vec::new();
    for _ in 0..1_000_000 {
        s ^= s << 13;
        s ^= s >> 7;
        s ^= s << 17;
        vals.push((s % 6_400_000) as f64 / 100_000.0 + 0.0123);
    }
    let t = Instant::now();
    let mut n = 0;
    for v in &vals {
        n += format_fixed6(*v).unwrap().len();
    }
    println!("fixed6 {:?}/call {}", t.elapsed() / 1_000_000, n);
    let t = Instant::now();
    for v in &vals {
        n += float_repr(*v).unwrap().len();
    }
    println!("repr {:?}/call {}", t.elapsed() / 1_000_000, n);
}
