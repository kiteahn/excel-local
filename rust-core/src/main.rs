// excel-core: Rust processing engine for Excel Local Lazy (sidecar pilot R0).
//
// Scope of R0: reproduce the Python `run_verify` reconciliation for CSV
// inputs byte-for-byte (business summary + report CSV), behind a versioned
// JSON protocol on stdin/stdout. Python remains the application layer and
// the approval authority; this binary never decides approvals and never
// writes anything except the report CSV path it is explicitly given.
//
// Protocol v1:
//   request : {"protocol_version":1, "request_id":"...", "action":"verify_csv",
//              "params": {"source": "...", "reference": "...", "key": "...",
//                         "ref_key": "...", "compare_columns": ["...", ...],
//                         "output_csv": "...", "allow_dates": false,
//                         "vn_dot_thousands": true,
//                         optional "source_sha256"/"reference_sha256": "...",
//                         optional "source_dialect"/"reference_dialect":
//                           {"delimiter": ",", "quotechar": "\"" | null,
//                            "quoting": 0|1|3, "doublequote": bool,
//                            "skipinitialspace": bool,
//                            "escapechar": null}   (F1: the dialect Python
//                           sniffed; when present it replaces guessing)}
//   response: {"protocol_version":1, "request_id":"...", "status":"ok",
//              "result": {"summary": {...}, "issues": [...],
//                         "extra_ref_keys": [...], "output_csv": "..."}}
//   error   : {"protocol_version":1, "request_id":... , "status":"error",
//              "error": {"code": "...", "message": "..."}}
// Exit codes: 0 = ok, 1 = processing error (structured), 2 = malformed
// request (structured). Stdout carries ONLY the JSON response.

mod plan;

use serde::Serialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet};
use std::io::Read;
use unicode_normalization::UnicodeNormalization;

struct AppError {
    code: &'static str,
    message: String,
}

impl AppError {
    fn new(code: &'static str, message: impl Into<String>) -> Self {
        AppError { code, message: message.into() }
    }
}

fn main() {
    let mut input = String::new();
    if std::io::stdin().read_to_string(&mut input).is_err() {
        emit_error(Value::Null, "bad_request", "Cannot read stdin.", 2);
        return;
    }
    let req: Value = match serde_json::from_str(&input) {
        Ok(v) => v,
        Err(_) => {
            emit_error(Value::Null, "bad_request", "Request is not valid JSON.", 2);
            return;
        }
    };
    let request_id = req.get("request_id").cloned().unwrap_or(Value::Null);
    if req.get("protocol_version").and_then(|v| v.as_u64()) != Some(1) {
        emit_error(request_id, "bad_request", "Unsupported or missing protocol_version (expected 1).", 2);
        return;
    }
    let action = req.get("action").and_then(|v| v.as_str()).unwrap_or("");
    if action != "verify_csv" && action != "infer_plan" {
        emit_error(request_id.clone(), "unknown_action", format!("Unsupported action: {action}"), 2);
        return;
    }
    let params = match req.get("params") {
        Some(p) => p.clone(),
        None => {
            emit_error(request_id, "bad_request", "Missing params object.", 2);
            return;
        }
    };
    let dispatched = if action == "infer_plan" {
        plan::infer_plan(&params)
    } else {
        run_verify_csv(&params)
    };
    match dispatched {
        Ok(result) => {
            let resp = json!({
                "protocol_version": 1,
                "request_id": request_id,
                "status": "ok",
                "result": result,
            });
            println!("{}", serde_json::to_string(&resp).unwrap());
        }
        Err(e) => emit_error(request_id, e.code, &e.message, 1),
    }
}

fn emit_error(request_id: Value, code: &str, message: impl AsRef<str>, exit_code: i32) {
    let message = message.as_ref();
    let resp = json!({
        "protocol_version": 1,
        "request_id": request_id,
        "status": "error",
        "error": {"code": code, "message": message},
    });
    println!("{}", serde_json::to_string(&resp).unwrap());
    std::process::exit(exit_code);
}

// ---------------------------------------------------------------------------
// Python-compatible string helpers
// ---------------------------------------------------------------------------

/// Python str.strip() whitespace: Rust is_whitespace (White_Space property)
/// plus the C0 separators U+001C..U+001F that Python also treats as space.
fn is_py_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

fn trim_py(s: &str) -> &str {
    s.trim_matches(|c: char| is_py_space(c))
}

/// Python str.casefold(): full case folding. Rust char::to_lowercase is
/// context-free (so Sigma folds to sigma, matching casefold, unlike
/// str::to_lowercase which produces a final sigma). The remaining gaps are
/// the CaseFolding "F" mappings: sharp-s and the Latin ligatures.
fn casefold_py(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for ch in s.chars() {
        match ch {
            'ß' | 'ẞ' => out.push_str("ss"),
            'ﬀ' => out.push_str("ff"),
            'ﬁ' => out.push_str("fi"),
            'ﬂ' => out.push_str("fl"),
            'ﬃ' => out.push_str("ffi"),
            'ﬄ' => out.push_str("ffl"),
            'ﬅ' | 'ﬆ' => out.push_str("st"),
            _ => out.extend(ch.to_lowercase()),
        }
    }
    out
}

/// Port of app.py key_value() for string cells (the CSV path): optional
/// date recognition, NBSP unification, zero-width removal, NFC, strip,
/// casefold. Never fails for strings, mirroring _verify_norm's use.
fn key_value_str(value: &str, allow_dates: bool) -> String {
    if value.is_empty() {
        return String::new();
    }
    if allow_dates {
        let stripped = trim_py(value);
        if let Some(iso) = try_parse_date(stripped) {
            return iso;
        }
    }
    let replaced = value.replace('\u{a0}', " ");
    let cleaned: String = replaced
        .chars()
        .filter(|c| !matches!(c, '\u{200b}' | '\u{200c}' | '\u{200d}' | '\u{feff}' | '\u{200e}' | '\u{200f}'))
        .collect();
    let nfc: String = cleaned.nfc().collect();
    casefold_py(trim_py(&nfc))
}

fn days_in_month(y: i64, m: i64) -> i64 {
    match m {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 => {
            if (y % 4 == 0 && y % 100 != 0) || y % 400 == 0 {
                29
            } else {
                28
            }
        }
        _ => 0,
    }
}

/// Matches the two fullmatch patterns in key_value(): DMY then YMD, each
/// part separated by one of / . - ; validates like datetime.date does.
fn try_parse_date(s: &str) -> Option<String> {
    fn take_digits(s: &[char], i: &mut usize, min: usize, max: usize) -> Option<i64> {
        let start = *i;
        let mut val: i64 = 0;
        while *i < s.len() && s[*i].is_ascii_digit() && *i - start < max {
            val = val * 10 + (s[*i] as i64 - '0' as i64);
            *i += 1;
        }
        if *i - start < min {
            return None;
        }
        Some(val)
    }
    fn take_sep(s: &[char], i: &mut usize) -> bool {
        if *i < s.len() && matches!(s[*i], '/' | '.' | '-') {
            *i += 1;
            true
        } else {
            false
        }
    }
    fn valid(y: i64, m: i64, d: i64) -> Option<String> {
        if (1..=12).contains(&m) && (1..=31).contains(&d) && d <= days_in_month(y, m) {
            Some(format!("{:04}-{:02}-{:02}", y, m, d))
        } else {
            None
        }
    }
    let chars: Vec<char> = s.chars().collect();
    // DMY: (\d{1,2}) sep (\d{1,2}) sep (\d{4})
    {
        let mut i = 0;
        if let (Some(d), true, Some(m), true, Some(y)) = (
            take_digits(&chars, &mut i, 1, 2),
            take_sep(&chars, &mut i),
            take_digits(&chars, &mut i, 1, 2),
            take_sep(&chars, &mut i),
            take_digits(&chars, &mut i, 4, 4),
        ) {
            if i == chars.len() {
                if let Some(iso) = valid(y, m, d) {
                    return Some(iso);
                }
            }
        }
    }
    // YMD: (\d{4}) sep (\d{1,2}) sep (\d{1,2})
    {
        let mut i = 0;
        if let (Some(y), true, Some(m), true, Some(d)) = (
            take_digits(&chars, &mut i, 4, 4),
            take_sep(&chars, &mut i),
            take_digits(&chars, &mut i, 1, 2),
            take_sep(&chars, &mut i),
            take_digits(&chars, &mut i, 1, 2),
        ) {
            if i == chars.len() {
                if let Some(iso) = valid(y, m, d) {
                    return Some(iso);
                }
            }
        }
    }
    None
}

// ---------------------------------------------------------------------------
// Lenient number parsing (port of parse_lenient_number, Decimal equality)
// ---------------------------------------------------------------------------

/// Canonical decimal: value = sign * digits * 10^exp, digits has no leading
/// or trailing zeros; zero is digits == "" (sign ignored, as in Python).
#[derive(PartialEq, Debug, Clone)]
struct CanonDec {
    neg: bool,
    digits: String,
    exp: i64,
}

fn dec_from_cleaned(s: &str) -> Option<CanonDec> {
    // PEP 515 underscores: only between digits.
    let mut cleaned = String::with_capacity(s.len());
    let raw: Vec<char> = s.chars().collect();
    for (idx, ch) in raw.iter().enumerate() {
        if *ch == '_' {
            let prev_ok = idx > 0 && raw[idx - 1].is_ascii_digit();
            let next_ok = idx + 1 < raw.len() && raw[idx + 1].is_ascii_digit();
            if !(prev_ok && next_ok) {
                return None;
            }
        } else {
            cleaned.push(*ch);
        }
    }
    let (mantissa, exp_part) = match cleaned.find(['e', 'E']) {
        Some(pos) => {
            let exp_str = &cleaned[pos + 1..];
            if exp_str.is_empty() || !exp_str.chars().all(|c| c.is_ascii_digit()) {
                return None;
            }
            let e: i64 = exp_str.parse().ok()?;
            (&cleaned[..pos], e)
        }
        None => (cleaned.as_str(), 0),
    };
    let (int_part, frac_part) = match mantissa.split_once('.') {
        Some((a, b)) => (a, b),
        None => (mantissa, ""),
    };
    if int_part.is_empty() && frac_part.is_empty() {
        return None;
    }
    if !int_part.chars().all(|c| c.is_ascii_digit()) || !frac_part.chars().all(|c| c.is_ascii_digit()) {
        return None;
    }
    let mut digits = String::with_capacity(int_part.len() + frac_part.len());
    digits.push_str(int_part);
    digits.push_str(frac_part);
    let mut exp: i64 = exp_part - frac_part.len() as i64;
    let no_lead = digits.trim_start_matches('0');
    let mut digits = no_lead.to_string();
    if digits.is_empty() {
        return Some(CanonDec { neg: false, digits: String::new(), exp: 0 });
    }
    let trail = digits.len() - digits.trim_end_matches('0').len();
    digits.truncate(digits.len() - trail);
    exp += trail as i64;
    // Limit: |value| > 1e14 is an error, mirroring parse_lenient_number.
    let first_digit_exp = exp + digits.len() as i64 - 1;
    if first_digit_exp > 14 || (first_digit_exp == 14 && digits != "1") {
        return None;
    }
    Some(CanonDec { neg: false, digits, exp })
}

/// Returns Ok((negative, magnitude)) or Err(()) like the ValueError paths
/// of parse_lenient_number with allow_blank_zero=False.
fn parse_lenient_number(s: &str, vn_dot_thousands: bool) -> Result<(bool, CanonDec), ()> {
    let stripped = trim_py(s);
    let mut cleaned: String = stripped
        .chars()
        .filter(|c| !is_py_space(*c) && !matches!(c, 'đ' | 'Đ' | 'V' | 'N' | 'D' | 'v' | 'n' | '$' | '€' | '¥'))
        .collect();
    if cleaned.is_empty() {
        return Err(());
    }
    let mut neg = false;
    if cleaned.starts_with('(') && cleaned.ends_with(')') && cleaned.chars().count() >= 2 {
        neg = true;
        let inner: String = cleaned.chars().skip(1).take(cleaned.chars().count() - 2).collect();
        cleaned = trim_py(&inner).to_string();
    } else if cleaned.ends_with('-') {
        neg = true;
        cleaned = trim_py(&cleaned[..cleaned.len() - 1]).to_string();
    } else if let Some(rest) = cleaned.strip_prefix('-') {
        neg = true;
        cleaned = trim_py(rest).to_string();
    } else if let Some(rest) = cleaned.strip_prefix('+') {
        cleaned = trim_py(rest).to_string();
    }
    if cleaned.chars().any(|c| matches!(c, '-' | '+' | '(' | ')')) {
        return Err(());
    }
    let has_dot = cleaned.contains('.');
    let has_comma = cleaned.contains(',');
    let char_len = |t: &str| t.chars().count();
    if has_dot && has_comma {
        let last_comma = cleaned.rfind(',').unwrap();
        let last_dot = cleaned.rfind('.').unwrap();
        if last_comma > last_dot {
            let (int_part, dec_part) = cleaned.split_at(last_comma);
            let dec_part = &dec_part[1..];
            let groups: Vec<&str> = int_part.split('.').collect();
            if groups.len() > 1 && groups[1..].iter().any(|g| char_len(g) != 3) {
                return Err(());
            }
            cleaned = format!("{}.{}", int_part.replace('.', ""), dec_part);
        } else {
            let (int_part, dec_part) = cleaned.split_at(last_dot);
            let dec_part = &dec_part[1..];
            let groups: Vec<&str> = int_part.split(',').collect();
            if groups.len() > 1 && groups[1..].iter().any(|g| char_len(g) != 3) {
                return Err(());
            }
            cleaned = format!("{}.{}", int_part.replace(',', ""), dec_part);
        }
    } else if has_comma {
        let parts: Vec<&str> = cleaned.split(',').collect();
        if parts.len() == 2 && char_len(parts[1]) <= 2 {
            cleaned = cleaned.replace(',', ".");
        } else {
            if parts[1..].iter().any(|p| char_len(p) != 3) {
                return Err(());
            }
            cleaned = cleaned.replace(',', "");
        }
    } else if has_dot {
        let parts: Vec<&str> = cleaned.split('.').collect();
        if parts.len() > 2 {
            if parts[1..].iter().any(|p| char_len(p) != 3) {
                return Err(());
            }
            cleaned = cleaned.replace('.', "");
        } else if vn_dot_thousands && char_len(parts[1]) == 3 && parts[0] != "" && parts[0] != "0" {
            cleaned = format!("{}{}", parts[0], parts[1]);
        }
    }
    let mut dec = dec_from_cleaned(&cleaned).ok_or(())?;
    let negative = neg && !dec.digits.is_empty();
    dec.neg = negative;
    Ok((negative, dec))
}

fn numbers_equal(a: &str, b: &str, vn_dot_thousands: bool) -> bool {
    match (parse_lenient_number(a, vn_dot_thousands), parse_lenient_number(b, vn_dot_thousands)) {
        (Ok((na, da)), Ok((nb, db))) => na == nb && da == db,
        _ => false,
    }
}

/// Port of _verify_cell_equal for string cells (CSV path).
fn cell_equal(a: &str, b: &str, allow_dates: bool, vn_dot_thousands: bool) -> bool {
    let a_blank = a.is_empty();
    let b_blank = b.is_empty();
    if a_blank || b_blank {
        return a_blank && b_blank;
    }
    if key_value_str(a, allow_dates) == key_value_str(b, allow_dates) {
        return true;
    }
    numbers_equal(a, b, vn_dot_thousands)
}

// ---------------------------------------------------------------------------
// CSV loading (port of load_csv + select_header for header_row = 1)
// ---------------------------------------------------------------------------

fn decode_bytes(raw: &[u8]) -> String {
    // Mirrors the Python chain utf-8-sig -> utf-16 -> utf-8 -> cp1252.
    // (Python also tries cp1258 before cp1252; the two differ in a few
    // code points — documented R0 boundary, app guidance is UTF-8/UTF-16.)
    if let Ok(s) = std::str::from_utf8(raw) {
        return s.strip_prefix('\u{feff}').unwrap_or(s).to_string();
    }
    let utf16: Option<String> = if raw.starts_with(&[0xFF, 0xFE]) {
        decode_utf16(&raw[2..], true)
    } else if raw.starts_with(&[0xFE, 0xFF]) {
        decode_utf16(&raw[2..], false)
    } else {
        decode_utf16(raw, true)
    };
    if let Some(s) = utf16 {
        return s;
    }
    raw.iter().map(|&b| cp1252_char(b)).collect()
}

fn decode_utf16(bytes: &[u8], little_endian: bool) -> Option<String> {
    if bytes.len() % 2 != 0 {
        return None;
    }
    let units: Vec<u16> = bytes
        .chunks_exact(2)
        .map(|p| {
            if little_endian {
                u16::from_le_bytes([p[0], p[1]])
            } else {
                u16::from_be_bytes([p[0], p[1]])
            }
        })
        .collect();
    String::from_utf16(&units).ok()
}

fn cp1252_char(b: u8) -> char {
    match b {
        0x80 => '€',
        0x82 => '‚',
        0x83 => 'ƒ',
        0x84 => '„',
        0x85 => '…',
        0x86 => '†',
        0x87 => '‡',
        0x88 => 'ˆ',
        0x89 => '‰',
        0x8A => 'Š',
        0x8B => '‹',
        0x8C => 'Œ',
        0x8E => 'Ž',
        0x91 => '‘',
        0x92 => '’',
        0x93 => '“',
        0x94 => '”',
        0x95 => '•',
        0x96 => '–',
        0x97 => '—',
        0x98 => '˜',
        0x99 => '™',
        0x9A => 'š',
        0x9B => '›',
        0x9C => 'œ',
        0x9E => 'ž',
        0x9F => 'Ÿ',
        _ => b as char,
    }
}

/// Simplified delimiter sniff over the first 8192 chars, candidates
/// ',' ';' '\t' like csv.Sniffer(delimiters=',;\t'); falls back to ','.
fn sniff_delimiter(text: &str) -> char {
    let sample: String = text.chars().take(8192).collect();
    let mut best_delim = ',';
    let mut best_score: (usize, usize) = (0, 0);
    for cand in [',', ';', '\t'] {
        let mut counts: Vec<usize> = Vec::new();
        for line in sample.lines().take(20) {
            if line.is_empty() {
                continue;
            }
            let mut n = 1usize;
            let mut in_q = false;
            for ch in line.chars() {
                if ch == '"' {
                    in_q = !in_q;
                } else if ch == cand && !in_q {
                    n += 1;
                }
            }
            counts.push(n);
        }
        if counts.is_empty() {
            continue;
        }
        let mut freq: HashMap<usize, usize> = HashMap::new();
        for n in &counts {
            *freq.entry(*n).or_insert(0) += 1;
        }
        let (mode, mode_freq) = freq.iter().max_by_key(|(_, f)| *f).map(|(m, f)| (*m, *f)).unwrap_or((1, 0));
        let score = if mode >= 2 { (mode_freq, mode) } else { (0, 0) };
        if score > best_score {
            best_score = score;
            best_delim = cand;
        }
    }
    best_delim
}

/// CSV dialect as sniffed by Python (F1 dialect propagation). When a
/// request carries source_dialect/reference_dialect, the sidecar parses
/// with exactly those parameters — the same dialect that produced the
/// user's preview — instead of guessing. Without them, load_table falls
/// back to the historical approximation (sniffed delimiter, excel
/// quoting), which keeps pre-F1 requests compatible.
#[derive(Clone, Copy)]
struct Dialect {
    delim: char,
    quotechar: Option<char>,
    quoting: u8, // csv.QUOTE_MINIMAL=0, QUOTE_ALL=1, QUOTE_NONE=3 (2 rejected)
    doublequote: bool,
    skipinitialspace: bool,
}

fn parse_dialect(params: &Value, key: &str) -> Result<Option<Dialect>, AppError> {
    let Some(v) = params.get(key) else { return Ok(None) };
    if v.is_null() {
        return Ok(None);
    }
    let bad = |msg: &str| AppError::new("bad_dialect", msg.to_string());
    let one_char = |v: &Value, what: &str| -> Result<Option<char>, AppError> {
        if v.is_null() {
            return Ok(None);
        }
        let s = v.as_str().ok_or_else(|| bad(&format!("{what} must be a string or null")))?;
        let mut it = s.chars();
        match (it.next(), it.next()) {
            (Some(c), None) => Ok(Some(c)),
            _ => Err(bad(&format!("{what} must be exactly one character"))),
        }
    };
    // escapechar is part of the contract so it is never silently ignored:
    // the Python chain never produces one, and this parser does not
    // implement escape semantics, so refuse safely instead of mis-parsing.
    if let Some(e) = v.get("escapechar") {
        if !e.is_null() && e.as_str().map(|s| !s.is_empty()).unwrap_or(true) {
            return Err(AppError::new("unsupported_dialect", "Dialect có escapechar chưa được engine Rust hỗ trợ; dùng engine Python."));
        }
    }
    let delim = one_char(v.get("delimiter").ok_or_else(|| bad("dialect.delimiter missing"))?, "delimiter")?
        .ok_or_else(|| bad("dialect.delimiter must not be null"))?;
    let quotechar = match v.get("quotechar") {
        Some(q) => one_char(q, "quotechar")?,
        None => Some('"'),
    };
    if quotechar == Some(delim) {
        return Err(bad("dialect.delimiter and quotechar must differ"));
    }
    let quoting = v.get("quoting").and_then(|q| q.as_u64()).unwrap_or(0);
    if quoting == 2 {
        return Err(AppError::new("unsupported_dialect", "QUOTE_NONNUMERIC chưa được engine Rust hỗ trợ; dùng engine Python."));
    }
    if quoting > 3 {
        return Err(bad("dialect.quoting out of range"));
    }
    Ok(Some(Dialect {
        delim,
        quotechar,
        quoting: quoting as u8,
        doublequote: v.get("doublequote").and_then(|d| d.as_bool()).unwrap_or(true),
        skipinitialspace: v.get("skipinitialspace").and_then(|d| d.as_bool()).unwrap_or(false),
    }))
}

#[derive(PartialEq)]
enum CsvState {
    StartField,
    InField,
    InQuoted,
    AfterQuote,
    AfterQuoteLoose,
}

/// Port of csv.reader (strict=True) over the decoded text, parameterised
/// by Dialect. Semantics mirror CPython's reader, verified against a
/// probe table: with doublequote=false a quote closes the quoted section
/// and any following characters (quotes included) become literal field
/// content ('"An"xyz' -> 'Anxyz'); with doublequote=true, '""' is an
/// escaped quote and trailing characters are a strict error.
fn parse_csv(text: &str, dialect: &Dialect) -> Result<Vec<Vec<String>>, AppError> {
    let malformed = || AppError::new("malformed_csv", "CSV có ô quá lớn hoặc dấu nháy/cấu trúc không hợp lệ.");
    let delim = dialect.delim;
    let quotes_active = dialect.quoting != 3 && dialect.quotechar.is_some();
    let quotechar = dialect.quotechar.unwrap_or('"');
    let chars: Vec<char> = text.chars().collect();
    let mut rows: Vec<Vec<String>> = Vec::new();
    let mut row: Vec<String> = Vec::new();
    let mut field = String::new();
    let mut state = CsvState::StartField;
    let mut row_touched = false;
    let mut i = 0usize;
    while i < chars.len() {
        let ch = chars[i];
        match state {
            CsvState::StartField => {
                if dialect.skipinitialspace && ch == ' ' {
                    // Skipped spaces still mark a pending (empty) field.
                    row_touched = true;
                } else if quotes_active && ch == quotechar {
                    state = CsvState::InQuoted;
                    row_touched = true;
                } else if ch == delim {
                    row.push(String::new());
                    row_touched = true;
                } else if ch == '\n' || ch == '\r' {
                    if ch == '\r' && i + 1 < chars.len() && chars[i + 1] == '\n' {
                        i += 1;
                    }
                    if row_touched || !row.is_empty() {
                        row.push(std::mem::take(&mut field));
                        rows.push(std::mem::take(&mut row));
                    } else {
                        rows.push(Vec::new());
                    }
                    row_touched = false;
                } else {
                    field.push(ch);
                    state = CsvState::InField;
                    row_touched = true;
                }
            }
            CsvState::InField => {
                if ch == delim {
                    row.push(std::mem::take(&mut field));
                    state = CsvState::StartField;
                } else if ch == '\n' || ch == '\r' {
                    if ch == '\r' && i + 1 < chars.len() && chars[i + 1] == '\n' {
                        i += 1;
                    }
                    row.push(std::mem::take(&mut field));
                    rows.push(std::mem::take(&mut row));
                    state = CsvState::StartField;
                    row_touched = false;
                } else {
                    field.push(ch);
                }
            }
            CsvState::InQuoted => {
                if ch == quotechar {
                    if dialect.doublequote && i + 1 < chars.len() && chars[i + 1] == quotechar {
                        field.push(quotechar);
                        i += 1;
                    } else if dialect.doublequote {
                        state = CsvState::AfterQuote;
                    } else {
                        state = CsvState::AfterQuoteLoose;
                    }
                } else {
                    field.push(ch);
                }
            }
            CsvState::AfterQuote => {
                if ch == delim {
                    row.push(std::mem::take(&mut field));
                    state = CsvState::StartField;
                } else if ch == '\n' || ch == '\r' {
                    if ch == '\r' && i + 1 < chars.len() && chars[i + 1] == '\n' {
                        i += 1;
                    }
                    row.push(std::mem::take(&mut field));
                    rows.push(std::mem::take(&mut row));
                    state = CsvState::StartField;
                    row_touched = false;
                } else {
                    return Err(malformed());
                }
            }
            CsvState::AfterQuoteLoose => {
                if ch == delim {
                    row.push(std::mem::take(&mut field));
                    state = CsvState::StartField;
                } else if ch == '\n' || ch == '\r' {
                    if ch == '\r' && i + 1 < chars.len() && chars[i + 1] == '\n' {
                        i += 1;
                    }
                    row.push(std::mem::take(&mut field));
                    rows.push(std::mem::take(&mut row));
                    state = CsvState::StartField;
                    row_touched = false;
                } else {
                    field.push(ch);
                    state = CsvState::InField;
                }
            }
        }
        i += 1;
    }
    if state == CsvState::InQuoted {
        return Err(malformed());
    }
    if state != CsvState::StartField || row_touched || !row.is_empty() {
        row.push(field);
        rows.push(row);
    }
    Ok(rows)
}

struct Table {
    headers: Vec<String>,
    data: Vec<Vec<String>>,
}

/// Port of load_csv(strict_ragged=True) + select_header(header_row=1,
/// auto_heal=False) for the standard CSV path. When expected_sha256 is
/// non-empty, the file bytes must hash to it (SHA-256, as Python's
/// file_hash) — this closes the window between Python's inspect/preview
/// and the sidecar re-reading the file from disk.
fn load_table(path: &str, expected_sha256: &str, dialect: Option<Dialect>) -> Result<Table, AppError> {
    let raw = std::fs::read(path).map_err(|e| AppError::new("io_error", format!("Cannot read file: {e}")))?;
    if !expected_sha256.is_empty() {
        let digest = format!("{:x}", Sha256::digest(&raw));
        if !digest.eq_ignore_ascii_case(expected_sha256) {
            return Err(AppError::new("source_changed", "File đã thay đổi sau khi đọc; cần nạp lại trước khi chạy."));
        }
    }
    let text = decode_bytes(&raw);
    let dialect = dialect.unwrap_or(Dialect {
        delim: sniff_delimiter(&text),
        quotechar: Some('"'),
        quoting: 0,
        doublequote: true,
        skipinitialspace: false,
    });
    let rows = parse_csv(&text, &dialect)?;
    if rows.is_empty() {
        return Err(AppError::new("empty_csv", "CSV rỗng."));
    }
    let width = rows[0].len();
    for (idx, row) in rows.iter().enumerate() {
        if idx == 0 {
            if width == 0 || width > 60 {
                return Err(AppError::new("csv_limits", "CSV vượt giới hạn 20000 dòng dữ liệu / 60 cột / 400000 ô."));
            }
            continue;
        }
        if row.len() != width {
            return Err(AppError::new("ragged_csv", "Các dòng CSV có số cột khác nhau; cần sửa cấu trúc trước."));
        }
        if width > 60 || (idx + 1) * width > 400_000 || idx >= 20_001 {
            return Err(AppError::new("csv_limits", "CSV vượt giới hạn 20000 dòng dữ liệu / 60 cột / 400000 ô."));
        }
        for value in row {
            if value.chars().count() > 32_767
                || value.chars().any(|c| ('\u{0}'..='\u{8}').contains(&c) || c == '\u{b}' || c == '\u{c}' || ('\u{e}'..='\u{1f}').contains(&c))
            {
                return Err(AppError::new("bad_cell", "CSV có ô dài quá 32767 ký tự hoặc ký tự điều khiển không hợp lệ trong Excel."));
            }
        }
    }
    // select_header: trim to occupied column bounds, strip header names.
    let occupied: Vec<bool> = (0..width).map(|c| rows.iter().any(|r| !r[c].is_empty())).collect();
    let first = match occupied.iter().position(|&o| o) {
        Some(p) => p,
        None => return Err(AppError::new("no_data", "Không có dữ liệu từ dòng tiêu đề đã chọn.")),
    };
    let last = width - occupied.iter().rev().position(|&o| o).unwrap_or(0);
    let headers: Vec<String> = rows[0][first..last].iter().map(|h| trim_py(h).to_string()).collect();
    let data: Vec<Vec<String>> = rows[1..].iter().map(|r| r[first..last].to_vec()).collect();
    Ok(Table { headers, data })
}

// ---------------------------------------------------------------------------
// Verify engine (port of run_verify) + report writer
// ---------------------------------------------------------------------------

#[derive(Serialize)]
struct Summary {
    action: &'static str,
    source_rows: usize,
    reference_rows: usize,
    compared_columns: usize,
    matched_rows: usize,
    mismatch_rows: usize,
    missing_rows: usize,
    duplicate_ref_rows: usize,
    blank_key_rows: usize,
    extra_ref_rows: usize,
    reference_duplicate_keys: usize,
    cells_compared: usize,
    cells_mismatch: usize,
}

fn csv_escape(field: &str) -> String {
    if field.contains(',') || field.contains('"') || field.contains('\r') || field.contains('\n') {
        format!("\"{}\"", field.replace('"', "\"\""))
    } else {
        field.to_string()
    }
}

/// Byte-level port of the report _execute_impl writes: utf-8-sig BOM,
/// csv.writer defaults (\r\n terminators, minimal quoting).
fn render_report_csv(issues: &[Value], extra_ref_keys: &[String]) -> Vec<u8> {
    let mut out: Vec<u8> = vec![0xEF, 0xBB, 0xBF];
    let mut push_row = |cells: &[String]| {
        let line = cells.iter().map(|c| csv_escape(c)).collect::<Vec<_>>().join(",");
        out.extend_from_slice(line.as_bytes());
        out.extend_from_slice(b"\r\n");
    };
    push_row(&[
        "Dòng".into(),
        "Khóa".into(),
        "Cột".into(),
        "Giá trị file gốc".into(),
        "Giá trị file đối chiếu".into(),
        "Kết quả".into(),
    ]);
    for issue in issues {
        let get = |k: &str| -> String {
            match issue.get(k) {
                Some(Value::String(s)) => s.clone(),
                Some(Value::Number(n)) => n.to_string(),
                _ => String::new(),
            }
        };
        push_row(&[get("row"), get("key"), get("column"), get("source_value"), get("reference_value"), get("status")]);
    }
    for key in extra_ref_keys {
        push_row(&[String::new(), key.clone(), String::new(), String::new(), String::new(), "Chỉ có trong file đối chiếu".into()]);
    }
    out
}

fn param_str(params: &Value, name: &str) -> Result<String, AppError> {
    params
        .get(name)
        .and_then(|v| v.as_str())
        .map(|s| s.to_string())
        .ok_or_else(|| AppError::new("bad_params", format!("Missing or non-string param: {name}")))
}

fn run_verify_csv(params: &Value) -> Result<Value, AppError> {
    let source_path = param_str(params, "source")?;
    let reference_path = param_str(params, "reference")?;
    let key = param_str(params, "key")?;
    let ref_key = param_str(params, "ref_key")?;
    let output_csv = param_str(params, "output_csv")?;
    let compare_columns: Vec<String> = params
        .get("compare_columns")
        .and_then(|v| v.as_array())
        .map(|arr| arr.iter().filter_map(|v| v.as_str().map(|s| s.to_string())).collect())
        .unwrap_or_default();
    if compare_columns.is_empty() {
        return Err(AppError::new("bad_params", "compare_columns must be a non-empty array."));
    }
    let allow_dates = params.get("allow_dates").and_then(|v| v.as_bool()).unwrap_or(false);
    let vn_dot = params.get("vn_dot_thousands").and_then(|v| v.as_bool()).unwrap_or(true);

    let source_sha = params.get("source_sha256").and_then(|v| v.as_str()).unwrap_or("");
    let reference_sha = params.get("reference_sha256").and_then(|v| v.as_str()).unwrap_or("");
    let source_dialect = parse_dialect(params, "source_dialect")?;
    let reference_dialect = parse_dialect(params, "reference_dialect")?;
    let source = load_table(&source_path, source_sha, source_dialect)?;
    let reference = load_table(&reference_path, reference_sha, reference_dialect)?;

    let col_pos = |table: &Table, name: &str| -> Result<usize, AppError> {
        table
            .headers
            .iter()
            .position(|h| h == name)
            .ok_or_else(|| AppError::new("missing_column", format!("Column not found: {name}")))
    };
    let key_col = col_pos(&source, &key)?;
    let ref_key_col = col_pos(&reference, &ref_key)?;
    let mut src_idx: Vec<usize> = Vec::new();
    let mut ref_idx: Vec<usize> = Vec::new();
    for c in &compare_columns {
        src_idx.push(col_pos(&source, c)?);
        ref_idx.push(col_pos(&reference, c)?);
    }

    let src_keys: Vec<String> = source.data.iter().map(|r| key_value_str(&r[key_col], allow_dates)).collect();
    let ref_keys: Vec<String> = reference.data.iter().map(|r| key_value_str(&r[ref_key_col], allow_dates)).collect();

    let mut ref_index: HashMap<String, usize> = HashMap::new();
    let mut ref_order: Vec<String> = Vec::new();
    let mut ref_dup_keys: HashSet<String> = HashSet::new();
    for (j, k) in ref_keys.iter().enumerate() {
        if k.is_empty() {
            continue;
        }
        if ref_index.contains_key(k) {
            ref_dup_keys.insert(k.clone());
        } else {
            ref_index.insert(k.clone(), j);
            ref_order.push(k.clone());
        }
    }

    let mut issues: Vec<Value> = Vec::new();
    let mut used_ref: HashSet<String> = HashSet::new();
    let (mut matched_rows, mut mismatch_rows, mut missing_rows) = (0usize, 0usize, 0usize);
    let (mut duplicate_ref_rows, mut blank_key_rows) = (0usize, 0usize);
    let (mut cells_compared, mut cells_mismatch) = (0usize, 0usize);

    for (i, row) in source.data.iter().enumerate() {
        let excel_row = i + 2; // header_row = 1
        let k = &src_keys[i];
        let key_disp = row[key_col].clone();
        if k.is_empty() {
            blank_key_rows += 1;
            issues.push(json!({"row": excel_row, "key": key_disp, "column": "", "source_value": "", "reference_value": "", "status": "Khóa trống"}));
            continue;
        }
        if ref_dup_keys.contains(k) {
            duplicate_ref_rows += 1;
            used_ref.insert(k.clone());
            issues.push(json!({"row": excel_row, "key": key_disp, "column": "", "source_value": "", "reference_value": "", "status": "Khóa trùng trong file đối chiếu"}));
            continue;
        }
        let j = match ref_index.get(k) {
            Some(&j) => j,
            None => {
                missing_rows += 1;
                issues.push(json!({"row": excel_row, "key": key_disp, "column": "", "source_value": "", "reference_value": "", "status": "Không có trong file đối chiếu"}));
                continue;
            }
        };
        used_ref.insert(k.clone());
        let mut row_bad = false;
        for (ci, col_name) in compare_columns.iter().enumerate() {
            cells_compared += 1;
            let a = &source.data[i][src_idx[ci]];
            let b = &reference.data[j][ref_idx[ci]];
            if !cell_equal(a, b, allow_dates, vn_dot) {
                cells_mismatch += 1;
                row_bad = true;
                issues.push(json!({"row": excel_row, "key": key_disp, "column": col_name, "source_value": a, "reference_value": b, "status": "Lệch"}));
            }
        }
        if row_bad {
            mismatch_rows += 1;
        } else {
            matched_rows += 1;
        }
    }

    let extra_ref_keys: Vec<String> = ref_order.into_iter().filter(|k| !used_ref.contains(k)).collect();
    let summary = Summary {
        action: "verify",
        source_rows: source.data.len(),
        reference_rows: reference.data.len(),
        compared_columns: compare_columns.len(),
        matched_rows,
        mismatch_rows,
        missing_rows,
        duplicate_ref_rows,
        blank_key_rows,
        extra_ref_rows: extra_ref_keys.len(),
        reference_duplicate_keys: ref_dup_keys.len(),
        cells_compared,
        cells_mismatch,
    };

    let report_bytes = render_report_csv(&issues, &extra_ref_keys);
    std::fs::write(&output_csv, &report_bytes).map_err(|e| AppError::new("io_error", format!("Cannot write report: {e}")))?;

    Ok(json!({
        "summary": serde_json::to_value(&summary).unwrap(),
        "issues": issues,
        "extra_ref_keys": extra_ref_keys,
        "output_csv": output_csv,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn key_normalization_matches_python() {
        // NFC/NFD equivalence for Vietnamese text.
        let nfd = "Nguye\u{0302}\u{0303}n";
        assert_eq!(key_value_str("Nguyễn", false), key_value_str(nfd, false));
        // Casefold: sharp-s and final sigma.
        assert_eq!(key_value_str("STRASSE", false), key_value_str("straße", false));
        assert_eq!(key_value_str("ΟΣ", false), "οσ");
        // NBSP and zero-width cleanup + trim.
        assert_eq!(key_value_str("\u{a0}SV01\u{200b} ", false), "sv01");
        // Empty stays empty.
        assert_eq!(key_value_str("", false), "");
    }

    #[test]
    fn date_keys() {
        assert_eq!(key_value_str("01/02/2024", true), "2024-02-01");
        assert_eq!(key_value_str("2024-02-01", true), "2024-02-01");
        assert_eq!(key_value_str("31/02/2024", true), "31/02/2024");
        assert_eq!(key_value_str("01/02/2024", false), "01/02/2024");
    }

    #[test]
    fn lenient_numbers() {
        assert!(numbers_equal("500.000", "500000", true));
        assert!(!numbers_equal("500.000", "500000", false));
        assert!(numbers_equal("0.500", "0.5", true));
        assert!(numbers_equal("1,5", "1.5", true));
        assert!(numbers_equal("1.000.000", "1000000", true));
        assert!(numbers_equal("(1.000)", "-1000", true));
        assert!(numbers_equal("1,000", "1000", true));
        assert!(!numbers_equal("abc", "123", true));
        assert!(!numbers_equal("12.34.56", "123456", true));
    }

    #[test]
    fn cell_equality() {
        assert!(cell_equal("", "", false, true));
        assert!(!cell_equal("", "0", false, true));
        assert!(cell_equal("Điểm", "điểm", false, true));
        assert!(!cell_equal("8", "9", false, true));
    }
}
