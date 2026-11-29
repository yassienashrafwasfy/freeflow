//! Exact re-implementations of the few CPython behaviours the ported code relies on.
//!
//! Each helper either reproduces the Python result bit for bit or declines (`None`),
//! in which case the caller falls back to the Python code. They are verified against
//! CPython by `backend/tests/unit/test_native_differential.py`.

/// `str.isspace()` for one character (Unicode `White_Space` plus the ASCII separators
/// U+001C..U+001F that Python also treats as whitespace).
pub fn is_py_space(c: char) -> bool {
    matches!(
        c,
        '\u{9}'..='\u{D}'
            | '\u{1C}'..='\u{20}'
            | '\u{85}'
            | '\u{A0}'
            | '\u{1680}'
            | '\u{2000}'..='\u{200A}'
            | '\u{2028}'
            | '\u{2029}'
            | '\u{202F}'
            | '\u{205F}'
            | '\u{3000}'
    )
}

/// `str.strip()`.
pub fn py_strip(s: &str) -> &str {
    s.trim_matches(is_py_space)
}

/// `float(s)` for plain decimal input (`[+-]digits[.digits][e[+-]digits]`, ASCII only,
/// surrounding whitespace allowed). Declines `nan`, `inf`, underscores, hex and
/// anything non-ASCII, so that the Python code decides those.
pub fn parse_float(s: &str) -> Option<f64> {
    let s = py_strip(s);
    let b = s.as_bytes();
    let mut i = 0;
    if matches!(b.first(), Some(b'+' | b'-')) {
        i += 1;
    }
    let int_digits = b[i..].iter().take_while(|c| c.is_ascii_digit()).count();
    i += int_digits;
    let mut frac_digits = 0;
    if b.get(i) == Some(&b'.') {
        i += 1;
        frac_digits = b[i..].iter().take_while(|c| c.is_ascii_digit()).count();
        i += frac_digits;
    }
    if int_digits + frac_digits == 0 {
        return None;
    }
    if matches!(b.get(i), Some(b'e' | b'E')) {
        i += 1;
        if matches!(b.get(i), Some(b'+' | b'-')) {
            i += 1;
        }
        let exp_digits = b[i..].iter().take_while(|c| c.is_ascii_digit()).count();
        if exp_digits == 0 {
            return None;
        }
        i += exp_digits;
    }
    if i != b.len() {
        return None;
    }
    s.parse::<f64>().ok()
}

/// What `int(s)` does with a string, as far as the importers care.
#[derive(Debug, PartialEq, Eq)]
pub enum IntText {
    Value(i64),
    /// Python raises `ValueError` for certain.
    Invalid,
    /// Python might accept it (underscores, other scripts, huge values): decline.
    Unsure,
}

pub fn parse_int(s: &str) -> IntText {
    let s = py_strip(s);
    if s.is_empty() {
        return IntText::Invalid;
    }
    let digits = s.strip_prefix(['+', '-']).unwrap_or(s);
    if digits.is_empty() {
        return IntText::Invalid;
    }
    if !digits.bytes().all(|b| b.is_ascii_digit()) {
        // `abc`, `1.5`, `0x10`, `1e3` and `` are certain ValueErrors; underscores and
        // non-ASCII digits may be accepted by Python, so those are left to it.
        let plain = digits
            .chars()
            .all(|c| c.is_ascii() && c != '_');
        return if plain { IntText::Invalid } else { IntText::Unsure };
    }
    if digits.len() > 18 {
        return IntText::Unsure;
    }
    s.parse::<i64>().map_or(IntText::Unsure, IntText::Value)
}

/// `f"{v:.6f}"` for a finite float; `None` for NaN and infinities.
pub fn format_fixed6(v: f64) -> Option<String> {
    let mut out = String::with_capacity(16);
    push_fixed6(&mut out, v)?;
    Some(out)
}

/// Appends `f"{v:.6f}"`. The value is `m * 2^e` exactly, so `m * 10^6 * 2^e` rounded
/// half to even with integer arithmetic is the correctly rounded decimal CPython
/// prints, with no floating-point error in between. Very large values (where the
/// shift would overflow 128 bits) use Rust's exact formatter, which agrees.
pub fn push_fixed6(out: &mut String, v: f64) -> Option<()> {
    use std::fmt::Write;
    if !v.is_finite() {
        return None;
    }
    let bits = v.to_bits();
    let negative = bits >> 63 == 1;
    let exponent = ((bits >> 52) & 0x7ff) as i32;
    let fraction = bits & ((1 << 52) - 1);
    let (mantissa, shift) = if exponent == 0 {
        (fraction, -1074)
    } else {
        (fraction | 1 << 52, exponent - 1075)
    };
    let scaled = u128::from(mantissa) * 1_000_000;
    let rounded: u128 = if shift >= 0 {
        if shift > 50 {
            return write!(out, "{v:.6}").ok();
        }
        scaled << shift
    } else if shift <= -128 {
        0
    } else {
        let s = -shift as u32;
        let quotient = scaled >> s;
        let remainder = scaled & ((1u128 << s) - 1);
        let half = 1u128 << (s - 1);
        if remainder > half || (remainder == half && quotient & 1 == 1) {
            quotient + 1
        } else {
            quotient
        }
    };
    let whole = rounded / 1_000_000;
    let part = (rounded % 1_000_000) as u32;
    if negative {
        out.push('-');
    }
    match u64::try_from(whole) {
        Ok(w) => write!(out, "{w}.{part:06}").ok(),
        Err(_) => write!(out, "{whole}.{part:06}").ok(),
    }
}

/// Appends `repr(v)` for a non-integral finite float (the common case: fixed notation
/// between 1e-4 and 1e16, which Rust's shortest round-trip `Display` matches digit for
/// digit); anything else goes through [`float_repr`].
pub fn push_float_repr(out: &mut String, v: f64) -> Option<()> {
    use std::fmt::Write;
    let magnitude = v.abs();
    if (1e-4..1e16).contains(&magnitude) && v.fract() != 0.0 {
        write!(out, "{v}").ok()
    } else {
        out.push_str(&float_repr(v)?);
        Some(())
    }
}

/// `str(round(v))` for a finite float of moderate size (the exact integer digits
/// Python prints), `None` otherwise.
pub fn round_to_string(v: f64) -> Option<String> {
    if !v.is_finite() || v.abs() >= 9.0e15 {
        return None;
    }
    let r = v.round_ties_even();
    // `-0.0` and `-0.4` both print "0" in Python (an int has no negative zero)
    Some(format!("{}", r as i64))
}

/// `repr(v)` for a finite float, formatted the way CPython does.
pub fn float_repr(v: f64) -> Option<String> {
    if !v.is_finite() {
        return None;
    }
    if v == 0.0 {
        return Some(if v.is_sign_negative() { "-0.0" } else { "0.0" }.to_string());
    }
    // shortest round-trip digits and exponent from Rust's `{:e}`: d.ddddde[-]x
    let sci = format!("{v:e}");
    let (mantissa, exp) = sci.split_once('e')?;
    let exp: i32 = exp.parse().ok()?;
    let (sign, mantissa) = match mantissa.strip_prefix('-') {
        Some(m) => ("-", m),
        None => ("", mantissa),
    };
    let digits: String = mantissa.chars().filter(|c| *c != '.').collect();
    let n = digits.len() as i32;
    let body = if (-4..16).contains(&exp) {
        // fixed notation
        if exp >= 0 {
            if n <= exp + 1 {
                format!("{digits}{}.0", "0".repeat((exp + 1 - n) as usize))
            } else {
                let (a, b) = digits.split_at((exp + 1) as usize);
                format!("{a}.{b}")
            }
        } else {
            format!("0.{}{digits}", "0".repeat((-exp - 1) as usize))
        }
    } else {
        let (first, rest) = digits.split_at(1);
        let sign_exp = if exp < 0 { '-' } else { '+' };
        let mant = if rest.is_empty() {
            first.to_string()
        } else {
            format!("{first}.{rest}")
        };
        format!("{mant}e{sign_exp}{:02}", exp.abs())
    };
    Some(format!("{sign}{body}"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn strips_like_python() {
        assert_eq!(py_strip(" \t\u{A0}\u{3000}x y\u{85}\n"), "x y");
        assert!(!is_py_space('\u{200B}'));
        assert!(is_py_space('\u{1F}'));
    }

    #[test]
    fn parses_plain_decimals_only() {
        assert_eq!(parse_float(" 1.5 "), Some(1.5));
        assert_eq!(parse_float("-.5e1"), Some(-5.0));
        assert_eq!(parse_float("5."), Some(5.0));
        assert_eq!(parse_float("+3"), Some(3.0));
        for bad in ["", ".", "e5", "1e", "nan", "inf", "-Infinity", "1_0", "0x10", "1,5", "٣", "1 2"] {
            assert_eq!(parse_float(bad), None, "{bad:?}");
        }
        assert_eq!(parse_float("1e999"), Some(f64::INFINITY));
    }

    #[test]
    fn classifies_ints() {
        assert_eq!(parse_int(" 640 "), IntText::Value(640));
        assert_eq!(parse_int("-3"), IntText::Value(-3));
        assert_eq!(parse_int("007"), IntText::Value(7));
        assert_eq!(parse_int(""), IntText::Invalid);
        assert_eq!(parse_int("-"), IntText::Invalid);
        assert_eq!(parse_int("1.5"), IntText::Invalid);
        assert_eq!(parse_int("abc"), IntText::Invalid);
        assert_eq!(parse_int("1_0"), IntText::Unsure);
        assert_eq!(parse_int("٣"), IntText::Unsure);
        assert_eq!(parse_int("99999999999999999999"), IntText::Unsure);
    }

    #[test]
    fn prints_floats_like_python() {
        let cases = [
            (1.0, "1.0"),
            (0.5, "0.5"),
            (100.0, "100.0"),
            (1e15, "1000000000000000.0"),
            (1e16, "1e+16"),
            (1.5e16, "1.5e+16"),
            (0.0001, "0.0001"),
            (0.00001, "1e-05"),
            (1.2345e-7, "1.2345e-07"),
            (123456.789, "123456.789"),
            (-2.5, "-2.5"),
            (1e100, "1e+100"),
            (0.1 + 0.2, "0.30000000000000004"),
            (-0.0, "-0.0"),
        ];
        for (v, want) in cases {
            assert_eq!(float_repr(v).as_deref(), Some(want), "{v}");
        }
        assert_eq!(float_repr(f64::NAN), None);
    }

    #[test]
    fn rounds_half_even() {
        assert_eq!(round_to_string(0.5).as_deref(), Some("0"));
        assert_eq!(round_to_string(1.5).as_deref(), Some("2"));
        assert_eq!(round_to_string(2.5).as_deref(), Some("2"));
        assert_eq!(round_to_string(-0.4).as_deref(), Some("0"));
        assert_eq!(round_to_string(-1.5).as_deref(), Some("-2"));
        assert_eq!(round_to_string(f64::NAN), None);
        assert_eq!(round_to_string(1e300), None);
    }

    #[test]
    fn fixed_six_decimals() {
        assert_eq!(format_fixed6(0.0078125).as_deref(), Some("0.007812"));
        assert_eq!(format_fixed6(-0.0).as_deref(), Some("-0.000000"));
        assert_eq!(format_fixed6(f64::INFINITY), None);
    }
}
