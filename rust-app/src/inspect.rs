use std::{collections::BTreeMap, fs, path::Path};

use serde_json::{Map, Value};
use sha2::{Digest, Sha256};

use crate::domain::Snapshot;

pub fn inspect_file(
    path: &Path,
    sheet: Option<&str>,
    header_row: usize,
    lenient: bool,
    auto_heal: bool,
) -> Result<Snapshot, String> {
    let path = path
        .canonicalize()
        .map_err(|error| format!("Không thể mở file: {error}"))?;
    let extension = path
        .extension()
        .and_then(|extension| extension.to_str())
        .unwrap_or_default()
        .to_ascii_lowercase();
    let bytes = fs::read(&path).map_err(|error| format!("Không thể đọc file: {error}"))?;
    if bytes.len() > 80 * 1024 * 1024 {
        return Err("File vượt giới hạn 80 MB của v1.".to_owned());
    }

    let (sheet_names, raw_sheets, formats, is_csv) = match extension.as_str() {
        "csv" => {
            let rows = crate::csv_io::load_csv(&path, !lenient && header_row != 0)?
                .into_iter()
                .map(|row| row.into_iter().map(Value::String).collect())
                .collect();
            let sheets = BTreeMap::from([("CSV".to_owned(), rows)]);
            (vec!["CSV".to_owned()], sheets, BTreeMap::new(), true)
        }
        "xlsx" => {
            let (metadata, cells) = crate::xlsx::load_xlsx(&path, lenient)?;
            let names = metadata.sheet_order.clone();
            let sheets = cells
                .into_iter()
                .map(|(name, cells)| (name, cells_to_rows(&cells)))
                .collect();
            let formats = metadata
                .sheets
                .into_iter()
                .map(|(name, meta)| (name, meta.formats))
                .collect();
            (names, sheets, formats, false)
        }
        "xls" | "xlsm" | "xlsb" => {
            return Err("V1 chỉ nhận XLSX hoặc CSV; XLS/XLSM/XLSB chưa được hỗ trợ.".to_owned());
        }
        _ => return Err("V1 chỉ nhận XLSX hoặc CSV.".to_owned()),
    };
    let selected = sheet
        .filter(|name| !name.is_empty())
        .map(str::to_owned)
        .or_else(|| sheet_names.first().cloned())
        .ok_or_else(|| "Workbook không có sheet.".to_owned())?;
    let rows = raw_sheets
        .get(&selected)
        .ok_or_else(|| format!("Không tìm thấy sheet {selected:?}."))?;
    let header_row = if header_row == 0 {
        detect_header_row(rows)
    } else {
        header_row
    };
    if header_row == 0 || header_row > rows.len() {
        return Err(format!(
            "Dòng tiêu đề {header_row} không tồn tại. Chọn từ 1 đến {} rồi đọc lại.",
            rows.len()
        ));
    }
    let first = (0..rows[header_row - 1].len())
        .find(|column| {
            rows[header_row - 1..]
                .iter()
                .any(|row| !is_empty(row.get(*column)))
        })
        .ok_or_else(|| "Không có dữ liệu từ dòng tiêu đề đã chọn.".to_owned())?;
    let last = (0..rows[header_row - 1].len())
        .rev()
        .find(|column| {
            rows[header_row - 1..]
                .iter()
                .any(|row| !is_empty(row.get(*column)))
        })
        .map(|column| column + 1)
        .unwrap_or(first);
    let raw_headers: Vec<String> = rows[header_row - 1][first..last]
        .iter()
        .map(|value| {
            if is_empty(Some(value)) {
                String::new()
            } else {
                value_text(value)
            }
        })
        .map(|value| value.trim().to_owned())
        .collect();
    let headers = if auto_heal && raw_headers.iter().filter(|value| !value.is_empty()).count() > 1 {
        heal_headers(&raw_headers, first)
    } else {
        validate_headers(&raw_headers, first, header_row, &selected)?;
        raw_headers.clone()
    };
    let data = rows[header_row..]
        .iter()
        .map(|row| {
            (first..last)
                .map(|column| row.get(column).cloned().unwrap_or(Value::Null))
                .collect()
        })
        .collect();
    let mut sheets_metadata = Map::new();
    if is_csv {
        sheets_metadata.insert(selected.clone(), Value::Object(Map::new()));
    } else {
        for name in &sheet_names {
            let mut sheet_metadata = Map::new();
            sheet_metadata.insert(
                "formats".to_owned(),
                serde_json::to_value(formats.get(name).cloned().unwrap_or_default())
                    .unwrap_or(Value::Null),
            );
            sheets_metadata.insert(name.clone(), Value::Object(sheet_metadata));
        }
    }
    let mut metadata = Map::new();
    metadata.insert("sheets".to_owned(), Value::Object(sheets_metadata));
    Ok(Snapshot {
        path: path.to_string_lossy().into_owned(),
        sheet: selected,
        hash: format!("{:x}", Sha256::digest(&bytes)),
        header_row,
        column_offset: first,
        headers,
        data,
        metadata: Value::Object(metadata),
    })
}

fn cells_to_rows(cells: &BTreeMap<String, Value>) -> Vec<Vec<Value>> {
    let parsed: Vec<(usize, usize, Value)> = cells
        .iter()
        .filter_map(|(address, value)| {
            let (column, row) = parse_cell_address(address)?;
            Some((row, column, value.clone()))
        })
        .collect();
    let Some(max_row) = parsed.iter().map(|(row, _, _)| *row).max() else {
        return Vec::new();
    };
    let max_column = parsed
        .iter()
        .map(|(_, column, _)| *column)
        .max()
        .unwrap_or(0);
    let mut rows = vec![vec![Value::Null; max_column]; max_row];
    for (row, column, value) in parsed {
        rows[row - 1][column - 1] = value;
    }
    rows
}

fn parse_cell_address(address: &str) -> Option<(usize, usize)> {
    let mut column = 0usize;
    let mut chars = address.chars().peekable();
    while let Some(character) = chars
        .peek()
        .filter(|character| character.is_ascii_alphabetic())
    {
        column = column
            .checked_mul(26)?
            .checked_add(character.to_ascii_uppercase() as usize - 'A' as usize + 1)?;
        chars.next();
    }
    let row = chars.collect::<String>().parse::<usize>().ok()?;
    (column > 0 && row > 0).then_some((column, row))
}

fn is_empty(value: Option<&Value>) -> bool {
    value.is_none_or(|value| value.is_null() || value.as_str().is_some_and(|text| text.is_empty()))
}

fn detect_header_row(rows: &[Vec<Value>]) -> usize {
    const BANNERS: &[&str] = &[
        "cộng hòa",
        "độc lập",
        "tự do",
        "hạnh phúc",
        "quốc hiệu",
        "tiêu ngữ",
        "bộ giáo dục",
        "sở giáo dục",
        "ubnd",
        "ủy ban nhân dân",
        "trường đại học",
        "học viện",
        "viện nghiên cứu",
        "khoa công nghệ",
        "danh sách sinh viên",
        "danh sách ban cán sự",
        "danh sách lớp",
        "danh sách học sinh",
        "bảng tổng hợp",
        "bảng kê",
        "báo cáo",
        "công văn",
        "thông báo",
        "ngày ... tháng",
        "ngày   tháng",
    ];
    const KEYWORDS: &[&str] = &[
        "stt",
        "số tt",
        "tt",
        "no",
        "mã",
        "mssv",
        "mã sv",
        "mã sinh viên",
        "mã học sinh",
        "mã hs",
        "họ và tên",
        "họ tên",
        "tên",
        "họ",
        "chức vụ",
        "chức danh",
        "vai trò",
        "nhiệm vụ",
        "vị trí",
        "lớp",
        "lớp sinh hoạt",
        "khoa",
        "ngành",
        "phòng",
        "ban",
        "đơn vị",
        "ngày sinh",
        "năm sinh",
        "nơi sinh",
        "quê quán",
        "địa chỉ",
        "giới tính",
        "sđt",
        "số điện thoại",
        "điện thoại",
        "email",
        "cccd",
        "cmnd",
        "điểm",
        "điểm rèn luyện",
        "học lực",
        "kết quả",
        "xếp loại",
        "số tiền",
        "tiền",
        "học phí",
        "lương",
        "thành tiền",
        "số lượng",
        "đơn giá",
        "trạng thái",
        "tình trạng",
        "ghi chú",
        "kỳ học",
        "học kỳ",
    ];
    let mut best = (1usize, -999999i32);
    for (index, row) in rows.iter().take(25).enumerate() {
        let cells: Vec<String> = row
            .iter()
            .filter(|value| !is_empty(Some(value)))
            .map(value_text)
            .map(|value| value.trim().to_owned())
            .filter(|value| !value.is_empty())
            .collect();
        if cells.len() < 2 {
            continue;
        }
        let text = cells.join(" ").to_lowercase();
        if BANNERS.iter().any(|banner| text.contains(banner)) {
            continue;
        }
        let keywords = cells
            .iter()
            .filter(|cell| {
                let cell = cell.to_lowercase();
                KEYWORDS.iter().any(|keyword| {
                    cell == *keyword
                        || cell.starts_with(&format!("{keyword} "))
                        || cell.ends_with(&format!(" {keyword}"))
                        || cell.contains(&format!(" {keyword} "))
                })
            })
            .count();
        let distinct = cells.iter().collect::<std::collections::HashSet<_>>().len();
        let below = rows
            .get(index + 1)
            .is_some_and(|next| next.iter().filter(|value| !is_empty(Some(value))).count() >= 2);
        let mut score = (cells.len() * 3) as i32
            + (keywords * 15) as i32
            + ((distinct as f64 / cells.len() as f64 * 10.0) as i32)
            + if below { 25 } else { 0 };
        let numeric = cells
            .iter()
            .filter(|value| {
                let value = value.replace('.', "").replacen('-', "", 1);
                !value.is_empty() && value.chars().all(|character| character.is_ascii_digit())
            })
            .count();
        if numeric > cells.len() / 2 {
            score -= 50;
        }
        if score > best.1 {
            best = (index + 1, score);
        }
    }
    best.0
}

fn value_text(value: &Value) -> String {
    value
        .as_str()
        .map(str::to_owned)
        .unwrap_or_else(|| value.to_string())
}

fn validate_headers(
    headers: &[String],
    first: usize,
    row: usize,
    sheet: &str,
) -> Result<(), String> {
    let empty: Vec<String> = headers
        .iter()
        .enumerate()
        .filter(|(_, value)| value.is_empty())
        .map(|(index, _)| format!("{}{}", column_name(first + index + 1), row))
        .collect();
    let mut seen = BTreeMap::<String, Vec<String>>::new();
    for (index, value) in headers
        .iter()
        .enumerate()
        .filter(|(_, value)| !value.is_empty())
    {
        seen.entry(value.nfc().collect()).or_default().push(format!(
            "{}{}",
            column_name(first + index + 1),
            row
        ));
    }
    let duplicates: Vec<String> = seen
        .into_iter()
        .filter(|(_, addresses)| addresses.len() > 1)
        .map(|(name, addresses)| {
            format!(
                "“{}” tại {}",
                name.chars().take(60).collect::<String>(),
                addresses.join(", ")
            )
        })
        .collect();
    if !empty.is_empty()
        || !duplicates.is_empty()
        || headers.iter().any(|value| value.chars().count() > 200)
    {
        let mut problems = Vec::new();
        if !empty.is_empty() {
            problems.push(format!(
                "Ô tiêu đề trống: {}",
                empty.into_iter().take(10).collect::<Vec<_>>().join(", ")
            ));
        }
        if !duplicates.is_empty() {
            problems.push(format!(
                "Tên cột trùng: {}",
                duplicates
                    .into_iter()
                    .take(5)
                    .collect::<Vec<_>>()
                    .join("; ")
            ));
        }
        if headers.iter().any(|value| value.chars().count() > 200) {
            problems.push("Tên cột vượt 200 ký tự.".to_owned());
        }
        return Err(format!(
            "Sheet {sheet}, dòng tiêu đề {row}.\n{}",
            problems.join("\n")
        ));
    }
    Ok(())
}

fn heal_headers(headers: &[String], first: usize) -> Vec<String> {
    let mut counts = BTreeMap::<String, usize>::new();
    let mut previous: Option<String> = None;
    headers
        .iter()
        .enumerate()
        .map(|(index, value)| {
            let base = if !value.is_empty() {
                previous = Some(value.clone());
                value.clone()
            } else if let Some(previous) = &previous {
                format!("{previous}_phụ")
            } else {
                format!("Cột_{}", column_name(first + index + 1))
            };
            let count = counts.entry(base.clone()).or_default();
            *count += 1;
            if *count == 1 {
                base
            } else {
                format!("{base}_{count}")
            }
        })
        .collect()
}

fn column_name(mut column: usize) -> String {
    let mut name = String::new();
    while column > 0 {
        column -= 1;
        name.insert(0, char::from(b'A' + (column % 26) as u8));
        column /= 26;
    }
    name
}

use unicode_normalization::UnicodeNormalization;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn address_and_header_helpers_follow_excel_columns() {
        assert_eq!(parse_cell_address("AA27"), Some((27, 27)));
        assert_eq!(column_name(28), "AB");
        assert_eq!(
            heal_headers(&["Mã".into(), "".into(), "Mã".into()], 0),
            ["Mã", "Mã_phụ", "Mã_2"]
        );
    }

    #[test]
    fn header_detection_skips_banners_and_prefers_recognized_columns() {
        let rows = vec![
            vec![Value::String("CÔNG TY TNHH MẪU VIỆT NAM".into())],
            vec![Value::String("BẢNG LƯƠNG THÁNG 10".into())],
            vec!["Mã NV", "Họ tên", "Phòng ban"]
                .into_iter()
                .map(|value| Value::String(value.into()))
                .collect(),
            vec!["NV001", "An", "Kế toán"]
                .into_iter()
                .map(|value| Value::String(value.into()))
                .collect(),
        ];
        assert_eq!(detect_header_row(&rows), 3);
    }

    #[test]
    fn inspect_real_like_workbook_selects_the_detected_header_without_losing_leading_zeroes() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
        let snapshot = inspect_file(
            &root.join("examples/real_like/bang_luong.xlsx"),
            None,
            0,
            false,
            true,
        )
        .unwrap();
        assert_eq!(snapshot.header_row, 3);
        assert_eq!(snapshot.headers[0], "Mã NV");
        assert_eq!(snapshot.data[0][0], Value::String("NV0001".to_owned()));
        assert_eq!(snapshot.data.len(), 80);
    }
}
