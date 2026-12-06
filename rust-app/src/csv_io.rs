use std::{fs, path::Path};

use csv::{ReaderBuilder, StringRecord, Terminator};

pub fn load_csv(path: &Path, strict_ragged: bool) -> Result<Vec<Vec<String>>, String> {
    let bytes = fs::read(path).map_err(|error| format!("Không thể đọc CSV: {error}"))?;
    let text = decode_text(&bytes)?;
    let delimiter = sniff_delimiter(&text);
    if strict_ragged && has_blank_physical_line(&text) {
        return Err("Các dòng CSV có số cột khác nhau; cần sửa cấu trúc trước.".to_owned());
    }
    let mut reader = ReaderBuilder::new()
        .has_headers(false)
        .flexible(true)
        .delimiter(delimiter)
        .terminator(Terminator::CRLF)
        .from_reader(text.as_bytes());
    let mut rows = Vec::new();
    let mut width = None;
    for record in reader.records() {
        let record = record
            .map_err(|_| "CSV có ô quá lớn hoặc dấu nháy/cấu trúc không hợp lệ.".to_owned())?;
        if !strict_ragged && record.iter().all(|cell| cell.trim().is_empty()) {
            continue;
        }
        let row: Vec<String> = record.iter().map(str::to_owned).collect();
        if strict_ragged {
            if let Some(expected) = width {
                if row.len() != expected {
                    return Err(
                        "Các dòng CSV có số cột khác nhau; cần sửa cấu trúc trước.".to_owned()
                    );
                }
            } else {
                width = Some(row.len());
            }
        } else {
            width = Some(width.unwrap_or(0).max(row.len()));
        }
        let current_width = width.unwrap_or(row.len());
        if current_width == 0
            || current_width > 60
            || (rows.len() + 1) * current_width > 400_000
            || rows.len() >= 20_001
        {
            return Err("CSV vượt giới hạn 20000 dòng dữ liệu / 60 cột / 400000 ô.".to_owned());
        }
        if row
            .iter()
            .any(|cell| cell.chars().count() > 32_767 || cell.chars().any(invalid_excel_control))
        {
            return Err(
                "CSV có ô dài quá 32767 ký tự hoặc ký tự điều khiển không hợp lệ trong Excel."
                    .to_owned(),
            );
        }
        rows.push(row);
    }
    if rows.is_empty() {
        return Err("CSV rỗng.".to_owned());
    }
    if !strict_ragged {
        let final_width = rows.iter().map(Vec::len).max().unwrap_or(0);
        for row in &mut rows {
            row.resize(final_width, String::new());
        }
    }
    Ok(rows)
}

fn invalid_excel_control(character: char) -> bool {
    matches!(character, '\u{0000}'..='\u{0008}' | '\u{000b}' | '\u{000c}' | '\u{000e}'..='\u{001f}')
}

fn decode_text(bytes: &[u8]) -> Result<String, String> {
    if let Some(rest) = bytes.strip_prefix(&[0xef, 0xbb, 0xbf]) {
        return String::from_utf8(rest.to_vec()).map_err(|_| {
            "CSV phải là UTF-8 hoặc UTF-16 có BOM; hãy chuyển encoding rõ ràng.".to_owned()
        });
    }
    if let Some(rest) = bytes.strip_prefix(&[0xff, 0xfe]) {
        return decode_utf16(rest, true);
    }
    if let Some(rest) = bytes.strip_prefix(&[0xfe, 0xff]) {
        return decode_utf16(rest, false);
    }
    if let Ok(text) = std::str::from_utf8(bytes) {
        return Ok(text.to_owned());
    }
    for encoding in [encoding_rs::WINDOWS_1258, encoding_rs::WINDOWS_1252] {
        let (decoded, had_errors) = encoding.decode_without_bom_handling(bytes);
        if !had_errors {
            return Ok(decoded.into_owned());
        }
    }
    Ok(bytes.iter().map(|byte| char::from(*byte)).collect())
}

fn decode_utf16(bytes: &[u8], little_endian: bool) -> Result<String, String> {
    if bytes.len() % 2 != 0 {
        return Err(
            "CSV phải là UTF-8 hoặc UTF-16 có BOM; hãy chuyển encoding rõ ràng.".to_owned(),
        );
    }
    let units = bytes.chunks_exact(2).map(|pair| {
        if little_endian {
            u16::from_le_bytes([pair[0], pair[1]])
        } else {
            u16::from_be_bytes([pair[0], pair[1]])
        }
    });
    char::decode_utf16(units)
        .collect::<Result<String, _>>()
        .map_err(|_| {
            "CSV phải là UTF-8 hoặc UTF-16 có BOM; hãy chuyển encoding rõ ràng.".to_owned()
        })
}

fn has_blank_physical_line(text: &str) -> bool {
    let mut quoted = false;
    let mut line_start = 0;
    let bytes = text.as_bytes();
    let mut index = 0;
    while index < bytes.len() {
        match bytes[index] {
            b'"' if quoted && bytes.get(index + 1) == Some(&b'"') => index += 2,
            b'"' => {
                quoted = !quoted;
                index += 1;
            }
            b'\n' if !quoted => {
                let end = if index > line_start && bytes[index - 1] == b'\r' {
                    index - 1
                } else {
                    index
                };
                if end == line_start {
                    return true;
                }
                line_start = index + 1;
                index += 1;
            }
            _ => index += 1,
        }
    }
    false
}

fn sniff_delimiter(text: &str) -> u8 {
    let mut best = (b',', 0usize, 0usize);
    for delimiter in [b',', b';', b'\t'] {
        let mut reader = ReaderBuilder::new()
            .has_headers(false)
            .flexible(true)
            .delimiter(delimiter)
            .from_reader(text.as_bytes());
        let records: Vec<StringRecord> = reader.records().filter_map(Result::ok).take(50).collect();
        if records.is_empty() {
            continue;
        }
        let width = records[0].len();
        if width < 2 || records.iter().any(|record| record.len() != width) {
            continue;
        }
        let rows = records.len();
        if width > best.2 || (width == best.2 && rows > best.1) {
            best = (delimiter, rows, width);
        }
    }
    best.0
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        fs,
        time::{SystemTime, UNIX_EPOCH},
    };

    struct TempFile(std::path::PathBuf);
    impl TempFile {
        fn write(bytes: &[u8]) -> Self {
            use std::sync::atomic::{AtomicU64, Ordering};
            static NEXT_CSV: AtomicU64 = AtomicU64::new(0);
            let name = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos();
            let seq = NEXT_CSV.fetch_add(1, Ordering::Relaxed);
            let path = std::env::temp_dir().join(format!(
                "excel-local-rust-{}-{}-{name}.csv",
                std::process::id(),
                seq
            ));
            fs::write(&path, bytes).unwrap();
            Self(path)
        }
    }
    impl Drop for TempFile {
        fn drop(&mut self) {
            let _ = fs::remove_file(&self.0);
        }
    }

    #[test]
    fn csv_matches_bom_delimiter_ragged_and_control_rules() {
        let comma = TempFile::write(b"A,B\r\n1,2");
        assert_eq!(
            load_csv(&comma.0, true).unwrap(),
            vec![vec!["A", "B"], vec!["1", "2"]]
        );

        let semicolon = TempFile::write(b"\xef\xbb\xbfA;B\n1;2\n");
        assert_eq!(load_csv(&semicolon.0, true).unwrap()[0], vec!["A", "B"]);

        let ragged = TempFile::write(b"A,B\n\n1,2\n3\n");
        assert!(load_csv(&ragged.0, true).is_err());
        assert_eq!(
            load_csv(&ragged.0, false).unwrap(),
            vec![vec!["A", "B"], vec!["1", "2"], vec!["3", ""]]
        );

        let invalid = TempFile::write(b"A\nhello\x01world\n");
        assert!(
            load_csv(&invalid.0, true)
                .unwrap_err()
                .contains("ký tự điều khiển")
        );
    }
}
