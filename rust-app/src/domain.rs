use std::str::FromStr;

use caseless::default_case_fold_str;
use chrono::{Duration, NaiveDate};
use rust_decimal::Decimal;
use rust_decimal::prelude::ToPrimitive;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet};
use unicode_normalization::UnicodeNormalization;

/// JSON input/output shape accepted by `app.validate_plan`.
#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Plan {
    pub action: String,
    #[serde(default)]
    pub key: String,
    #[serde(default)]
    pub value: String,
    #[serde(default)]
    pub ref_key: String,
    #[serde(default)]
    pub ref_value: String,
    #[serde(default)]
    pub message: String,
    #[serde(default)]
    pub lenient_numbers: bool,
    #[serde(default)]
    pub allow_dates: bool,
    #[serde(default)]
    pub provider: String,
    #[serde(default)]
    pub clean_output: bool,
    #[serde(default)]
    pub engine_used: String,
    #[serde(default)]
    pub condition: String,
    #[serde(default)]
    pub selected_columns: String,
    #[serde(default = "default_agg")]
    pub agg: String,
}

fn default_agg() -> String {
    "sum".to_owned()
}

impl Default for Plan {
    fn default() -> Self {
        Self {
            action: String::new(),
            key: String::new(),
            value: String::new(),
            ref_key: String::new(),
            ref_value: String::new(),
            message: String::new(),
            lenient_numbers: false,
            allow_dates: false,
            provider: String::new(),
            clean_output: false,
            engine_used: String::new(),
            condition: String::new(),
            selected_columns: String::new(),
            agg: default_agg(),
        }
    }
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct Snapshot {
    pub path: String,
    pub sheet: String,
    pub hash: String,
    pub header_row: usize,
    #[serde(default)]
    pub column_offset: usize,
    pub headers: Vec<String>,
    pub data: Vec<Vec<Value>>,
    #[serde(default)]
    pub metadata: Value,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize)]
pub struct VerifySummary {
    pub action: String,
    pub source_rows: usize,
    pub reference_rows: usize,
    pub compared_columns: usize,
    pub matched_rows: usize,
    pub mismatch_rows: usize,
    pub missing_rows: usize,
    pub duplicate_ref_rows: usize,
    pub blank_key_rows: usize,
    pub extra_ref_rows: usize,
    pub reference_duplicate_keys: usize,
    pub cells_compared: usize,
    pub cells_mismatch: usize,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct VerifyIssue {
    pub row: usize,
    pub key: String,
    pub column: String,
    pub source_value: String,
    pub reference_value: String,
    pub status: String,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize)]
pub struct VerifyResult {
    pub summary: VerifySummary,
    pub issues: Vec<VerifyIssue>,
    pub extra_ref_keys: Vec<String>,
}

#[derive(Clone, Debug, PartialEq)]
pub enum ValidatedPlan {
    Ready(Plan),
    Clarify(Plan),
}

/// Normalize an AI or heuristic proposal before validating it against the
/// selected snapshots. This follows `ai_client.sanitize_plan` field rules.
pub fn sanitize_plan(
    mut plan: Plan,
    source_columns: &[String],
    reference_columns: &[String],
) -> Plan {
    if !matches!(
        plan.action.as_str(),
        "lookup" | "summary" | "clean" | "filter" | "verify" | "clarify"
    ) {
        plan.action = "clarify".to_owned();
    }
    if !plan.key.is_empty() && !source_columns.is_empty() {
        plan.key =
            fuzzy_match_column(&plan.key, source_columns).unwrap_or_else(|| plan.key.clone());
    }
    if plan.action == "summary" && !plan.value.is_empty() && !source_columns.is_empty() {
        plan.value =
            fuzzy_match_column(&plan.value, source_columns).unwrap_or_else(|| plan.value.clone());
    }
    if plan.action == "summary" && plan.agg != "avg" {
        plan.agg = "sum".to_owned();
    }
    if !plan.ref_key.is_empty() && !reference_columns.is_empty() {
        plan.ref_key = fuzzy_match_column(&plan.ref_key, reference_columns)
            .unwrap_or_else(|| plan.ref_key.clone());
    }
    if !plan.ref_value.is_empty() && !reference_columns.is_empty() {
        plan.ref_value = fuzzy_match_column(&plan.ref_value, reference_columns)
            .unwrap_or_else(|| plan.ref_value.clone());
    }
    match plan.action.as_str() {
        "filter" => {
            let selected = if plan.selected_columns.is_empty() {
                &plan.ref_key
            } else {
                &plan.selected_columns
            };
            let resolved = resolve_selected_columns(selected, source_columns, None);
            if !resolved.is_empty() {
                plan.selected_columns = resolved.join(", ");
                plan.ref_key = plan.selected_columns.clone();
            }
        }
        "verify" if !plan.selected_columns.is_empty() => {
            let resolved = resolve_selected_columns(
                &plan.selected_columns,
                source_columns,
                Some(reference_columns),
            );
            if !resolved.is_empty() {
                plan.selected_columns = resolved.join(", ");
            }
        }
        _ => {}
    }
    plan
}

fn resolve_selected_columns(
    requested: &str,
    source_columns: &[String],
    reference_columns: Option<&[String]>,
) -> Vec<String> {
    let mut resolved = Vec::new();
    for candidate in requested
        .split([',', ';', '\n'])
        .map(str::trim)
        .filter(|candidate| !candidate.is_empty())
    {
        let source = if source_columns.is_empty() {
            candidate.to_owned()
        } else {
            fuzzy_match_column(candidate, source_columns).unwrap_or_else(|| candidate.to_owned())
        };
        if !source_columns.contains(&source) {
            continue;
        }
        let valid = match reference_columns {
            Some(columns) => {
                let reference = if columns.is_empty() {
                    candidate.to_owned()
                } else {
                    fuzzy_match_column(candidate, columns).unwrap_or_else(|| candidate.to_owned())
                };
                columns.contains(&reference) && source == reference
            }
            None => true,
        };
        if valid && !resolved.contains(&source) {
            resolved.push(source);
        }
    }
    resolved
}

pub fn validate_plan(
    mut plan: Plan,
    source: &Snapshot,
    reference: Option<&Snapshot>,
    allow_clarify: bool,
) -> Result<ValidatedPlan, String> {
    for (field, value) in [
        ("action", plan.action.as_str()),
        ("key", plan.key.as_str()),
        ("value", plan.value.as_str()),
        ("ref_key", plan.ref_key.as_str()),
        ("ref_value", plan.ref_value.as_str()),
        ("message", plan.message.as_str()),
        ("engine_used", plan.engine_used.as_str()),
        ("condition", plan.condition.as_str()),
        ("selected_columns", plan.selected_columns.as_str()),
    ] {
        if value.chars().count() > 2000 {
            return Err(format!("Tham số kế hoạch {field} phải là chuỗi ngắn."));
        }
    }
    if !matches!(
        plan.action.as_str(),
        "lookup" | "summary" | "clean" | "filter" | "verify" | "clarify"
    ) {
        return Err("Thao tác ngoài danh sách được phép.".to_owned());
    }
    if plan.action == "clarify" {
        return if allow_clarify {
            Ok(ValidatedPlan::Clarify(plan))
        } else {
            Err(if plan.message.is_empty() {
                "Yêu cầu chưa đủ rõ.".to_owned()
            } else {
                plan.message
            })
        };
    }
    if !source.headers.contains(&plan.key) {
        if let Some(column) = fuzzy_match_column(&plan.key, &source.headers) {
            plan.key = column;
        } else if allow_clarify {
            return Ok(ValidatedPlan::Clarify(clarify(
                "",
                "",
                "",
                "",
                format!(
                    "Không tìm thấy cột \"{}\" trong bảng nguồn. Vui lòng kiểm tra lại tên cột.",
                    plan.key
                ),
            )));
        } else {
            return Err(format!(
                "Cột khóa/nhóm/làm sạch/lọc \"{}\" không tồn tại trong nguồn.",
                plan.key
            ));
        }
    }

    if plan.action == "filter" {
        if plan.value.is_empty() {
            plan.value = "*".to_owned();
        }
        let selected = if plan.selected_columns.is_empty() {
            plan.ref_key.clone()
        } else {
            plan.selected_columns.clone()
        };
        if !selected.is_empty() {
            let mut resolved = Vec::new();
            for candidate in split_columns(&selected) {
                if let Some(column) = fuzzy_match_column(candidate, &source.headers) {
                    if !resolved.contains(&column) {
                        resolved.push(column);
                    }
                } else {
                    return Err(format!(
                        "Cột trích xuất \"{candidate}\" không tồn tại trong nguồn."
                    ));
                }
            }
            if !resolved.is_empty() {
                plan.selected_columns = resolved.join(", ");
                plan.ref_key = plan.selected_columns.clone();
            }
        }
        return Ok(ValidatedPlan::Ready(plan));
    }

    if plan.action == "summary" && !source.headers.contains(&plan.value) {
        if let Some(column) = fuzzy_match_column(&plan.value, &source.headers) {
            plan.value = column;
        } else if allow_clarify {
            return Ok(ValidatedPlan::Clarify(clarify(
                plan.key,
                "",
                "",
                "",
                format!(
                    "Không tìm thấy cột cần cộng \"{}\" trong nguồn.",
                    plan.value
                ),
            )));
        } else {
            return Err(format!(
                "Cột cần cộng \"{}\" không tồn tại trong nguồn.",
                plan.value
            ));
        }
    }
    if plan.action == "summary" && !matches!(plan.agg.as_str(), "sum" | "avg") {
        return Err(format!(
            "Phép tổng hợp \"{}\" chưa được hỗ trợ (chỉ 'sum' hoặc 'avg').",
            plan.agg
        ));
    }

    if plan.action == "lookup" {
        let Some(reference) = reference else {
            if allow_clarify {
                return Ok(ValidatedPlan::Clarify(clarify(
                    plan.key,
                    "",
                    "",
                    "",
                    "Yêu cầu đối chiếu cần có bảng danh mục. Vui lòng chọn và nạp file Danh mục trước khi tiếp tục.",
                )));
            }
            return Err("Đối chiếu cần một bảng danh mục.".to_owned());
        };
        for (field, label, columns) in [
            ("ref_key", "cột đối chiếu", reference.headers.as_slice()),
            ("ref_value", "cột trả về", reference.headers.as_slice()),
        ] {
            let value = if field == "ref_key" {
                &mut plan.ref_key
            } else {
                &mut plan.ref_value
            };
            if !columns.contains(value) {
                if let Some(column) = fuzzy_match_column(value, columns) {
                    *value = column;
                } else if allow_clarify {
                    let msg = format!("Không tìm thấy {label} \"{value}\" trong danh mục.");
                    return Ok(ValidatedPlan::Clarify(clarify(plan.key, "", "", "", msg)));
                } else {
                    return Err(format!(
                        "{} \"{}\" không tồn tại trong danh mục.",
                        if field == "ref_key" {
                            "Cột đối chiếu"
                        } else {
                            "Cột trả về"
                        },
                        value
                    ));
                }
            }
        }
    }

    if plan.action == "verify" {
        let Some(reference) = reference else {
            if allow_clarify {
                return Ok(ValidatedPlan::Clarify(clarify(
                    plan.key,
                    "",
                    "",
                    "",
                    "Kiểm chứng cần có file đối chiếu. Vui lòng chọn và nạp file ở khung \"File đối chiếu / Danh mục\" trước khi tiếp tục.",
                )));
            }
            return Err("Kiểm chứng cần một file đối chiếu.".to_owned());
        };
        if !reference.headers.contains(&plan.ref_key) {
            if let Some(column) = fuzzy_match_column(&plan.ref_key, &reference.headers) {
                plan.ref_key = column;
            } else if allow_clarify {
                return Ok(ValidatedPlan::Clarify(clarify(
                    plan.key,
                    "",
                    "",
                    "",
                    format!(
                        "Không tìm thấy cột khóa \"{}\" trong file đối chiếu.",
                        plan.ref_key
                    ),
                )));
            } else {
                return Err(format!(
                    "Cột khóa \"{}\" không tồn tại trong file đối chiếu.",
                    plan.ref_key
                ));
            }
        }
        let candidates = split_columns(&plan.selected_columns);
        if candidates.is_empty() {
            if allow_clarify {
                return Ok(ValidatedPlan::Clarify(clarify(
                    plan.key,
                    "",
                    plan.ref_key,
                    "",
                    "Chưa chọn cột cần kiểm chứng. Hãy liệt kê các cột cần so (có cùng tên ở cả hai file), ngăn cách bằng dấu phẩy.",
                )));
            }
            return Err("Kiểm chứng cần ít nhất một cột để so sánh.".to_owned());
        }
        let mut resolved = Vec::new();
        for candidate in candidates {
            let source_match = fuzzy_match_column(candidate, &source.headers);
            let reference_match = fuzzy_match_column(candidate, &reference.headers);
            if source_match
                .as_deref()
                .is_none_or(|column| !source.headers.contains(&column.to_owned()))
                || reference_match
                    .as_deref()
                    .is_none_or(|column| !reference.headers.contains(&column.to_owned()))
                || source_match != reference_match
            {
                return Err(format!(
                    "Cột kiểm chứng \"{candidate}\" phải tồn tại với cùng một tên ở cả file gốc và file đối chiếu."
                ));
            }
            let column = source_match.expect("checked above");
            if column != plan.key && !resolved.contains(&column) {
                resolved.push(column);
            }
        }
        if resolved.is_empty() {
            return Err("Không còn cột nào để kiểm chứng ngoài cột khóa.".to_owned());
        }
        plan.selected_columns = resolved.join(", ");
        plan.value.clear();
        plan.ref_value.clear();
    }
    Ok(ValidatedPlan::Ready(plan))
}

fn clarify(
    key: impl Into<String>,
    value: impl Into<String>,
    ref_key: impl Into<String>,
    ref_value: impl Into<String>,
    message: impl Into<String>,
) -> Plan {
    Plan {
        action: "clarify".to_owned(),
        key: key.into(),
        value: value.into(),
        ref_key: ref_key.into(),
        ref_value: ref_value.into(),
        message: message.into(),
        ..Plan::default()
    }
}

fn split_columns(input: &str) -> Vec<&str> {
    input
        .split([',', ';', '\n'])
        .map(str::trim)
        .filter(|column| !column.is_empty())
        .collect()
}

fn strip_accents(input: &str) -> String {
    input
        .nfd()
        .filter(|character| unicode_normalization::char::canonical_combining_class(*character) == 0)
        .map(|character| match character {
            'đ' => 'd',
            'Đ' => 'D',
            other => other,
        })
        .collect::<String>()
        .nfc()
        .collect()
}

fn clean_column_key(input: &str) -> String {
    let mut output = String::new();
    let mut last_space = true;
    for character in strip_accents(input).chars() {
        if character.is_whitespace() || matches!(character, '_' | '.' | '-') {
            if !last_space {
                output.push(' ');
            }
            last_space = true;
        } else {
            output.extend(character.to_lowercase());
            last_space = false;
        }
    }
    output.trim().to_owned()
}

fn fuzzy_match_column(candidate: &str, columns: &[String]) -> Option<String> {
    if candidate.is_empty() || columns.iter().any(|column| column == candidate) {
        return Some(candidate.to_owned());
    }
    let lower = candidate.trim().to_lowercase();
    if let Some(column) = columns
        .iter()
        .find(|column| column.trim().to_lowercase() == lower)
    {
        return Some(column.clone());
    }
    let clean = clean_column_key(candidate);
    if let Some(column) = columns.iter().find(|column| {
        let key = clean_column_key(column);
        key == clean || key.replace(' ', "") == clean.replace(' ', "")
    }) {
        return Some(column.clone());
    }
    if let Some(column) = synonym_match(candidate, columns) {
        return Some(column);
    }
    if let Some(column) = columns
        .iter()
        .find(|column| lower.chars().count() >= 2 && column.to_lowercase().contains(&lower))
    {
        return Some(column.clone());
    }
    if let Some(column) = columns.iter().find(|column| {
        let col = column.trim().to_lowercase();
        let col_len = col.chars().count();
        let candidate_len = lower.chars().count();
        col_len >= 3 && lower.contains(&col) && col_len * 2 >= candidate_len
    }) {
        return Some(column.clone());
    }
    let mut best: Option<(&String, f64)> = None;
    for column in columns {
        let ratio = sequence_ratio(candidate, column);
        if ratio >= 0.5 && best.is_none_or(|(_, best_ratio)| ratio > best_ratio) {
            best = Some((column, ratio));
        }
    }
    best.map(|(column, _)| column.clone())
}

fn synonym_match(candidate: &str, columns: &[String]) -> Option<String> {
    const GROUPS: &[&[&str]] = &[
        &[
            "mã",
            "ma",
            "mssv",
            "mã sinh viên",
            "ma sinh vien",
            "mã sv",
            "ma sv",
            "masv",
            "mã số",
            "ma so",
            "mã học sinh",
            "ma hoc sinh",
            "mã hs",
            "ma hs",
            "mã học viên",
            "mã hv",
            "mã hồ sơ",
            "ma ho so",
            "mã định danh",
            "sbd",
            "số báo danh",
            "so bao danh",
            "id",
        ],
        &[
            "stt",
            "số thứ tự",
            "so thu tu",
            "thứ tự",
            "thu tu",
            "seq",
            "no",
        ],
        &[
            "họ tên",
            "ho ten",
            "họ và tên",
            "ho va ten",
            "tên",
            "ten",
            "tên sinh viên",
            "ten sinh vien",
            "họ và chữ lót",
            "tên học sinh",
            "họ tên sv",
            "họ và tên đệm",
        ],
        &[
            "quê quán",
            "que quan",
            "nơi sinh",
            "noi sinh",
            "quê",
            "que",
            "tỉnh",
            "tinh",
            "thành phố",
            "thanh pho",
            "tỉnh/tp",
            "địa chỉ",
            "dia chi",
            "hộ khẩu",
            "tỉnh thành",
            "nguyên quán",
        ],
        &[
            "học phí",
            "hoc phi",
            "tiền",
            "tien",
            "số tiền",
            "so tien",
            "tiền học",
            "tien hoc",
            "lệ phí",
            "le phi",
            "số tiền phải nộp",
            "tiền nộp",
            "kinh phí",
            "kinh phi",
            "thành tiền",
            "thanh tien",
            "chi phí",
            "chi phi",
            "thu học phí",
            "tổng tiền",
        ],
        &[
            "khoa",
            "viện",
            "phòng ban",
            "ban",
            "đơn vị",
            "bộ môn",
            "trường",
        ],
        &["ngành", "chuyên ngành", "ngành học", "chương trình đào tạo"],
        &[
            "lớp",
            "lop",
            "lớp học",
            "lop hoc",
            "lớp sinh hoạt",
            "lớp học phần",
            "khóa học",
            "nhóm",
            "nhom",
            "tổ",
            "to",
            "chi đoàn",
        ],
        &[
            "điểm",
            "diem",
            "điểm thi",
            "diem thi",
            "điểm số",
            "diem so",
            "kết quả",
            "ket qua",
            "điểm tb",
            "diem tb",
            "điểm trung bình",
            "diem trung binh",
            "gpa",
            "điểm rèn luyện",
            "điểm tích lũy",
        ],
        &[
            "ngày sinh",
            "ngay sinh",
            "năm sinh",
            "nam sinh",
            "ngày tháng năm sinh",
            "sinh nhật",
            "ngày",
            "dob",
            "birthdate",
        ],
        &[
            "ghi chú",
            "ghi chu",
            "nhận xét",
            "nhan xet",
            "trạng thái",
            "trang thai",
            "đánh giá",
            "danh gia",
            "chú thích",
            "chu thich",
            "lưu ý",
            "luu y",
        ],
        &[
            "sđt",
            "sdt",
            "số điện thoại",
            "so dien thoai",
            "điện thoại",
            "dien thoai",
            "phone",
            "tel",
            "di động",
        ],
        &["email", "thư điện tử", "hòm thư", "mail", "email sv"],
        &[
            "giới tính",
            "gioi tinh",
            "phái",
            "phai",
            "nam/nữ",
            "gender",
            "sex",
        ],
    ];
    let lower = candidate.trim().to_lowercase();
    let clean = clean_column_key(candidate);
    for group in GROUPS {
        if group.contains(&lower.as_str()) || group.contains(&clean.as_str()) {
            if let Some(column) = columns.iter().find(|column| {
                let column_lower = column.trim().to_lowercase();
                group.contains(&column_lower.as_str())
                    || group.contains(&clean_column_key(column).as_str())
            }) {
                return Some(column.clone());
            }
        }
    }
    for group in GROUPS {
        let candidate_matches = group.iter().any(|term| {
            term.chars().count() >= 3 && contains_word(&lower, term)
                || term.chars().count() >= 3 && contains_word(&clean, term)
        });
        if candidate_matches {
            if let Some(column) = columns.iter().find(|column| {
                let col_lower = column.trim().to_lowercase();
                let col_clean = clean_column_key(column);
                group.iter().any(|term| {
                    term.chars().count() >= 3
                        && (contains_word(&col_lower, term) || contains_word(&col_clean, term))
                })
            }) {
                return Some(column.clone());
            }
        }
    }
    None
}

fn contains_word(text: &str, term: &str) -> bool {
    text.match_indices(term).any(|(start, matched)| {
        let left_boundary = text[..start]
            .chars()
            .next_back()
            .is_none_or(|character| !character.is_alphanumeric() && character != '_');
        let end = start + matched.len();
        let right_boundary = text[end..]
            .chars()
            .next()
            .is_none_or(|character| !character.is_alphanumeric() && character != '_');
        left_boundary && right_boundary
    })
}

fn sequence_ratio(left: &str, right: &str) -> f64 {
    fn longest(a: &[char], b: &[char]) -> (usize, usize, usize) {
        let mut previous = vec![0; b.len() + 1];
        let mut best = (0, 0, 0);
        for (i, ca) in a.iter().enumerate() {
            let mut current = vec![0; b.len() + 1];
            for (j, cb) in b.iter().enumerate() {
                if ca == cb {
                    current[j + 1] = previous[j] + 1;
                    if current[j + 1] > best.2 {
                        best = (
                            i + 1 - current[j + 1],
                            j + 1 - current[j + 1],
                            current[j + 1],
                        );
                    }
                }
            }
            previous = current;
        }
        best
    }
    fn matches(a: &[char], b: &[char]) -> usize {
        let (i, j, size) = longest(a, b);
        if size == 0 {
            return 0;
        }
        size + matches(&a[..i], &b[..j]) + matches(&a[i + size..], &b[j + size..])
    }
    let a: Vec<char> = left.chars().collect();
    let b: Vec<char> = right.chars().collect();
    if a.is_empty() && b.is_empty() {
        1.0
    } else {
        2.0 * matches(&a, &b) as f64 / (a.len() + b.len()) as f64
    }
}

/// Match Python's SHA-256 contract over compact UTF-8 JSON.
/// `serde_json::Value` objects use sorted keys by default, like Python's
/// `json.dumps(..., sort_keys=True)`.
pub fn json_sha256(value: &Value) -> Result<String, String> {
    let bytes = serde_json::to_vec(value).map_err(|error| error.to_string())?;
    Ok(hex(&Sha256::digest(bytes)))
}

/// Serialize JSON like Python's `json.dumps(ensure_ascii=False, sort_keys=True)`
/// and hash it for preview approval contracts.
pub fn python_json_sha256(value: &Value) -> Result<String, String> {
    let mut encoded = String::new();
    write_python_json(value, &mut encoded)?;
    Ok(hex(&Sha256::digest(encoded.as_bytes())))
}

fn write_python_json(value: &Value, output: &mut String) -> Result<(), String> {
    match value {
        Value::Null => output.push_str("null"),
        Value::Bool(value) => output.push_str(if *value { "true" } else { "false" }),
        Value::Number(value) => {
            if value.is_f64() {
                output.push_str(&python_float(value.as_f64().ok_or("invalid JSON float")?));
            } else {
                output.push_str(&value.to_string());
            }
        }
        Value::String(value) => {
            output.push_str(&serde_json::to_string(value).map_err(|error| error.to_string())?)
        }
        Value::Array(values) => {
            output.push('[');
            for (index, value) in values.iter().enumerate() {
                if index > 0 {
                    output.push_str(", ");
                }
                write_python_json(value, output)?;
            }
            output.push(']');
        }
        Value::Object(values) => {
            output.push('{');
            for (index, (key, value)) in values.iter().enumerate() {
                if index > 0 {
                    output.push_str(", ");
                }
                output.push_str(&serde_json::to_string(key).map_err(|error| error.to_string())?);
                output.push_str(": ");
                write_python_json(value, output)?;
            }
            output.push('}');
        }
    }
    Ok(())
}

fn python_float(value: f64) -> String {
    if !value.is_finite() {
        return "NaN".to_owned();
    }
    let raw = value.to_string();
    if value == 0.0 {
        return if value.is_sign_negative() {
            "-0.0"
        } else {
            "0.0"
        }
        .to_owned();
    }
    let (negative, positive) = raw
        .strip_prefix('-')
        .map_or((false, raw.as_str()), |value| (true, value));
    let (mantissa, raw_exponent) = positive
        .split_once(['e', 'E'])
        .map_or((positive, 0i32), |(base, exponent)| {
            (base, exponent.parse().unwrap_or(0))
        });
    let decimal_at = mantissa.find('.').unwrap_or(mantissa.len()) as i32;
    let mut digits: String = mantissa
        .chars()
        .filter(|character| *character != '.')
        .collect();
    let leading = digits.bytes().take_while(|byte| *byte == b'0').count();
    digits.drain(..leading);
    let mut exponent = raw_exponent + decimal_at - leading as i32 - 1;
    while digits.len() > 1 && digits.ends_with('0') {
        digits.pop();
    }
    let mut result = String::new();
    if negative {
        result.push('-');
    }
    if exponent < -4 || exponent >= 16 {
        result.push(digits.as_bytes()[0] as char);
        if digits.len() > 1 {
            result.push('.');
            result.push_str(&digits[1..]);
        }
        result.push('e');
        if exponent >= 0 {
            result.push('+');
        }
        let exponent_string = exponent.to_string();
        if exponent < 0 && exponent_string.len() == 2 {
            result.push_str("-0");
            result.push_str(&exponent_string[1..]);
        } else if exponent >= 0 && exponent_string.len() == 1 {
            result.push('0');
            result.push_str(&exponent_string);
        } else {
            result.push_str(&exponent_string);
        }
        return result;
    }
    exponent += 1;
    if exponent <= 0 {
        result.push_str("0.");
        result.push_str(&"0".repeat((-exponent) as usize));
        result.push_str(&digits);
    } else if exponent as usize >= digits.len() {
        result.push_str(&digits);
        result.push_str(&"0".repeat(exponent as usize - digits.len()));
        result.push_str(".0");
    } else {
        let point = exponent as usize;
        result.push_str(&digits[..point]);
        result.push('.');
        result.push_str(&digits[point..]);
    }
    result
}

pub fn snapshot_digest(source: &Snapshot, reference: Option<&Snapshot>) -> Result<String, String> {
    fn selected(snapshot: Option<&Snapshot>) -> Value {
        snapshot.map_or(Value::Null, |snapshot| {
            json!({
                "headers": snapshot.headers,
                "data": snapshot.data,
                "metadata": snapshot.metadata,
            })
        })
    }
    python_json_sha256(&json!([selected(Some(source)), selected(reference)]))
}

pub fn approval_token(preview_without_token: &Value) -> Result<String, String> {
    python_json_sha256(preview_without_token)
}

pub fn require_approval(preview_without_token: &Value, submitted: &str) -> Result<(), String> {
    let expected = approval_token(preview_without_token)?;
    if submitted == expected {
        Ok(())
    } else {
        Err(
            "Thiếu chấp nhận hoặc bản xem trước đã đổi; cần kiểm tra kết quả dự kiến lại."
                .to_owned(),
        )
    }
}

pub fn run_verify(
    source: &Snapshot,
    reference: &Snapshot,
    plan: &Plan,
) -> Result<VerifyResult, String> {
    let key_col = source
        .headers
        .iter()
        .position(|header| header == &plan.key)
        .ok_or_else(|| "Cột khóa nguồn không tồn tại.".to_owned())?;
    let ref_key_col = reference
        .headers
        .iter()
        .position(|header| header == &plan.ref_key)
        .ok_or_else(|| "Cột khóa đối chiếu không tồn tại.".to_owned())?;
    let compare: Vec<&str> = plan
        .selected_columns
        .split(',')
        .map(str::trim)
        .filter(|column| !column.is_empty())
        .collect();
    let source_cols: Vec<usize> = compare
        .iter()
        .map(|column| {
            source
                .headers
                .iter()
                .position(|header| header == column)
                .ok_or_else(|| format!("Cột kiểm chứng \"{column}\" không tồn tại trong nguồn."))
        })
        .collect::<Result<_, _>>()?;
    let reference_cols: Vec<usize> = compare
        .iter()
        .map(|column| {
            reference
                .headers
                .iter()
                .position(|header| header == column)
                .ok_or_else(|| {
                    format!("Cột kiểm chứng \"{column}\" không tồn tại trong file đối chiếu.")
                })
        })
        .collect::<Result<_, _>>()?;

    let source_keys: Vec<String> = source
        .data
        .iter()
        .enumerate()
        .map(|(row_index, row)| {
            normalize_key(
                row.get(key_col).unwrap_or(&Value::Null),
                &format_at(source, row_index, key_col),
                plan.allow_dates,
            )
        })
        .collect::<Result<_, _>>()?;
    let reference_keys: Vec<String> = reference
        .data
        .iter()
        .enumerate()
        .map(|(row_index, row)| {
            normalize_key(
                row.get(ref_key_col).unwrap_or(&Value::Null),
                &format_at(reference, row_index, ref_key_col),
                plan.allow_dates,
            )
        })
        .collect::<Result<_, _>>()?;

    let mut ref_index = HashMap::new();
    let mut ref_order = Vec::new();
    let mut duplicate_keys = HashSet::new();
    for (row_index, key) in reference_keys.iter().enumerate() {
        if key.is_empty() {
            continue;
        }
        if ref_index.contains_key(key.as_str()) {
            duplicate_keys.insert(key.as_str());
        } else {
            ref_index.insert(key.as_str(), row_index);
            ref_order.push(key.as_str());
        }
    }

    let mut result = VerifyResult::default();
    result.summary.action = "verify".to_owned();
    result.summary.source_rows = source.data.len();
    result.summary.reference_rows = reference.data.len();
    result.summary.compared_columns = compare.len();
    let mut used_ref = HashSet::new();

    for (row_index, row) in source.data.iter().enumerate() {
        let excel_row = source.header_row + 1 + row_index;
        let key = &source_keys[row_index];
        let display_key = display_value(row.get(key_col).unwrap_or(&Value::Null));
        if key.is_empty() {
            result.summary.blank_key_rows += 1;
            result.issues.push(VerifyIssue {
                row: excel_row,
                key: display_key,
                column: String::new(),
                source_value: String::new(),
                reference_value: String::new(),
                status: "Khóa trống".to_owned(),
            });
            continue;
        }
        if duplicate_keys.contains(key.as_str()) {
            result.summary.duplicate_ref_rows += 1;
            used_ref.insert(key.as_str());
            result.issues.push(VerifyIssue {
                row: excel_row,
                key: display_key,
                column: String::new(),
                source_value: String::new(),
                reference_value: String::new(),
                status: "Khóa trùng trong file đối chiếu".to_owned(),
            });
            continue;
        }
        let Some(&reference_row) = ref_index.get(key.as_str()) else {
            result.summary.missing_rows += 1;
            result.issues.push(VerifyIssue {
                row: excel_row,
                key: display_key,
                column: String::new(),
                source_value: String::new(),
                reference_value: String::new(),
                status: "Không có trong file đối chiếu".to_owned(),
            });
            continue;
        };
        used_ref.insert(key.as_str());
        let mut row_mismatch = false;
        for ((column, &source_col), &reference_col) in
            compare.iter().zip(&source_cols).zip(&reference_cols)
        {
            result.summary.cells_compared += 1;
            let source_value = row.get(source_col).unwrap_or(&Value::Null);
            let reference_value = reference.data[reference_row]
                .get(reference_col)
                .unwrap_or(&Value::Null);
            if !verify_cell_equal(
                source,
                row_index,
                source_col,
                source_value,
                reference,
                reference_row,
                reference_col,
                reference_value,
                plan.allow_dates,
            ) {
                result.summary.cells_mismatch += 1;
                row_mismatch = true;
                result.issues.push(VerifyIssue {
                    row: excel_row,
                    key: display_key.clone(),
                    column: (*column).to_owned(),
                    source_value: display_value(source_value),
                    reference_value: display_value(reference_value),
                    status: "Lệch".to_owned(),
                });
            }
        }
        if row_mismatch {
            result.summary.mismatch_rows += 1;
        } else {
            result.summary.matched_rows += 1;
        }
    }

    result.extra_ref_keys = ref_order
        .into_iter()
        .filter(|key| !used_ref.contains(key))
        .map(str::to_owned)
        .collect();
    result.summary.extra_ref_rows = result.extra_ref_keys.len();
    result.summary.reference_duplicate_keys = duplicate_keys.len();
    Ok(result)
}

fn verify_cell_equal(
    source: &Snapshot,
    source_row: usize,
    source_col: usize,
    source_value: &Value,
    reference: &Snapshot,
    reference_row: usize,
    reference_col: usize,
    reference_value: &Value,
    allow_dates: bool,
) -> bool {
    let source_blank = source_value.is_null() || source_value.as_str() == Some("");
    let reference_blank = reference_value.is_null() || reference_value.as_str() == Some("");
    if source_blank || reference_blank {
        return source_blank && reference_blank;
    }

    if verify_norm(
        source_value,
        &format_at(source, source_row, source_col),
        allow_dates,
    ) == verify_norm(
        reference_value,
        &format_at(reference, reference_row, reference_col),
        allow_dates,
    ) {
        return true;
    }
    match (
        parse_lenient_number(source_value, false, true),
        parse_lenient_number(reference_value, false, true),
    ) {
        (Ok(left), Ok(right)) => left == right,
        _ => false,
    }
}

fn verify_norm(value: &Value, format_code: &str, allow_dates: bool) -> String {
    normalize_key(value, format_code, allow_dates)
        .unwrap_or_else(|_| normalize_text(&display_value(value)))
}

fn display_value(value: &Value) -> String {
    match value {
        Value::Null => String::new(),
        Value::String(text) => text.clone(),
        Value::Bool(true) => "True".to_owned(),
        Value::Bool(false) => "False".to_owned(),
        Value::Number(number) => number.to_string(),
        _ => value.to_string(),
    }
}

pub fn format_at(snapshot: &Snapshot, data_row: usize, col: usize) -> String {
    let address = format!(
        "{}{}",
        column_name(col + 1 + snapshot.column_offset),
        snapshot.header_row + data_row + 1
    );
    snapshot
        .metadata
        .get("sheets")
        .and_then(|sheets| sheets.get(&snapshot.sheet))
        .and_then(|sheet| sheet.get("formats"))
        .and_then(|formats| formats.get(&address))
        .and_then(Value::as_str)
        .unwrap_or("General")
        .to_owned()
}

fn column_name(mut index: usize) -> String {
    let mut output = Vec::new();
    while index > 0 {
        index -= 1;
        output.push((b'A' + (index % 26) as u8) as char);
        index /= 26;
    }
    output.iter().rev().collect()
}

pub fn normalize_key(
    value: &Value,
    format_code: &str,
    allow_dates: bool,
) -> Result<String, String> {
    if value.is_null() || value.as_str() == Some("") {
        return Ok(String::new());
    }
    if value.is_boolean() {
        return Err("Không dùng giá trị TRUE/FALSE làm mã đối chiếu.".to_owned());
    }

    if let Some(number) = value.as_number() {
        let raw = number.to_string();
        let decimal =
            Decimal::from_str(&raw).map_err(|_| "Khóa có số không hữu hạn.".to_owned())?;
        if format_code.chars().all(|character| character == '0') && !format_code.is_empty() {
            if decimal.fract().is_zero() {
                let integer = decimal
                    .to_i128()
                    .ok_or_else(|| "Khóa số vượt giới hạn.".to_owned())?;
                let negative = integer < 0;
                let digits = integer.unsigned_abs().to_string();
                let padded = format!(
                    "{}{}",
                    "0".repeat(format_code.len().saturating_sub(digits.len())),
                    digits
                );
                return Ok(if negative {
                    format!("-{padded}")
                } else {
                    padded
                });
            }
        }

        let stripped = strip_excel_format_literals(format_code);
        if stripped
            .chars()
            .any(|character| "dyh".contains(character.to_ascii_lowercase()))
        {
            if !allow_dates {
                return Err("Khóa có định dạng ngày/giờ. V1 yêu cầu chuyển mã ngày thành chuỗi theo quy tắc rõ ràng.".to_owned());
            }
            let days = decimal
                .trunc()
                .to_i64()
                .ok_or_else(|| "Ngày Excel vượt giới hạn.".to_owned())?;
            let base = NaiveDate::from_ymd_opt(1899, 12, 30).expect("constant date");
            return Ok((base + Duration::days(days)).format("%Y-%m-%d").to_string());
        }
        let normalized_number = if decimal.fract().is_zero() {
            decimal.trunc().to_string()
        } else {
            raw
        };
        return Ok(normalize_text(&normalized_number));
    }

    let text = value.as_str().unwrap_or_default();
    if allow_dates {
        if let Some(date) = parse_date(text) {
            return Ok(date.format("%Y-%m-%d").to_string());
        }
    }
    Ok(normalize_text(text))
}

fn normalize_text(input: &str) -> String {
    let cleaned: String = input
        .replace('\u{00a0}', " ")
        .chars()
        .filter(|character| {
            !matches!(
                *character,
                '\u{200b}' | '\u{200c}' | '\u{200d}' | '\u{feff}' | '\u{200e}' | '\u{200f}'
            )
        })
        .collect::<String>()
        .nfc()
        .collect();
    default_case_fold_str(cleaned.trim())
}

fn strip_excel_format_literals(format_code: &str) -> String {
    let mut output = String::with_capacity(format_code.len());
    let mut quoted = false;
    let mut bracketed = false;
    for character in format_code.chars() {
        if character == '"' && !bracketed {
            quoted = !quoted;
        } else if character == '[' && !quoted {
            bracketed = true;
        } else if character == ']' && !quoted {
            bracketed = false;
        } else if !quoted && !bracketed {
            output.push(character.to_ascii_lowercase());
        }
    }
    output
}

fn parse_date(input: &str) -> Option<NaiveDate> {
    let pieces: Vec<&str> = input.trim().split(['/', '.', '-']).collect();
    if pieces.len() != 3
        || pieces
            .iter()
            .any(|part| part.is_empty() || !part.chars().all(char::is_numeric))
    {
        return None;
    }
    if pieces[0].len() == 4 {
        NaiveDate::from_ymd_opt(
            pieces[0].parse().ok()?,
            pieces[1].parse().ok()?,
            pieces[2].parse().ok()?,
        )
    } else if pieces[2].len() == 4 {
        NaiveDate::from_ymd_opt(
            pieces[2].parse().ok()?,
            pieces[1].parse().ok()?,
            pieces[0].parse().ok()?,
        )
    } else {
        None
    }
}

pub fn parse_lenient_number(
    value: &Value,
    allow_blank_zero: bool,
    dot_thousands: bool,
) -> Result<Decimal, String> {
    if value.is_null() || value.as_str() == Some("") {
        return if allow_blank_zero {
            Ok(Decimal::ZERO)
        } else {
            Err("Cột tổng hợp có ô trống.".to_owned())
        };
    }
    if value.is_boolean() {
        return Err("Không nhận giá trị TRUE/FALSE.".to_owned());
    }

    let raw = value
        .as_number()
        .map(ToString::to_string)
        .or_else(|| value.as_str().map(str::to_owned))
        .ok_or_else(|| "Giá trị không phải số hợp lệ.".to_owned())?;
    let mut cleaned: String = raw
        .trim()
        .chars()
        .filter(|character| {
            !character.is_whitespace()
                && !matches!(
                    *character,
                    'đ' | 'Đ' | 'V' | 'N' | 'D' | 'v' | 'n' | 'd' | '$' | '€' | '¥'
                )
        })
        .collect();
    if cleaned.is_empty() {
        return if allow_blank_zero {
            Ok(Decimal::ZERO)
        } else {
            Err("Số rỗng sau khi làm sạch.".to_owned())
        };
    }

    let negative = if cleaned.starts_with('(') && cleaned.ends_with(')') {
        cleaned = cleaned[1..cleaned.len() - 1].trim().to_owned();
        true
    } else if let Some(value) = cleaned.strip_suffix('-') {
        cleaned = value.trim().to_owned();
        true
    } else if let Some(value) = cleaned.strip_prefix('-') {
        cleaned = value.trim().to_owned();
        true
    } else if let Some(value) = cleaned.strip_prefix('+') {
        cleaned = value.trim().to_owned();
        false
    } else {
        false
    };
    if cleaned
        .chars()
        .any(|character| matches!(character, '-' | '+' | '(' | ')'))
    {
        return Err(format!("Dấu số không hợp lệ trong \"{raw}\"."));
    }

    if cleaned.contains('.') && cleaned.contains(',') {
        if cleaned.rfind(',') > cleaned.rfind('.') {
            let (integer, fraction) = cleaned.rsplit_once(',').expect("comma checked");
            let groups: Vec<&str> = integer.split('.').collect();
            if groups.len() > 1 && groups.iter().skip(1).any(|group| group.len() != 3) {
                return Err(format!("Định dạng số không hợp lệ: \"{raw}\"."));
            }
            cleaned = format!("{}.{fraction}", integer.replace('.', ""));
        } else {
            let (integer, fraction) = cleaned.rsplit_once('.').expect("dot checked");
            let groups: Vec<&str> = integer.split(',').collect();
            if groups.len() > 1 && groups.iter().skip(1).any(|group| group.len() != 3) {
                return Err(format!("Định dạng số không hợp lệ: \"{raw}\"."));
            }
            cleaned = format!("{}.{fraction}", integer.replace(',', ""));
        }
    } else if cleaned.contains(',') {
        let parts: Vec<&str> = cleaned.split(',').collect();
        if parts.len() == 2 && parts[1].len() <= 2 {
            cleaned = cleaned.replace(',', ".");
        } else {
            if parts.iter().skip(1).any(|part| part.len() != 3) {
                return Err(format!("Định dạng dấu phẩy không hợp lệ: \"{raw}\"."));
            }
            cleaned = cleaned.replace(',', "");
        }
    } else if cleaned.contains('.') {
        let parts: Vec<&str> = cleaned.split('.').collect();
        if parts.len() > 2 {
            if parts.iter().skip(1).any(|part| part.len() != 3) {
                return Err(format!("Định dạng dấu chấm không hợp lệ: \"{raw}\"."));
            }
            cleaned = cleaned.replace('.', "");
        } else if dot_thousands && parts[1].len() == 3 && parts[0] != "" && parts[0] != "0" {
            cleaned = format!("{}{}", parts[0], parts[1]);
        }
    }

    let mut result = Decimal::from_str(&cleaned)
        .map_err(|_| format!("Không thể chuyển đổi giá trị \"{raw}\" sang số."))?;
    if negative {
        result = -result;
    }
    if result.abs() > Decimal::from_str("1e14").expect("constant decimal") {
        return Err("Số vượt giới hạn 10^14.".to_owned());
    }
    Ok(result)
}

pub fn parse_strict_number(value: &Value) -> Result<Decimal, String> {
    if value.is_null() || value.as_str() == Some("") || value.is_boolean() {
        return Err("Cột tổng hợp có ô trống/TRUE/FALSE; v1 không tự đổi thành 0.".to_owned());
    }
    let raw = value
        .as_number()
        .map(ToString::to_string)
        .or_else(|| value.as_str().map(str::to_owned))
        .ok_or_else(|| "Giá trị không phải số hợp lệ.".to_owned())?;
    let trimmed = raw.trim();
    let valid = {
        let unsigned = trimmed.trim_start_matches(['+', '-']);
        let mut parts = unsigned.split('.');
        let integer = parts.next().unwrap_or_default();
        let fraction = parts.next();
        !integer.is_empty()
            && integer.chars().all(|ch| ch.is_ascii_digit())
            && fraction
                .is_none_or(|part| !part.is_empty() && part.chars().all(|ch| ch.is_ascii_digit()))
            && parts.next().is_none()
    };
    if !valid {
        return Err("Số dạng chuỗi không rõ định dạng. Chỉ nhận số Excel hoặc chuỗi số dùng dấu chấm thập phân, không phân nhóm nghìn.".to_owned());
    }
    let result =
        Decimal::from_str(trimmed).map_err(|_| "Giá trị không phải số hợp lệ.".to_owned())?;
    let significant = result
        .normalize()
        .mantissa()
        .unsigned_abs()
        .to_string()
        .len();
    if result.abs() > Decimal::from_str("1e14").expect("constant decimal") || significant > 15 {
        return Err("Giá trị không hữu hạn hoặc vượt 10^14 của v1.".to_owned());
    }
    Ok(result)
}

fn hex(bytes: &[u8]) -> String {
    const DIGITS: &[u8; 16] = b"0123456789abcdef";
    let mut output = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        output.push(DIGITS[(byte >> 4) as usize] as char);
        output.push(DIGITS[(byte & 0x0f) as usize] as char);
    }
    output
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn key_normalization_matches_vietnamese_contract() {
        assert_eq!(
            normalize_key(&json!("  Nguyễn Văn A\u{200b} "), "General", false).unwrap(),
            "nguyễn văn a"
        );
        assert_eq!(normalize_key(&json!(123), "00000", false).unwrap(), "00123");
        assert_eq!(normalize_key(&json!(123), "General", false).unwrap(), "123");
        assert!(normalize_key(&json!(true), "General", false).is_err());
        assert!(normalize_key(&json!(123), "dd/mm/yyyy", false).is_err());
    }

    #[test]
    fn vietnamese_numeric_parsing_keeps_decimal_and_grouping_rules() {
        assert_eq!(
            parse_lenient_number(&json!("500.000"), true, true).unwrap(),
            Decimal::from(500_000)
        );
        assert_eq!(
            parse_lenient_number(&json!("0.500"), true, true).unwrap(),
            Decimal::new(500, 3)
        );
        assert_eq!(
            parse_lenient_number(&json!("1.234,5"), true, true).unwrap(),
            Decimal::new(12345, 1)
        );
        assert_eq!(
            parse_lenient_number(&json!("(1.234)"), true, true).unwrap(),
            Decimal::from(-1234)
        );
        assert!(parse_lenient_number(&json!("1,23,4"), true, true).is_err());
        assert_eq!(
            parse_strict_number(&json!("123.45")).unwrap(),
            Decimal::new(12345, 2)
        );
        assert!(parse_strict_number(&json!("1,234")).is_err());
    }

    #[test]
    fn json_digest_is_lower_hex_sha256_of_compact_unicode_json() {
        assert_eq!(
            json_sha256(&json!({"b": 2, "a": "á"})).unwrap(),
            "3175300556c94028e0a85ea7a35d46eea0093fe6cf25c6bd0e55dda7f52dde65"
        );
    }

    #[test]
    fn python_approval_serialization_matches_python_golden_vectors() {
        let vectors: Vec<Value> =
            serde_json::from_str(include_str!("../tests/fixtures/python_json_golden.json"))
                .unwrap();
        for vector in vectors {
            let value = &vector["value"];
            let mut encoded = String::new();
            write_python_json(value, &mut encoded).unwrap();
            assert_eq!(encoded, vector["encoded"].as_str().unwrap());
            assert_eq!(python_json_sha256(value).unwrap(), vector["sha256"]);
            assert_eq!(approval_token(value).unwrap(), vector["sha256"]);
        }
    }

    #[test]
    fn approval_rejects_wrong_or_mutated_preview() {
        let mut preview = json!({
            "plan": {"action":"verify", "key":"Mã SV"},
            "source": {"hash":"source-hash"},
            "stats": {"matched_rows":1},
        });
        let accepted = approval_token(&preview).unwrap();
        assert!(require_approval(&preview, &accepted).is_ok());
        assert!(require_approval(&preview, "wrong-token").is_err());
        preview["stats"]["matched_rows"] = json!(2);
        assert!(require_approval(&preview, &accepted).is_err());
    }

    #[test]
    fn snapshot_digest_matches_python_selected_snapshot_contract() {
        let golden: Value = serde_json::from_str(include_str!(
            "../tests/fixtures/snapshot_digest_golden.json"
        ))
        .unwrap();
        let make_snapshot = |value: &Value, path: &str, sheet: &str| Snapshot {
            path: path.to_owned(),
            sheet: sheet.to_owned(),
            hash: "not-in-snapshot-digest".to_owned(),
            header_row: 1,
            column_offset: 0,
            headers: serde_json::from_value(value["headers"].clone()).unwrap(),
            data: serde_json::from_value(value["data"].clone()).unwrap(),
            metadata: value["metadata"].clone(),
        };
        let source = make_snapshot(&golden["source"], "source.csv", "Data");
        let reference = make_snapshot(&golden["reference"], "reference.csv", "Ref");
        assert_eq!(
            snapshot_digest(&source, Some(&reference)).unwrap(),
            golden["sha256"]
        );
        assert_ne!(
            snapshot_digest(&source, None).unwrap(),
            snapshot_digest(&source, Some(&reference)).unwrap()
        );
    }

    #[test]
    fn verify_matches_duplicate_blank_missing_and_numeric_rules() {
        let source = Snapshot {
            path: "source.csv".into(),
            sheet: "Goc".into(),
            hash: "h-src".into(),
            header_row: 1,
            column_offset: 0,
            headers: vec!["Mã SV".into(), "Họ tên".into(), "Điểm".into()],
            data: vec![
                vec![json!("SV01"), json!("Nguyễn Văn An"), json!(8)],
                vec![json!("SV02"), json!("Trần Thị Bình"), json!("500.000")],
                vec![json!("SV03"), json!("Lê Văn Cường"), json!(7)],
                vec![json!("SV04"), json!("Phạm Thị Dung"), json!(9)],
                vec![json!(""), json!("Không Khóa"), json!(5)],
                vec![json!("SV06"), json!("Đỗ Văn Em"), json!(6)],
            ],
            metadata: json!({"sheets":{"Goc":{"formats":{}}}}),
        };
        let reference = Snapshot {
            path: "reference.csv".into(),
            sheet: "DoiChieu".into(),
            hash: "h-ref".into(),
            header_row: 1,
            column_offset: 0,
            headers: vec!["Mã SV".into(), "Họ tên".into(), "Điểm".into()],
            data: vec![
                vec![json!("SV01"), json!("nguyễn văn an"), json!(8.0)],
                vec![json!("SV02"), json!("Trần Thị Bình"), json!(500000)],
                vec![json!("SV03"), json!("Lê Văn Cường"), json!(7.5)],
                vec![json!("SV06"), json!("Đỗ Văn Em"), json!(6)],
                vec![json!("SV06"), json!("Đỗ Văn Em (bản 2)"), json!(6)],
                vec![json!("SV99"), json!("Chỉ Có Ở Đối Chiếu"), json!(1)],
            ],
            metadata: json!({"sheets":{"DoiChieu":{"formats":{}}}}),
        };
        let plan = Plan {
            action: "verify".into(),
            key: "Mã SV".into(),
            ref_key: "Mã SV".into(),
            selected_columns: "Họ tên, Điểm".into(),
            ..Plan::default()
        };
        let result = run_verify(&source, &reference, &plan).unwrap();
        assert_eq!(result.summary.matched_rows, 2);
        assert_eq!(result.summary.mismatch_rows, 1);
        assert_eq!(result.summary.cells_mismatch, 1);
        assert_eq!(result.summary.missing_rows, 1);
        assert_eq!(result.summary.duplicate_ref_rows, 1);
        assert_eq!(result.summary.blank_key_rows, 1);
        assert_eq!(result.summary.extra_ref_rows, 1);
        assert_eq!(result.summary.reference_duplicate_keys, 1);
        assert_eq!(result.extra_ref_keys, vec!["sv99"]);
        let mismatch = result
            .issues
            .iter()
            .find(|issue| issue.status == "Lệch")
            .unwrap();
        assert_eq!(
            (
                mismatch.row,
                mismatch.column.as_str(),
                mismatch.source_value.as_str(),
                mismatch.reference_value.as_str()
            ),
            (4, "Điểm", "7", "7.5")
        );
    }

    #[test]
    fn validation_keeps_fuzzy_columns_and_action_rules() {
        let source = Snapshot {
            path: "source.csv".into(),
            sheet: "Goc".into(),
            hash: "h-src".into(),
            header_row: 1,
            column_offset: 0,
            headers: vec![
                "Mã SV".into(),
                "Họ và tên".into(),
                "Điểm TB".into(),
                "Lớp".into(),
            ],
            data: vec![],
            metadata: json!({"sheets":{"Goc":{"formats":{}}}}),
        };
        let reference = Snapshot {
            path: "reference.csv".into(),
            sheet: "DanhMuc".into(),
            hash: "h-ref".into(),
            header_row: 1,
            column_offset: 0,
            headers: vec![
                "Mã SV".into(),
                "Họ tên".into(),
                "Điểm TB".into(),
                "Lớp".into(),
            ],
            data: vec![],
            metadata: json!({"sheets":{"DanhMuc":{"formats":{}}}}),
        };
        let lookup = Plan {
            action: "lookup".into(),
            key: "Ma_SV".into(),
            ref_key: "MSSV".into(),
            ref_value: "Tên".into(),
            ..Plan::default()
        };
        let ValidatedPlan::Ready(lookup) =
            validate_plan(lookup, &source, Some(&reference), false).unwrap()
        else {
            panic!("lookup must validate")
        };
        assert_eq!(
            (
                lookup.key.as_str(),
                lookup.ref_key.as_str(),
                lookup.ref_value.as_str()
            ),
            ("Mã SV", "Mã SV", "Họ tên")
        );

        let summary = Plan {
            action: "summary".into(),
            key: "lop".into(),
            value: "diem tb".into(),
            agg: "avg".into(),
            ..Plan::default()
        };
        let ValidatedPlan::Ready(summary) = validate_plan(summary, &source, None, false).unwrap()
        else {
            panic!("summary must validate")
        };
        assert_eq!(
            (
                summary.key.as_str(),
                summary.value.as_str(),
                summary.agg.as_str()
            ),
            ("Lớp", "Điểm TB", "avg")
        );

        let filter = Plan {
            action: "filter".into(),
            key: "Mã SV".into(),
            selected_columns: "ho va ten; Điểm TB".into(),
            ..Plan::default()
        };
        let ValidatedPlan::Ready(filter) = validate_plan(filter, &source, None, false).unwrap()
        else {
            panic!("filter must validate")
        };
        assert_eq!(filter.selected_columns, "Họ và tên, Điểm TB");
        assert_eq!(filter.ref_key, filter.selected_columns);

        let verify = Plan {
            action: "verify".into(),
            key: "Mã SV".into(),
            ref_key: "MSSV".into(),
            selected_columns: "Điểm TB".into(),
            value: "ignored".into(),
            ref_value: "ignored".into(),
            ..Plan::default()
        };
        let ValidatedPlan::Ready(verify) =
            validate_plan(verify, &source, Some(&reference), false).unwrap()
        else {
            panic!("verify must validate")
        };
        assert_eq!(verify.selected_columns, "Điểm TB");
        assert!(verify.value.is_empty() && verify.ref_value.is_empty());

        let no_reference = Plan {
            action: "lookup".into(),
            key: "Mã SV".into(),
            ..Plan::default()
        };
        assert!(matches!(
            validate_plan(no_reference.clone(), &source, None, true).unwrap(),
            ValidatedPlan::Clarify(_)
        ));
        assert!(validate_plan(no_reference, &source, None, false).is_err());
        let invalid = Plan {
            action: "lookup".into(),
            key: "Mã SV".into(),
            agg: "median".into(),
            ..Plan::default()
        };
        assert!(validate_plan(invalid, &source, Some(&reference), false).is_ok());
        let invalid_agg = Plan {
            action: "summary".into(),
            key: "Mã SV".into(),
            value: "Điểm TB".into(),
            agg: "median".into(),
            ..Plan::default()
        };
        assert!(validate_plan(invalid_agg, &source, None, false).is_err());
    }

    #[test]
    fn sanitize_plan_matches_python_action_field_and_projection_rules() {
        let source = vec!["Lớp".to_owned(), "Họ tên".to_owned(), "Học phí".to_owned()];
        let reference = vec!["Mã SV".to_owned(), "Họ tên".to_owned()];

        let unknown = sanitize_plan(
            Plan {
                action: "delete_everything".into(),
                key: "X".into(),
                ..Plan::default()
            },
            &source,
            &[],
        );
        assert_eq!(unknown.action, "clarify");

        let summary = sanitize_plan(
            Plan {
                action: "summary".into(),
                key: "Lớp".into(),
                value: "hoc phi".into(),
                agg: "median".into(),
                ..Plan::default()
            },
            &source,
            &[],
        );
        assert_eq!(summary.value, "Học phí");
        assert_eq!(summary.agg, "sum");

        let lookup = sanitize_plan(
            Plan {
                action: "lookup".into(),
                ref_key: "ma sv".into(),
                ref_value: "ho ten".into(),
                ..Plan::default()
            },
            &source,
            &reference,
        );
        assert_eq!(lookup.ref_key, "Mã SV");
        assert_eq!(lookup.ref_value, "Họ tên");

        let filter = sanitize_plan(
            Plan {
                action: "filter".into(),
                key: "Lớp".into(),
                selected_columns: "ho ten; Lớp\nho ten".into(),
                ..Plan::default()
            },
            &source,
            &[],
        );
        assert_eq!(filter.selected_columns, "Họ tên, Lớp");
        assert_eq!(filter.ref_key, "Họ tên, Lớp");

        let verify = sanitize_plan(
            Plan {
                action: "verify".into(),
                selected_columns: "ho ten, Lớp".into(),
                ..Plan::default()
            },
            &source,
            &reference,
        );
        assert_eq!(verify.selected_columns, "Họ tên");
    }
}
