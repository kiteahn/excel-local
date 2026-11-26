use regex::Regex;
use serde::Serialize;
use serde_json::{Value, json};
use unicode_normalization::UnicodeNormalization;

use crate::domain::{Plan, Snapshot, format_at, validate_plan};

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct FormulaPatch {
    pub row: usize,
    pub col: usize,
    pub formula: String,
    pub expected: Value,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct FormatPatch {
    pub row: usize,
    pub col: usize,
    pub format: String,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct PreparedSheet {
    pub name: String,
    pub rows: Vec<Vec<Value>>,
    pub formulas: Vec<FormulaPatch>,
    pub formats: Vec<FormatPatch>,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct PreparedResult {
    pub sheets: Vec<PreparedSheet>,
    pub result_name: String,
    pub stats: Value,
}

/// Port the deterministic clean/filter actions without introducing a second
/// implementation of their row-selection and formatting rules.
pub fn prepare_clean_filter(
    source: &Snapshot,
    plan: &Plan,
    token: &str,
) -> Result<PreparedResult, String> {
    validate_plan(plan.clone(), source, None, false)?;
    if !matches!(plan.action.as_str(), "clean" | "filter") {
        return Err("Rust sheet preparation currently supports clean and filter.".to_owned());
    }
    if source.data.is_empty() {
        return Err("Nguồn không có dòng dữ liệu.".to_owned());
    }
    let key_col = source
        .headers
        .iter()
        .position(|header| header == &plan.key)
        .ok_or_else(|| format!("Cột \"{}\" không tồn tại trong nguồn.", plan.key))?;
    let (headers, rows, formats, action_stats, ordered_stats) = if plan.action == "clean" {
        let mut changed = 0usize;
        let rows: Vec<Vec<Value>> = source
            .data
            .iter()
            .map(|row| {
                let mut output = row.clone();
                if let Some(Value::String(value)) = row.get(key_col) {
                    let clean = clean_text(value);
                    if clean != *value {
                        changed += 1;
                    }
                    output[key_col] = Value::String(clean);
                }
                output
            })
            .collect();
        let formats = formats_for_rows(source, &rows, None)?;
        let action_stats = json!({"changed_cells": changed});
        let ordered_stats = vec![("changed_cells", json!(changed))];
        (
            source.headers.clone(),
            rows,
            formats,
            action_stats,
            ordered_stats,
        )
    } else {
        filter_rows(source, plan, key_col)?
    };
    let mut stats = json!({"action":plan.action,"source_rows":source.data.len()});
    if let Some(object) = stats.as_object_mut() {
        if let Some(action) = action_stats.as_object() {
            for (key, value) in action {
                object.insert(key.clone(), value.clone());
            }
        }
    }
    let mut audit_rows = vec![
        vec![json!("Hang_muc"), json!("Ket_qua")],
        vec![json!("Thao_tac"), json!(plan.action)],
        vec![json!("Sheet_nguon"), json!(source.sheet)],
        vec![json!("SHA256_nguon"), json!(source.hash)],
        vec![
            json!("Chinh_sach_khoa"),
            json!("NFC, bo khoang trang hai dau, khong phan biet hoa thuong; giu so 0 dau"),
        ],
        vec![json!("Cong_thuc_can_doi_soat"), json!(0)],
    ];
    audit_rows.push(vec![json!("action"), json!(plan.action)]);
    audit_rows.push(vec![
        json!("source_rows"),
        json!(source.data.len().to_string()),
    ]);
    audit_rows.extend(
        ordered_stats
            .into_iter()
            .filter(|(key, _)| *key != "source_rows")
            .map(|(key, value)| {
                vec![
                    json!(key),
                    json!(
                        value
                            .as_str()
                            .map(str::to_owned)
                            .unwrap_or_else(|| value.to_string())
                    ),
                ]
            }),
    );
    let result_name = format!("Ket_qua_{token}");
    let mut result_rows = Vec::with_capacity(rows.len() + 1);
    result_rows.push(headers.into_iter().map(Value::String).collect());
    result_rows.extend(rows);
    Ok(PreparedResult {
        sheets: vec![
            PreparedSheet {
                name: result_name.clone(),
                rows: result_rows,
                formulas: Vec::new(),
                formats,
            },
            PreparedSheet {
                name: format!("Kiem_tra_{token}"),
                rows: audit_rows,
                formulas: Vec::new(),
                formats: Vec::new(),
            },
        ],
        result_name,
        stats,
    })
}

fn filter_rows(
    source: &Snapshot,
    plan: &Plan,
    key_col: usize,
) -> Result<
    (
        Vec<String>,
        Vec<Vec<Value>>,
        Vec<FormatPatch>,
        Value,
        Vec<(&'static str, Value)>,
    ),
    String,
> {
    let criterion = plan.value.trim().to_owned();
    let numeric_condition = Regex::new(r"^([><!=]=?)\s*([0-9]+(?:[\.,][0-9]+)?)$")
        .unwrap()
        .captures(&criterion);
    let numeric_target = numeric_condition.as_ref().and_then(|captures| {
        captures
            .get(2)
            .and_then(|value| value.as_str().replace(',', ".").parse::<f64>().ok())
    });
    let nonempty = matches!(
        criterion.as_str(),
        "*" | "[khác rỗng]" | "khác rỗng" | "không trống" | "khac rong" | "khong trong"
    );
    let keywords: Vec<String> = criterion
        .split([',', ';', '\n', '/'])
        .map(str::trim)
        .filter(|keyword| !keyword.is_empty())
        .map(|keyword| keyword.nfc().collect::<String>().to_lowercase())
        .collect();
    let mut filtered = Vec::<(usize, Vec<Value>)>::new();
    for (index, row) in source.data.iter().enumerate() {
        let nonempty_cells: Vec<String> = row
            .iter()
            .filter(|value| !is_blank(value))
            .map(display_value)
            .map(|value| value.trim().to_owned())
            .filter(|value| !value.is_empty())
            .collect();
        if nonempty_cells.is_empty() {
            continue;
        }
        let signature = [
            "người lập biểu",
            "trưởng khoa",
            "hiệu trưởng",
            "giám đốc",
            "ngày ... tháng",
            "ngày   tháng",
        ];
        if nonempty_cells.len() <= 2
            && nonempty_cells.iter().any(|cell| {
                let lower = cell.to_lowercase();
                signature.iter().any(|marker| lower.contains(marker))
            })
        {
            continue;
        }
        let Some(raw) = row.get(key_col) else {
            continue;
        };
        let matched = if nonempty {
            if is_blank(raw) {
                false
            } else {
                let value = display_value(raw).trim().to_lowercase();
                !matches!(value.as_str(), "-" | "none" | "null" | "không" | "k")
            }
        } else if let (Some(captures), Some(target)) = (&numeric_condition, numeric_target) {
            let operator = captures.get(1).map_or("", |value| value.as_str());
            display_value(raw)
                .replace(',', ".")
                .parse::<f64>()
                .is_ok_and(|number| match operator {
                    ">" => number > target,
                    ">=" => number >= target,
                    "<" => number < target,
                    "<=" => number <= target,
                    "==" | "=" => number == target,
                    "!=" => number != target,
                    _ => false,
                })
        } else {
            let cell = display_value(raw)
                .trim()
                .to_lowercase()
                .nfc()
                .collect::<String>();
            keywords.iter().any(|keyword| cell.contains(keyword))
        };
        if matched {
            filtered.push((index, row[..row.len().min(source.headers.len())].to_vec()));
        }
    }
    let selected = if !plan.selected_columns.is_empty() {
        &plan.selected_columns
    } else {
        &plan.ref_key
    };
    let mut selected_columns = Vec::new();
    for column in selected
        .split([',', ';', '\n'])
        .map(str::trim)
        .filter(|column| !column.is_empty())
    {
        if source.headers.contains(&column.to_owned())
            && !selected_columns.iter().any(|name| name == column)
        {
            selected_columns.push(column.to_owned());
        }
    }
    let (headers, rows, formats) = if selected_columns.is_empty() {
        let formats = formats_for_rows(
            source,
            &filtered
                .iter()
                .map(|(_, row)| row.clone())
                .collect::<Vec<_>>(),
            Some(&filtered),
        )?;
        (
            source.headers.clone(),
            filtered.iter().map(|(_, row)| row.clone()).collect(),
            formats,
        )
    } else {
        let indexes: Vec<usize> = selected_columns
            .iter()
            .map(|column| {
                source
                    .headers
                    .iter()
                    .position(|header| header == column)
                    .unwrap()
            })
            .collect();
        let rows: Vec<Vec<Value>> = filtered
            .iter()
            .map(|(_, row)| {
                indexes
                    .iter()
                    .map(|index| row.get(*index).cloned().unwrap_or(Value::Null))
                    .collect()
            })
            .collect();
        let mut formats = Vec::new();
        for (output_row, (source_row, row)) in filtered.iter().enumerate() {
            for (output_col, source_col) in indexes.iter().enumerate() {
                if row.get(*source_col).is_some_and(is_number_value) {
                    let format = format_at(source, *source_row, *source_col);
                    if format != "General" {
                        formats.push(FormatPatch {
                            row: output_row + 2,
                            col: output_col + 1,
                            format,
                        });
                    }
                }
            }
        }
        (selected_columns, rows, formats)
    };
    let mut action_stats = json!({"filtered_rows":filtered.len(),"criteria":criterion,"source_rows":source.data.len()});
    let mut ordered = vec![
        ("filtered_rows", json!(filtered.len())),
        ("criteria", json!(criterion)),
        ("source_rows", json!(source.data.len())),
    ];
    if !selected.is_empty() {
        if let Some(object) = action_stats.as_object_mut() {
            object.insert("selected_columns".into(), json!(headers.len()));
        }
        ordered.push(("selected_columns", json!(headers.len())));
    }
    Ok((headers, rows, formats, action_stats, ordered))
}

fn formats_for_rows(
    source: &Snapshot,
    rows: &[Vec<Value>],
    original_rows: Option<&[(usize, Vec<Value>)]>,
) -> Result<Vec<FormatPatch>, String> {
    let mut formats = Vec::new();
    for (index, row) in rows.iter().enumerate() {
        let source_row = original_rows.map_or(index, |rows| rows[index].0);
        for (col, value) in row.iter().enumerate().take(source.headers.len()) {
            if is_number_value(value) {
                let format = format_at(source, source_row, col);
                if format != "General" {
                    formats.push(FormatPatch {
                        row: index + 2,
                        col: col + 1,
                        format,
                    });
                }
            }
        }
    }
    Ok(formats)
}

fn clean_text(value: &str) -> String {
    value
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
        .collect::<String>()
        .trim()
        .to_owned()
}

fn is_blank(value: &Value) -> bool {
    value.is_null() || value.as_str().is_some_and(|value| value.trim().is_empty())
}

fn display_value(value: &Value) -> String {
    match value {
        Value::Null => String::new(),
        Value::String(value) => value.clone(),
        Value::Bool(true) => "True".to_owned(),
        Value::Bool(false) => "False".to_owned(),
        _ => value.to_string(),
    }
}

fn is_number_value(value: &Value) -> bool {
    value.is_number() && !value.is_boolean()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn clean_and_filter_sheets_match_python_golden_templates() {
        let golden: Value =
            serde_json::from_str(include_str!("../tests/fixtures/prepare_simple_golden.json"))
                .unwrap();
        let source: Snapshot = serde_json::from_value(golden["source"].clone()).unwrap();
        for case in golden["cases"].as_array().unwrap() {
            let plan: Plan = serde_json::from_value(case["plan"].clone()).unwrap();
            let result = prepare_clean_filter(&source, &plan, "golden01").unwrap();
            assert_eq!(
                serde_json::to_value(result).unwrap(),
                case["expected"],
                "{}",
                plan.action
            );
        }
    }
}
