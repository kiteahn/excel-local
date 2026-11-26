use std::sync::OnceLock;

use regex::{Captures, Regex};
use serde_json::Value;

fn regex(pattern: &'static str) -> Regex {
    static PATTERNS: OnceLock<std::sync::Mutex<std::collections::HashMap<&'static str, Regex>>> =
        OnceLock::new();
    let patterns = PATTERNS.get_or_init(|| std::sync::Mutex::new(std::collections::HashMap::new()));
    let mut patterns = patterns.lock().unwrap();
    let found = patterns
        .entry(pattern)
        .or_insert_with(|| Regex::new(pattern).expect("static privacy regex must compile"));
    found.clone()
}

const PII: &[(&str, &str)] = &[
    (
        r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+",
        "[EMAIL_AN_DANH]",
    ),
    (
        r"(?i)(?:sk-[a-zA-Z0-9_-]{20,}|ghp_[a-zA-Z0-9]{36}|Bearer\s+[a-zA-Z0-9_.\-]+)",
        "[KEY_AN_DANH]",
    ),
    (
        r"(?i)(?:mật khẩu|mat khau|password|token|secret)(?:\s*[:=]\s*|\s+là\s+|\s+la\s+|(?:\s+\S+){1,3}?\s+là\s+|(?:\s+\S+){1,3}?\s+la\s+|(?:\s+\S+){1,2}?\s*[:=]\s*)\S+",
        "[MAT_KHAU_AN_DANH]",
    ),
    (
        r"(?:(?:\(\+84\)\s*|\+84\s*|84|0)[\s.-]?(?:3[2-9]|5[25689]|7[06-9]|8[1-9]|9[0-9])[\s.-]?(?:\d[\s.-]?){6}\d\b)",
        "[SDT_AN_DANH]",
    ),
    (r"\b0\d{11}\b", "[CCCD_AN_DANH]"),
    (r"\b\d{10}(?:-\d{3})?\b", "[MST_AN_DANH]"),
    (r"\b(?:\d[\s.-]?){11,18}\d\b", "[STK_AN_DANH]"),
    (r"\b\d{9}\b", "[CMND_AN_DANH]"),
];

const TITLE_NAME: &str = r"\b((?i:sinh viên|học sinh|thầy giáo|cô giáo|thầy|cô|anh|chị|ông|bà))\s+([A-ZÀ-ỸĐ][a-zà-ỹđ]*(?:\s+[A-ZÀ-ỸĐ][a-zà-ỹđ]*){1,4})\b";
const MONEY_9: &str = r"(?i)\b(?P<num>\d{9})\s*(?:đồng|vnđ|vnd|nghìn|ngàn|triệu|tỷ|tỉ|đ)\b";
const STUDENT_ID_9: &str =
    r"(?i)\b(?:MSSV|MSV|mã\s+SV|mã\s+(?:số\s+)?sinh\s+viên)\s*[:=._-]{0,3}\s*(?P<num>\d{9})\b";
const BUSINESS_CODE_13: &str =
    r"(?i)\b(?:mã|ma)\b(?P<mid>(?:\s+[^\W\d_]+){0,3}\s*[:=._-]{0,3}\s*)(?P<num>\d{13})\b";
const BANK_CONTEXT: &str = r"(?i)(?:tài\s*khoản|ngân\s*hàng|\bstk\b|\btk\b)";
const WORDS: &str = r"[^\W\d_]+";
const PLACE_PREFIX: &str = r"(?i)(?:đường|phố|quận|huyện|phường|xã|thị\s+trấn|thôn|ấp|tỉnh|thành\s+phố|tp\.?|trường|trung\s+tâm|công\s+ty|ngân\s+hàng|bệnh\s+viện|ủy\s+ban|uỷ\s+ban)\s*$";

const SURNAMES: &[&str] = &[
    "nguyễn", "nguyen", "trần", "tran", "lê", "le", "phạm", "pham", "hoàng", "hoang", "huỳnh",
    "huynh", "phan", "vũ", "vu", "võ", "vo", "đặng", "dang", "bùi", "bui", "đỗ", "do", "hồ", "ho",
    "ngô", "ngo", "dương", "duong", "lý", "ly", "trịnh", "trinh", "đinh", "dinh", "tô", "to",
    "trương", "truong", "lương", "luong", "mai", "cao", "đào", "dao", "tạ", "ta", "lâm", "lam",
    "hà", "ha", "chu", "châu", "chau", "quách", "quach", "mạc", "mac", "tiêu", "tieu", "thái",
    "thai", "la", "vương", "vuong", "lưu", "luu",
];
const PLACES: &[&str] = &[
    "hồ chí minh",
    "trần hưng đạo",
    "lý thường kiệt",
    "phạm ngũ lão",
    "đinh tiên hoàng",
    "võ văn tần",
    "hai bà trưng",
];

pub fn anonymize_prompt(text: &str) -> String {
    if text.is_empty() {
        return text.to_owned();
    }
    let (mut text, protected) = protect_context_spans(text);
    for (pattern, replacement) in PII {
        text = regex(pattern).replace_all(&text, *replacement).into_owned();
    }
    let title_regex = regex(TITLE_NAME);
    text = title_regex
        .replace_all(&text, |captures: &Captures<'_>| {
            format!("{} [TEN_AN_DANH]", captures.get(1).unwrap().as_str())
        })
        .into_owned();
    for (start, end) in standalone_name_spans(&text).into_iter().rev() {
        text.replace_range(start..end, "[TEN_AN_DANH]");
    }
    for (token, original) in protected {
        text = text.replace(&token, &original);
    }
    text
}

fn protect_context_spans(text: &str) -> (String, Vec<(String, String)>) {
    let mut spans = Vec::new();
    for pattern in [MONEY_9, STUDENT_ID_9] {
        spans.extend(regex(pattern).captures_iter(text).filter_map(|capture| {
            capture
                .name("num")
                .map(|matched| (matched.start(), matched.end()))
        }));
    }
    let bank_context = regex(BANK_CONTEXT);
    for capture in regex(BUSINESS_CODE_13).captures_iter(text) {
        if !bank_context.is_match(capture.name("mid").map_or("", |matched| matched.as_str())) {
            if let Some(number) = capture.name("num") {
                spans.push((number.start(), number.end()));
            }
        }
    }
    if spans.is_empty() {
        return (text.to_owned(), Vec::new());
    }
    spans.sort_unstable();
    let mut merged: Vec<(usize, usize)> = Vec::new();
    for (start, end) in spans {
        if merged.last().is_some_and(|(_, last_end)| start < *last_end) {
            continue;
        }
        merged.push((start, end));
    }
    let mut output = String::with_capacity(text.len());
    let mut mapping = Vec::new();
    let mut position = 0;
    for (index, (start, end)) in merged.into_iter().enumerate() {
        let token = format!("\u{e000}{index}\u{e001}");
        output.push_str(&text[position..start]);
        output.push_str(&token);
        mapping.push((token, text[start..end].to_owned()));
        position = end;
    }
    output.push_str(&text[position..]);
    (output, mapping)
}

fn title_case(word: &str) -> bool {
    let mut chars = word.chars();
    chars.next().is_some_and(char::is_uppercase) && chars.all(char::is_lowercase)
}

fn looks_like_name(words: &[&str]) -> bool {
    if !matches!(words.len(), 3 | 4) || !SURNAMES.contains(&words[0].to_lowercase().as_str()) {
        return false;
    }
    if words.iter().all(|word| title_case(word)) {
        return true;
    }
    words.iter().all(|word| *word == word.to_lowercase())
        && matches!(
            words[1].to_lowercase().as_str(),
            "văn" | "van" | "thị" | "thi"
        )
}

fn standalone_name_spans(text: &str) -> Vec<(usize, usize)> {
    let words: Vec<(usize, usize, &str)> = regex(WORDS)
        .find_iter(text)
        .map(|matched| (matched.start(), matched.end(), matched.as_str()))
        .collect();
    let mut spans = Vec::new();
    let mut index = 0;
    while index < words.len() {
        let mut found = None;
        for size in [4usize, 3] {
            if index + size > words.len() {
                continue;
            }
            let window = &words[index..index + size];
            if window
                .windows(2)
                .any(|pair| !text[pair[0].1..pair[1].0].trim().is_empty())
            {
                continue;
            }
            let parts: Vec<&str> = window.iter().map(|(_, _, word)| *word).collect();
            if !looks_like_name(&parts) {
                continue;
            }
            let lowered = parts.join(" ").to_lowercase();
            if PLACES.contains(&lowered.as_str()) {
                continue;
            }
            let start = window[0].0;
            let mut prefix_start = start.saturating_sub(30);
            while !text.is_char_boundary(prefix_start) {
                prefix_start += 1;
            }
            if regex(PLACE_PREFIX).is_match(&text[prefix_start..start]) {
                continue;
            }
            found = Some((start, window[size - 1].1, size));
            break;
        }
        if let Some((start, end, size)) = found {
            spans.push((start, end));
            index += size;
        } else {
            index += 1;
        }
    }
    spans
}

pub fn is_pii_header(header: &str) -> bool {
    if header.is_empty() {
        return false;
    }
    [
        r"^\s*0\d{11}\s*$",
        r"^\s*\d{9}\s*$",
        r"^\s*(?:\+?84|0)[35789]\d{8}\s*$",
        r"^\s*[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+\s*$",
        r"^\s*\d{10,19}\s*$",
    ]
    .iter()
    .any(|pattern| regex(pattern).is_match(header))
}

pub fn anonymize_columns(
    columns: &[String],
) -> (Vec<String>, std::collections::HashMap<String, String>) {
    let mut mapping = std::collections::HashMap::new();
    let safe_columns = columns
        .iter()
        .enumerate()
        .map(|(index, column)| {
            if is_pii_header(column) {
                let alias = format!("[COT_BAO_MAT_{}]", index + 1);
                mapping.insert(alias.clone(), column.clone());
                alias
            } else {
                column.clone()
            }
        })
        .collect();
    (safe_columns, mapping)
}

pub fn deanonymize_plan(plan: &mut Value, mapping: &std::collections::HashMap<String, String>) {
    let Some(plan) = plan.as_object_mut() else {
        return;
    };
    for key in ["key", "value", "ref_key", "ref_value"] {
        if let Some(alias) = plan.get(key).and_then(Value::as_str) {
            if let Some(original) = mapping.get(alias) {
                plan.insert(key.to_owned(), Value::String(original.clone()));
            }
        }
    }
}

pub fn mask_secret(key: &str) -> String {
    let characters: Vec<char> = key.chars().collect();
    match characters.len() {
        0 => String::new(),
        1..=8 => "***".to_owned(),
        _ => format!(
            "{}...{}",
            characters[..3].iter().collect::<String>(),
            characters[characters.len() - 4..]
                .iter()
                .collect::<String>()
        ),
    }
}

pub fn sanitize_error(message: &str) -> String {
    let message = regex(r"Bearer\s+[A-Za-z0-9_\-\.]+").replace_all(message, "Bearer [MASKED]");
    regex(r"sk-[A-Za-z0-9_\-]{20,}")
        .replace_all(&message, "sk-[MASKED]")
        .into_owned()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn anonymization_matches_the_python_212_case_corpus() {
        let corpus: Vec<(String, String)> =
            serde_json::from_str(include_str!("../tests/fixtures/privacy_guard.json")).unwrap();
        for (prompt, expected) in corpus {
            assert_eq!(anonymize_prompt(&prompt), expected, "prompt: {prompt}");
        }
    }

    #[test]
    fn pii_headers_alias_roundtrip_and_secret_scrubbing_match_contract() {
        let columns = vec![
            "STT".to_owned(),
            "079201004567".to_owned(),
            "person@example.edu".to_owned(),
        ];
        let (safe, mapping) = anonymize_columns(&columns);
        assert_eq!(safe, ["STT", "[COT_BAO_MAT_2]", "[COT_BAO_MAT_3]"]);
        let mut plan = serde_json::json!({"key":"[COT_BAO_MAT_2]", "value":"[COT_BAO_MAT_3]"});
        deanonymize_plan(&mut plan, &mapping);
        assert_eq!(plan["key"], "079201004567");
        assert_eq!(plan["value"], "person@example.edu");
        assert_eq!(mask_secret("sk-1234567890abcdefghij"), "sk-...ghij");
        assert_eq!(mask_secret("secret"), "***");
        assert_eq!(mask_secret(""), "");
        assert_eq!(
            sanitize_error("Failed: Bearer abcDEF123456.ghi-789 and sk-1234567890abcdefghij"),
            "Failed: Bearer [MASKED] and sk-[MASKED]"
        );
    }
}
