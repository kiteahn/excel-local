use std::{
    collections::{BTreeMap, HashMap, HashSet},
    fs::File,
    io::Read,
    path::Path,
};

use quick_xml::{
    Reader, XmlVersion,
    events::{BytesStart, Event},
};
use serde_json::{Number, Value};
use zip::ZipArchive;

#[derive(Clone, Debug, Default, PartialEq)]
pub struct XlsxPreflight {
    pub sheets: BTreeMap<String, SheetMetadata>,
    pub sheet_order: Vec<String>,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct SheetMetadata {
    pub target: String,
    pub formats: BTreeMap<String, String>,
}

/// Values read from worksheet XML, before header selection or plan execution.
pub type WorkbookCells = BTreeMap<String, BTreeMap<String, Value>>;

/// Read cached cell values from a workbook after applying the same package and
/// formula safety checks used by `preflight`.
pub fn load_xlsx(path: &Path, lenient: bool) -> Result<(XlsxPreflight, WorkbookCells), String> {
    let metadata = preflight(path, lenient)?;
    let file = File::open(path).map_err(|error| format!("Không thể mở file: {error}"))?;
    let mut archive = ZipArchive::new(file).map_err(|_| "XLSX ZIP không hợp lệ.".to_owned())?;
    let shared_strings = if archive
        .file_names()
        .any(|name| name.is_ok_and(|name| name == "xl/sharedStrings.xml"))
    {
        parse_shared_strings(read_member(&mut archive, "xl/sharedStrings.xml")?.as_bytes())?
    } else {
        Vec::new()
    };
    let mut sheets = BTreeMap::new();
    for name in &metadata.sheet_order {
        let target = &metadata.sheets[name].target;
        let xml = read_member(&mut archive, target)?;
        sheets.insert(name.clone(), parse_cell_values(&xml, &shared_strings)?);
    }
    Ok((metadata, sheets))
}

fn push_xml_text(output: &mut String, event: Event<'_>) -> Result<(), String> {
    match event {
        Event::Text(text) => output.push_str(&text.xml10_content()),
        Event::CData(text) => output.push_str(&text.xml10_content()),
        Event::GeneralRef(reference) => {
            let reference = reference.as_ref();
            let character = quick_xml::events::BytesRef::new(reference)
                .resolve_char_ref()
                .map_err(|_| "XML XLSX có entity không hợp lệ.".to_owned())?;
            let decoded = match (reference, character) {
                (_, Some(value)) => value.to_string(),
                ("amp", None) => "&".to_owned(),
                ("lt", None) => "<".to_owned(),
                ("gt", None) => ">".to_owned(),
                ("apos", None) => "'".to_owned(),
                ("quot", None) => "\"".to_owned(),
                _ => return Err("XML XLSX có entity không được hỗ trợ.".to_owned()),
            };
            output.push_str(&decoded);
        }
        _ => {}
    }
    Ok(())
}

fn parse_shared_strings(xml: &[u8]) -> Result<Vec<String>, String> {
    let mut reader = Reader::from_reader(xml);
    let mut buffer = Vec::new();
    let mut strings = Vec::new();
    let mut in_item = false;
    let mut in_text = false;
    let mut current = String::new();
    loop {
        let event = reader
            .read_event_into(&mut buffer)
            .map_err(|_| "Shared strings XML không hợp lệ.".to_owned())?;
        match &event {
            Event::Start(element) if local_name(element.name().as_ref()) == "si" => {
                in_item = true;
                current.clear();
            }
            Event::Start(element) if in_item && local_name(element.name().as_ref()) == "t" => {
                in_text = true;
            }
            Event::Empty(element) if in_item && local_name(element.name().as_ref()) == "t" => {}
            Event::End(element) if local_name(element.name().as_ref()) == "t" => in_text = false,
            Event::End(element) if local_name(element.name().as_ref()) == "si" => {
                strings.push(decode_excel_text(&current));
                in_item = false;
            }
            _ if in_item && in_text => push_xml_text(&mut current, event.clone())?,
            Event::Eof => break,
            _ => {}
        }
        buffer.clear();
    }
    Ok(strings)
}

fn decode_excel_text(value: &str) -> String {
    let mut units = Vec::with_capacity(value.len());
    let mut rest = value;
    while let Some(start) = rest.find("_x") {
        units.extend(rest[..start].encode_utf16());
        let after = &rest[start + 2..];
        if after.len() >= 5 && after.as_bytes()[4] == b'_' {
            if let Ok(codepoint) = u16::from_str_radix(&after[..4], 16) {
                units.push(codepoint);
                rest = &after[5..];
                continue;
            }
        }
        units.extend("_x".encode_utf16());
        rest = after;
    }
    units.extend(rest.encode_utf16());
    char::decode_utf16(units)
        .map(|character| character.unwrap_or('\u{fffd}'))
        .collect()
}

fn parse_cell_values(
    xml: &str,
    shared_strings: &[String],
) -> Result<BTreeMap<String, Value>, String> {
    let mut reader = Reader::from_str(xml);
    let mut buffer = Vec::new();
    let mut values = BTreeMap::new();
    let mut cell: Option<(String, String)> = None;
    let mut value_tag = false;
    let mut inline_text = false;
    let mut inline = String::new();
    let mut value = String::new();
    loop {
        let event = reader
            .read_event_into(&mut buffer)
            .map_err(|_| "Worksheet XML không hợp lệ.".to_owned())?;
        match &event {
            Event::Start(element) if local_name(element.name().as_ref()) == "c" => {
                let attrs = attributes(&reader, element)?;
                cell = attrs
                    .get("r")
                    .map(|address| (address.clone(), attrs.get("t").cloned().unwrap_or_default()));
                inline.clear();
                value.clear();
            }
            Event::Empty(element) if local_name(element.name().as_ref()) == "c" => {}
            Event::Start(element)
                if cell.is_some() && local_name(element.name().as_ref()) == "v" =>
            {
                value_tag = true
            }
            Event::End(element) if local_name(element.name().as_ref()) == "v" => value_tag = false,
            Event::Start(element)
                if cell.is_some() && local_name(element.name().as_ref()) == "is" =>
            {
                inline_text = true
            }
            Event::End(element) if local_name(element.name().as_ref()) == "is" => {
                inline_text = false
            }
            Event::Start(element) if inline_text && local_name(element.name().as_ref()) == "t" => {}
            Event::End(element) if inline_text && local_name(element.name().as_ref()) == "t" => {}
            Event::Text(_) | Event::CData(_) | Event::GeneralRef(_)
                if cell.is_some() && (value_tag || inline_text) =>
            {
                if value_tag {
                    push_xml_text(&mut value, event.clone())?;
                }
                if inline_text {
                    push_xml_text(&mut inline, event.clone())?;
                }
            }
            Event::End(element) if local_name(element.name().as_ref()) == "c" => {
                if let Some((address, kind)) = cell.take() {
                    let decoded = match kind.as_str() {
                        "s" => {
                            let index = value
                                .parse::<usize>()
                                .map_err(|_| "Chỉ số shared string không hợp lệ.".to_owned())?;
                            Value::String(
                                shared_strings
                                    .get(index)
                                    .ok_or_else(|| "Chỉ số shared string vượt phạm vi.".to_owned())?
                                    .clone(),
                            )
                        }
                        "inlineStr" => Value::String(decode_excel_text(&inline)),
                        "str" => Value::String(decode_excel_text(&value)),
                        "b" => Value::Bool(value == "1"),
                        "e" => Value::String(value.clone()),
                        _ if value.is_empty() => Value::Null,
                        _ => {
                            let number = value
                                .parse::<Number>()
                                .map_err(|_| "Số trong XLSX không hợp lệ.".to_owned())?;
                            Value::Number(number)
                        }
                    };
                    if !decoded.is_null() {
                        values.insert(address, decoded);
                    }
                }
                value_tag = false;
                inline_text = false;
            }
            Event::Eof => break,
            _ => {}
        }
        buffer.clear();
    }
    Ok(values)
}

#[derive(Clone, Debug)]
struct Relationship {
    target: String,
    kind: String,
    external: bool,
}

pub fn preflight(path: &Path, lenient: bool) -> Result<XlsxPreflight, String> {
    let path = path
        .canonicalize()
        .map_err(|error| format!("Không thể mở file: {error}"))?;
    let extension = path
        .extension()
        .and_then(|extension| extension.to_str())
        .unwrap_or_default()
        .to_ascii_lowercase();
    if !matches!(extension.as_str(), "xlsx" | "csv" | "xls") {
        return Err("V1 chỉ nhận XLSX, CSV hoặc XLS; không nhận XLSM/XLSB.".to_owned());
    }
    let size = path.metadata().map_err(|error| error.to_string())?.len();
    if size > 80 * 1024 * 1024 {
        return Err("File vượt giới hạn 80 MB của v1.".to_owned());
    }
    if extension != "xlsx" {
        return Ok(XlsxPreflight::default());
    }

    let mut archive = ZipArchive::new(File::open(path).map_err(|error| error.to_string())?)
        .map_err(|_| "XLSX ZIP không hợp lệ.".to_owned())?;
    if archive.len() > 10_000 {
        return Err("XLSX vượt giới hạn giải nén 256 MB / 10000 thành phần.".to_owned());
    }
    let mut names = HashSet::new();
    let mut uncompressed = 0u64;
    for index in 0..archive.len() {
        let entry = archive
            .by_index(index)
            .map_err(|_| "XLSX ZIP không hợp lệ.".to_owned())?;
        let name = entry
            .name()
            .map_err(|_| "XLSX có tên thành phần không hợp lệ.".to_owned())?
            .into_owned();
        uncompressed = uncompressed.saturating_add(entry.size());
        if uncompressed > 256 * 1024 * 1024 || !names.insert(name.clone()) {
            return Err(if uncompressed > 256 * 1024 * 1024 {
                "XLSX vượt giới hạn giải nén 256 MB / 10000 thành phần."
            } else {
                "XLSX có thành phần ZIP trùng tên."
            }
            .to_owned());
        }
        if name.starts_with('/') || name.split('/').any(|part| part == "..") || name.contains('\\')
        {
            return Err("Đường dẫn ZIP không hợp lệ.".to_owned());
        }
        let compressed = entry.compressed_size();
        if entry.size() > (1024 * 1024).max(compressed.saturating_mul(1000)) {
            return Err("Tỷ lệ nén XLSX vượt giới hạn.".to_owned());
        }
        let lower = name.to_ascii_lowercase();
        let forbidden: &[&str] = if lenient {
            &[
                "vbaproject",
                "embeddings/",
                "activex/",
                "connections.xml",
                "querytables/",
                "customui/",
            ]
        } else {
            &[
                "vbaproject",
                "externallinks/",
                "embeddings/",
                "activex/",
                "connections.xml",
                "querytables/",
                "customui/",
            ]
        };
        if forbidden.iter().any(|token| lower.contains(token)) {
            return Err(
                "File có macro, liên kết, kết nối hoặc đối tượng nhúng; v1 từ chối mở.".to_owned(),
            );
        }
        if lower.ends_with(".xml") || lower.ends_with(".rels") {
            let mut raw = Vec::with_capacity(entry.size().min(256 * 1024 * 1024) as usize);
            entry
                .take(256 * 1024 * 1024 + 1)
                .read_to_end(&mut raw)
                .map_err(|_| "Không đọc được thành phần XML trong XLSX.".to_owned())?;
            if raw.len() > 256 * 1024 * 1024 {
                return Err("Thành phần XML XLSX quá lớn.".to_owned());
            }
            reject_dtd(&raw)?;
            if lower.ends_with(".rels") {
                for (_, relation) in parse_relationships(&raw)? {
                    if relation.external
                        && !relation.kind.ends_with("/hyperlink")
                        && !(lenient && relation.kind.to_ascii_lowercase().contains("externallink"))
                    {
                        return Err(
                            "File có quan hệ bên ngoài (kể cả hyperlink); v1 từ chối mở."
                                .to_owned(),
                        );
                    }
                }
            }
        }
    }
    if names.iter().any(|name| name == "[Content_Types].xml") {
        let types = read_member(&mut archive, "[Content_Types].xml")?.to_ascii_lowercase();
        if [
            "macroenabled",
            "macrosheet",
            "dialogsheet",
            "vba",
            "oleobject",
            "activex",
        ]
        .iter()
        .any(|token| types.contains(token))
        {
            return Err("File giả đuôi XLSX chứa macro.".to_owned());
        }
    } else {
        return Err("XLSX thiếu [Content_Types].xml.".to_owned());
    }

    let workbook_xml = read_member(&mut archive, "xl/workbook.xml")?;
    let (sheet_refs, defined_formulas) = parse_workbook(&workbook_xml)?;
    for formula in defined_formulas {
        formula_preflight(&formula, lenient)?;
    }
    let relations_xml = read_member(&mut archive, "xl/_rels/workbook.xml.rels")?;
    let relations = parse_relationships(relations_xml.as_bytes())?;
    let mut relation_map = HashMap::new();
    for (id, relationship) in relations {
        if relationship.kind.ends_with("/macrosheet")
            || relationship.kind.ends_with("/intlMacrosheet")
            || relationship.kind.ends_with("/dialogsheet")
        {
            return Err(
                "Workbook chứa sheet macro Excel 4.0 hoặc dialog sheet; không hỗ trợ.".to_owned(),
            );
        }
        relation_map.insert(id, relationship);
    }

    let style_codes = if names.contains("xl/styles.xml") {
        parse_style_codes(read_member(&mut archive, "xl/styles.xml")?.as_bytes())?
    } else {
        vec!["General".to_owned()]
    };
    let mut result = XlsxPreflight::default();
    for (name, relationship_id) in sheet_refs {
        let relationship = relation_map
            .get(&relationship_id)
            .ok_or_else(|| "Workbook có tham chiếu sheet không hợp lệ.".to_owned())?;
        let target = safe_target(&relationship.target)?;
        let xml = read_member(&mut archive, &target)?;
        let formats = parse_sheet(&xml, &style_codes, lenient)?;
        result.sheet_order.push(name.clone());
        result
            .sheets
            .insert(name, SheetMetadata { target, formats });
    }
    Ok(result)
}

pub fn formula_preflight(formula: &str, lenient: bool) -> Result<(), String> {
    let without_text = strip_quoted(formula, '"');
    if !lenient
        && ['[', ']', '|', '\\']
            .iter()
            .any(|character| without_text.contains(*character))
    {
        return Err(
            "V1 không nhận tham chiếu workbook ngoài, DDE hoặc tham chiếu bảng có ngoặc vuông."
                .to_owned(),
        );
    }
    if lenient {
        if without_text.contains('|') || without_text.contains('\\') {
            return Err("Công thức chứa ký tự không an toàn.".to_owned());
        }
        return Ok(());
    }
    let masked = strip_single_quoted(&without_text);
    let safe: HashSet<&str> = "SUM SUMIF SUMIFS COUNT COUNTA COUNTBLANK COUNTIF COUNTIFS AVERAGE AVERAGEIF AVERAGEIFS MIN MAX IF IFS IFNA IFERROR AND OR NOT TRUE FALSE VLOOKUP HLOOKUP LOOKUP XLOOKUP INDEX MATCH XMATCH FILTER SORT SORTBY UNIQUE LET ROW ROWS COLUMN COLUMNS ROUND ROUNDUP ROUNDDOWN ABS INT MOD SUMPRODUCT SUBTOTAL AGGREGATE TRIM CLEAN LOWER UPPER PROPER LEN LEFT RIGHT MID SUBSTITUTE REPLACE TEXT VALUE NUMBERVALUE EXACT CONCAT CONCATENATE TEXTJOIN FIND SEARCH DATE DAY MONTH YEAR TODAY NOW DATEDIF EOMONTH ISBLANK ISNUMBER ISTEXT ISERROR ISNA CHOOSE OFFSET TRANSPOSE SEQUENCE NA".split_whitespace().collect();
    let bytes = masked.as_bytes();
    let mut index = 0;
    let mut unsupported = Vec::new();
    while index < bytes.len() {
        if bytes[index].is_ascii_alphabetic() || bytes[index] == b'_' {
            let start = index;
            index += 1;
            while index < bytes.len()
                && (bytes[index].is_ascii_alphanumeric() || matches!(bytes[index], b'_' | b'.'))
            {
                index += 1;
            }
            let mut cursor = index;
            while cursor < bytes.len() && bytes[cursor].is_ascii_whitespace() {
                cursor += 1;
            }
            if bytes.get(cursor) == Some(&b'(') {
                let name = masked[start..index].to_ascii_uppercase();
                let name = name
                    .strip_prefix("_XLFN.")
                    .or_else(|| name.strip_prefix("_XLWS."))
                    .unwrap_or(&name);
                if !safe.contains(name) && !unsupported.contains(&name.to_owned()) {
                    unsupported.push(name.to_owned());
                }
            }
        } else {
            index += 1;
        }
    }
    if !unsupported.is_empty() {
        unsupported.sort();
        return Err(format!(
            "Công thức chưa được hỗ trợ an toàn: {}",
            unsupported.join(", ")
        ));
    }
    Ok(())
}

fn strip_quoted(input: &str, quote: char) -> String {
    let mut output = String::with_capacity(input.len());
    let chars: Vec<char> = input.chars().collect();
    let mut index = 0;
    while index < chars.len() {
        if chars[index] == quote {
            index += 1;
            while index < chars.len() {
                if chars[index] == quote {
                    if chars.get(index + 1) == Some(&quote) {
                        index += 2;
                        continue;
                    }
                    index += 1;
                    break;
                }
                index += 1;
            }
        } else {
            output.push(chars[index]);
            index += 1;
        }
    }
    output
}

fn strip_single_quoted(input: &str) -> String {
    strip_quoted(input, '\'')
}

fn reject_dtd(bytes: &[u8]) -> Result<(), String> {
    let markup: Vec<u8> = bytes
        .iter()
        .copied()
        .filter(|byte| *byte != 0)
        .map(|byte| byte.to_ascii_uppercase())
        .collect();
    if markup.windows(9).any(|window| window == b"<!DOCTYPE")
        || markup.windows(8).any(|window| window == b"<!ENTITY")
    {
        return Err("XML có DTD/entity; không hỗ trợ.".to_owned());
    }
    Ok(())
}

fn read_member(archive: &mut ZipArchive<File>, name: &str) -> Result<String, String> {
    let entry = archive
        .by_name(name)
        .map_err(|_| format!("XLSX thiếu thành phần {name}."))?;
    let mut bytes = Vec::with_capacity(entry.size().min(256 * 1024 * 1024) as usize);
    entry
        .take(256 * 1024 * 1024 + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| "Không đọc được XML trong XLSX.".to_owned())?;
    if bytes.len() > 256 * 1024 * 1024 {
        return Err("Thành phần XML XLSX quá lớn.".to_owned());
    }
    reject_dtd(&bytes)?;
    String::from_utf8(bytes).map_err(|_| "XML XLSX không phải UTF-8 hợp lệ.".to_owned())
}

fn local_name(name: &str) -> &str {
    name.rsplit(':').next().unwrap_or(name)
}

fn attributes(
    _reader: &Reader<&[u8]>,
    event: &BytesStart<'_>,
) -> Result<HashMap<String, String>, String> {
    let mut values = HashMap::new();
    for attribute in event.attributes().with_checks(true) {
        let attribute = attribute.map_err(|_| "XML XLSX có thuộc tính không hợp lệ.".to_owned())?;
        let key = local_name(attribute.key.as_ref()).to_owned();
        let value = attribute
            .normalized_value(XmlVersion::Implicit1_0)
            .map_err(|_| "XML XLSX có thuộc tính không hợp lệ.".to_owned())?
            .into_owned();
        values.insert(key, value);
    }
    Ok(values)
}

fn parse_relationships(bytes: &[u8]) -> Result<Vec<(String, Relationship)>, String> {
    let mut reader = Reader::from_reader(bytes);
    reader.config_mut().trim_text(true);
    let mut buffer = Vec::new();
    let mut result = Vec::new();
    loop {
        match reader
            .read_event_into(&mut buffer)
            .map_err(|_| "XML quan hệ XLSX không hợp lệ.".to_owned())?
        {
            Event::Start(event) | Event::Empty(event)
                if local_name(event.name().as_ref()) == "Relationship" =>
            {
                let attrs = attributes(&reader, &event)?;
                if let (Some(id), Some(target), Some(kind)) =
                    (attrs.get("Id"), attrs.get("Target"), attrs.get("Type"))
                {
                    result.push((
                        id.clone(),
                        Relationship {
                            target: target.clone(),
                            kind: kind.clone(),
                            external: attrs
                                .get("TargetMode")
                                .is_some_and(|mode| mode.eq_ignore_ascii_case("external")),
                        },
                    ));
                }
            }
            Event::Eof => break,
            _ => {}
        }
        buffer.clear();
    }
    Ok(result)
}

fn parse_workbook(xml: &str) -> Result<(Vec<(String, String)>, Vec<String>), String> {
    let mut reader = Reader::from_str(xml);
    reader.config_mut().trim_text(false);
    let mut buffer = Vec::new();
    let mut sheets = Vec::new();
    let mut formulas = Vec::new();
    let mut in_defined = false;
    let mut defined_name = String::new();
    let mut defined_text = String::new();
    loop {
        match reader
            .read_event_into(&mut buffer)
            .map_err(|_| "Workbook XML không hợp lệ.".to_owned())?
        {
            Event::Start(event) | Event::Empty(event)
                if local_name(event.name().as_ref()) == "sheet" =>
            {
                let attrs = attributes(&reader, &event)?;
                if let (Some(name), Some(id)) = (attrs.get("name"), attrs.get("id")) {
                    sheets.push((name.clone(), id.clone()));
                }
            }
            Event::Start(event) if local_name(event.name().as_ref()) == "definedName" => {
                let attrs = attributes(&reader, &event)?;
                defined_name = attrs.get("name").cloned().unwrap_or_default();
                defined_text.clear();
                in_defined = true;
            }
            Event::Text(text) if in_defined => defined_text.push_str(&text.xml10_content()),
            Event::CData(text) if in_defined => defined_text.push_str(text.as_ref()),
            Event::End(event) if local_name(event.name().as_ref()) == "definedName" => {
                if !defined_name.starts_with("_xlnm.") {
                    formulas.push(defined_text.clone());
                }
                in_defined = false;
            }
            Event::Eof => break,
            _ => {}
        }
        buffer.clear();
    }
    Ok((sheets, formulas))
}

fn parse_style_codes(bytes: &[u8]) -> Result<Vec<String>, String> {
    let mut reader = Reader::from_reader(bytes);
    reader.config_mut().trim_text(true);
    let mut buffer = Vec::new();
    let mut custom = HashMap::new();
    let mut xfs = Vec::new();
    let mut parents: Vec<String> = Vec::new();
    loop {
        match reader
            .read_event_into(&mut buffer)
            .map_err(|_| "Styles XML không hợp lệ.".to_owned())?
        {
            Event::Start(event) => {
                let name = local_name(event.name().as_ref()).to_owned();
                let attrs = attributes(&reader, &event)?;
                if name == "numFmt" {
                    if let (Some(id), Some(code)) = (
                        attrs.get("numFmtId").and_then(|id| id.parse::<u32>().ok()),
                        attrs.get("formatCode"),
                    ) {
                        custom.insert(id, code.clone());
                    }
                } else if name == "xf" && parents.iter().any(|parent| parent == "cellXfs") {
                    xfs.push(
                        attrs
                            .get("numFmtId")
                            .and_then(|id| id.parse::<u32>().ok())
                            .unwrap_or(0),
                    );
                }
                parents.push(name);
            }
            Event::Empty(event) => {
                let name = local_name(event.name().as_ref()).to_owned();
                let attrs = attributes(&reader, &event)?;
                if name == "numFmt" {
                    if let (Some(id), Some(code)) = (
                        attrs.get("numFmtId").and_then(|id| id.parse::<u32>().ok()),
                        attrs.get("formatCode"),
                    ) {
                        custom.insert(id, code.clone());
                    }
                } else if name == "xf" && parents.iter().any(|parent| parent == "cellXfs") {
                    xfs.push(
                        attrs
                            .get("numFmtId")
                            .and_then(|id| id.parse::<u32>().ok())
                            .unwrap_or(0),
                    );
                }
            }
            Event::End(_) => {
                parents.pop();
            }
            Event::Eof => break,
            _ => {}
        }
        buffer.clear();
    }
    if xfs.is_empty() {
        xfs.push(0);
    }
    Ok(xfs
        .into_iter()
        .map(|id| {
            custom
                .get(&id)
                .cloned()
                .unwrap_or_else(|| builtin_format(id).to_owned())
        })
        .collect())
}

fn builtin_format(id: u32) -> &'static str {
    match id {
        1 => "0",
        2 => "0.00",
        9 => "0%",
        10 => "0.00%",
        14 => "mm-dd-yy",
        15 => "d-mmm-yy",
        16 => "d-mmm",
        17 => "mmm-yy",
        20 => "h:mm",
        21 => "h:mm:ss",
        22 => "m/d/yy h:mm",
        49 => "@",
        _ => "General",
    }
}

fn parse_sheet(
    xml: &str,
    formats: &[String],
    lenient: bool,
) -> Result<BTreeMap<String, String>, String> {
    let mut reader = Reader::from_str(xml);
    reader.config_mut().trim_text(false);
    let mut buffer = Vec::new();
    let mut result = BTreeMap::new();
    let mut current_cell: Option<(String, usize)> = None;
    let mut current_formula = false;
    let mut formula_type = String::new();
    let mut formula_text = String::new();
    loop {
        match reader
            .read_event_into(&mut buffer)
            .map_err(|_| "Worksheet XML không hợp lệ.".to_owned())?
        {
            Event::Start(event) if local_name(event.name().as_ref()) == "c" => {
                let attrs = attributes(&reader, &event)?;
                current_cell = attrs.get("r").cloned().map(|address| {
                    (
                        address,
                        attrs
                            .get("s")
                            .and_then(|style| style.parse().ok())
                            .unwrap_or(0),
                    )
                });
            }
            Event::Empty(event) if local_name(event.name().as_ref()) == "c" => {
                let attrs = attributes(&reader, &event)?;
                if let (Some(address), Some(style)) = (
                    attrs.get("r"),
                    attrs.get("s").and_then(|value| value.parse::<usize>().ok()),
                ) {
                    if let Some(format) = formats
                        .get(style)
                        .filter(|format| format.as_str() != "General")
                    {
                        result.insert(address.clone(), format.clone());
                    }
                }
            }
            Event::Start(event) if local_name(event.name().as_ref()) == "f" => {
                let attrs = attributes(&reader, &event)?;
                current_formula = true;
                formula_type = attrs.get("t").cloned().unwrap_or_default();
                formula_text.clear();
            }
            Event::Empty(event) if local_name(event.name().as_ref()) == "f" => {
                let attrs = attributes(&reader, &event)?;
                if attrs.get("t").is_some_and(|kind| kind == "dataTable") {
                    return Err("V1 chưa hỗ trợ công thức data table.".to_owned());
                }
            }
            Event::Text(text) if current_formula => {
                formula_text.push_str(&text.xml10_content());
            }
            Event::CData(text) if current_formula => formula_text.push_str(text.as_ref()),
            Event::End(event) if local_name(event.name().as_ref()) == "f" => {
                formula_preflight(&formula_text, lenient)?;
                if formula_type == "dataTable" {
                    return Err("V1 chưa hỗ trợ công thức data table.".to_owned());
                }
                current_formula = false;
                formula_type.clear();
            }
            Event::End(event) if local_name(event.name().as_ref()) == "c" => {
                if let Some((address, style)) = current_cell.take() {
                    if let Some(format) = formats
                        .get(style)
                        .filter(|format| format.as_str() != "General")
                    {
                        result.insert(address, format.clone());
                    }
                }
            }
            Event::Eof => break,
            _ => {}
        }
        buffer.clear();
    }
    Ok(result)
}

fn safe_target(target: &str) -> Result<String, String> {
    let normalized = if target.starts_with('/') {
        target.trim_start_matches('/').to_owned()
    } else {
        format!("xl/{target}")
    };
    if normalized.split('/').any(|part| part == "..") || normalized.contains('\\') {
        return Err("Đường dẫn ZIP không hợp lệ.".to_owned());
    }
    Ok(normalized)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn formulas_keep_the_safe_function_allowlist() {
        assert!(formula_preflight("SUM(A1:A4)+IF(B1>0,1,0)", false).is_ok());
        assert!(formula_preflight("INDIRECT(A1)", false).is_err());
        assert!(formula_preflight("SUM([Other.xlsx]Sheet1!A1)", false).is_err());
        assert!(formula_preflight("SUM(A1)+1", true).is_ok());
        assert!(formula_preflight("SUM(A1)|CMD", true).is_err());
    }

    #[test]
    fn xml_rejects_external_entities() {
        assert!(reject_dtd(b"<!DOCTYPE x [<!ENTITY secret 'x'>]>").is_err());
        assert!(reject_dtd(b"<workbook><sheet name='Data'/></workbook>").is_ok());
    }

    #[test]
    fn xlsx_values_decode_shared_inline_entities_and_numeric_types() {
        let shared = parse_shared_strings(
            br#"<sst><si><t>Ki&#7875;m &amp; tra</t></si><si><r><t>n</t></r><r><t>e&#769;</t></r></si></sst>"#,
        )
        .unwrap();
        assert_eq!(shared, vec!["Kiểm & tra", "né"]);
        let cells = parse_cell_values(
            r#"<worksheet><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="inlineStr"><is><r><t>Xin</t></r><r><t> chào</t></r></is></c><c r="C1" t="b"><v>1</v></c><c r="D1"><v>12.5</v></c><c r="E1" t="str"><v>_xD83D__xDE00_</v></c><c r="F1" t="inlineStr"/></row></sheetData></worksheet>"#,
            &shared,
        )
        .unwrap();
        assert_eq!(cells["A1"], Value::String("Kiểm & tra".to_owned()));
        assert_eq!(cells["B1"], Value::String("Xin chào".to_owned()));
        assert_eq!(cells["C1"], Value::Bool(true));
        assert_eq!(cells["D1"], serde_json::json!(12.5));
        assert_eq!(cells["E1"], Value::String("😀".to_owned()));
        assert!(!cells.contains_key("F1"));
    }

    #[test]
    fn synthetic_xlsx_fixtures_pass_preflight() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
        let folder = root.join("examples/real_like");
        let mut count = 0;
        for entry in std::fs::read_dir(folder).unwrap() {
            let path = entry.unwrap().path();
            if path
                .extension()
                .is_some_and(|extension| extension == "xlsx")
            {
                let (result, cells) = load_xlsx(&path, false)
                    .unwrap_or_else(|error| panic!("{}: {error}", path.display()));
                assert!(!result.sheets.is_empty());
                assert!(!cells.is_empty(), "{} has no sheets", path.display());
                assert!(
                    cells.values().any(|sheet| !sheet.is_empty()),
                    "{} has no readable cells",
                    path.display()
                );
                count += 1;
            }
        }
        assert_eq!(count, 9);
    }
}
