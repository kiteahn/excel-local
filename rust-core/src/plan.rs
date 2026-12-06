// Port of ai_client.infer_smart_plan and its heuristic helpers (R2).
//
// This is an EQUIVALENCE port, not a redesign: every branch, constant and
// ordering quirk of the Python implementation is mirrored so both engines
// return identical plan JSON for the same (prompt, source_columns,
// reference_columns). Python stays the reference implementation and the
// fallback. Hand-rolled pattern helpers replace the Python `re` module
// (not part of the approved crate set); difflib's SequenceMatcher is
// reimplemented below (inputs are column names, far below the 200-char
// autojunk threshold, so junk handling never engages).

use crate::{is_py_space, trim_py, AppError};
use serde_json::{json, Map, Value};
use std::collections::{HashMap, HashSet};
use unicode_normalization::UnicodeNormalization;

// ---------------------------------------------------------------------------
// Text helpers mirroring ai_client.py
// ---------------------------------------------------------------------------

fn nfc(s: &str) -> String {
    s.nfc().collect()
}

fn nfc_lower(s: &str) -> String {
    lower(strip(&nfc(s)))
}

fn lower(s: &str) -> String {
    s.to_lowercase()
}

fn strip(s: &str) -> &str {
    trim_py(s)
}

/// Category Mn (nonspacing marks). Python's strip_accents drops every Mn
/// char after NFD; Vietnamese only ever produces marks in U+0300..U+036F,
/// and the other blocks below cover the remaining combining ranges that
/// can appear in practice. Documented R2 boundary.
fn is_mn(c: char) -> bool {
    matches!(c as u32, 0x0300..=0x036F | 0x0483..=0x0489 | 0x0591..=0x05BD | 0x05BF | 0x05C1..=0x05C2
        | 0x05C4..=0x05C7 | 0x0610..=0x061A | 0x064B..=0x065F | 0x0670 | 0x06D6..=0x06DC
        | 0x06DF..=0x06E4 | 0x06E7..=0x06E8 | 0x06EA..=0x06ED | 0x1AB0..=0x1AFF | 0x1DC0..=0x1DFF
        | 0x20D0..=0x20FF | 0xFE00..=0xFE0F | 0xFE20..=0xFE2F)
}

fn strip_accents(text: &str) -> String {
    if text.is_empty() {
        return String::new();
    }
    let nfd: String = text.nfd().collect();
    let kept: String = nfd
        .chars()
        .filter(|c| !is_mn(*c))
        .collect::<String>()
        .replace('đ', "d")
        .replace('Đ', "D");
    kept.nfc().collect()
}

/// clean_col_key: strip_accents, collapse [\s_.-]+ to one space, strip, lower.
fn clean_col_key(text: &str) -> String {
    let unaccented = strip_accents(text);
    let mut out = String::with_capacity(unaccented.len());
    let mut in_run = false;
    for c in unaccented.chars() {
        if is_py_space(c) || matches!(c, '_' | '.' | '-') {
            if !in_run {
                out.push(' ');
                in_run = true;
            }
        } else {
            out.push(c);
            in_run = false;
        }
    }
    lower(strip(&out))
}

fn is_word_char(c: char) -> bool {
    c.is_alphanumeric() || c == '_'
}

fn is_boundary(chars: &[char], pos: usize) -> bool {
    let before = pos > 0 && is_word_char(chars[pos - 1]);
    let at = pos < chars.len() && is_word_char(chars[pos]);
    before != at
}

/// Python re.search(r'\b{needle}\b', haystack) with a literal needle.
fn word_boundary_contains(haystack: &str, needle: &str) -> bool {
    if needle.is_empty() {
        return false;
    }
    let h: Vec<char> = haystack.chars().collect();
    let n: Vec<char> = needle.chars().collect();
    if n.len() > h.len() {
        return false;
    }
    for start in 0..=(h.len() - n.len()) {
        if h[start..start + n.len()] == n[..] && is_boundary(&h, start) && is_boundary(&h, start + n.len()) {
            return true;
        }
    }
    false
}

fn char_len(s: &str) -> usize {
    s.chars().count()
}

/// First maximal element by char length (Python max(..., key=len) keeps
/// the first maximum on ties).
fn max_by_len<'a, I: Iterator<Item = &'a String>>(items: I) -> Option<&'a String> {
    let mut best: Option<&String> = None;
    for it in items {
        if best.map_or(true, |b| char_len(it) > char_len(b)) {
            best = Some(it);
        }
    }
    best
}

// ---------------------------------------------------------------------------
// Vietnamese synonym groups (verbatim from ai_client.VIETNAMESE_SYNONYMS)
// ---------------------------------------------------------------------------

const SYNONYM_GROUPS: &[&[&str]] = &[
    &["mã", "ma", "mssv", "mã sinh viên", "ma sinh vien", "mã sv", "ma sv", "masv", "mã số", "ma so", "mã học sinh", "ma hoc sinh", "mã hs", "ma hs", "mã học viên", "mã hv", "mã hồ sơ", "ma ho so", "mã định danh", "sbd", "số báo danh", "so bao danh", "id"],
    &["stt", "số thứ tự", "so thu tu", "thứ tự", "thu tu", "seq", "no"],
    &["họ tên", "ho ten", "họ và tên", "ho va ten", "tên", "ten", "tên sinh viên", "ten sinh vien", "họ và chữ lót", "tên học sinh", "họ tên sv", "họ và tên đệm"],
    &["quê quán", "que quan", "nơi sinh", "noi sinh", "quê", "que", "tỉnh", "tinh", "thành phố", "thanh pho", "tỉnh/tp", "địa chỉ", "dia chi", "hộ khẩu", "tỉnh thành", "nguyên quán"],
    &["học phí", "hoc phi", "tiền", "tien", "số tiền", "so tien", "tiền học", "tien hoc", "lệ phí", "le phi", "số tiền phải nộp", "tiền nộp", "kinh phí", "kinh phi", "thành tiền", "thanh tien", "chi phí", "chi phi", "thu học phí", "tổng tiền"],
    &["khoa", "viện", "phòng ban", "ban", "đơn vị", "bộ môn", "trường"],
    &["ngành", "chuyên ngành", "ngành học", "chương trình đào tạo"],
    &["lớp", "lop", "lớp học", "lop hoc", "lớp sinh hoạt", "lớp học phần", "khóa học", "nhóm", "nhom", "tổ", "to", "chi đoàn"],
    &["điểm", "diem", "điểm thi", "diem thi", "điểm số", "diem so", "kết quả", "ket qua", "điểm tb", "diem tb", "điểm trung bình", "diem trung binh", "gpa", "điểm rèn luyện", "điểm tích lũy"],
    &["ngày sinh", "ngay sinh", "năm sinh", "nam sinh", "ngày tháng năm sinh", "sinh nhật", "ngày", "dob", "birthdate"],
    &["ghi chú", "ghi chu", "nhận xét", "nhan xet", "trạng thái", "trang thai", "đánh giá", "danh gia", "chú thích", "chu thich", "lưu ý", "luu y"],
    &["sđt", "sdt", "số điện thoại", "so dien thoai", "điện thoại", "dien thoai", "phone", "tel", "di động"],
    &["email", "thư điện tử", "hòm thư", "mail", "email sv"],
    &["giới tính", "gioi tinh", "phái", "phai", "nam/nữ", "gender", "sex"],
];

fn find_synonym_match(candidate: &str, valid_columns: &[String]) -> Option<String> {
    if candidate.is_empty() || valid_columns.is_empty() {
        return None;
    }
    let cand_lower = lower(strip(candidate));
    let cand_c = clean_col_key(candidate);
    // Pass 1: direct group membership.
    for group in SYNONYM_GROUPS {
        if group.contains(&cand_lower.as_str()) || group.contains(&cand_c.as_str()) {
            for col in valid_columns {
                let col_lower = lower(strip(col));
                let col_c = clean_col_key(col);
                if group.contains(&col_lower.as_str()) || group.contains(&col_c.as_str()) {
                    return Some(col.clone());
                }
            }
        }
    }
    // Pass 2: word-boundary occurrence of a group term (len >= 3).
    for group in SYNONYM_GROUPS {
        let in_group = |text_lower: &str, text_c: &str| -> bool {
            group.iter().filter(|item| char_len(item) >= 3).any(|item| {
                *item == text_lower
                    || *item == text_c
                    || word_boundary_contains(text_lower, item)
                    || word_boundary_contains(text_c, item)
            })
        };
        if in_group(&cand_lower, &cand_c) {
            for col in valid_columns {
                let col_lower = lower(strip(col));
                let col_c = clean_col_key(col);
                if in_group(&col_lower, &col_c) {
                    return Some(col.clone());
                }
            }
        }
    }
    None
}

// ---------------------------------------------------------------------------
// difflib.SequenceMatcher ratio + get_close_matches (n=1, cutoff=0.5)
// ---------------------------------------------------------------------------

fn find_longest_match(
    a: &[char],
    alo: usize,
    ahi: usize,
    b: &[char],
    blo: usize,
    bhi: usize,
    b2j: &HashMap<char, Vec<usize>>,
) -> (usize, usize, usize) {
    let mut best = (alo, blo, 0usize);
    let mut j2len: HashMap<usize, usize> = HashMap::new();
    for i in alo..ahi {
        let mut newj2len: HashMap<usize, usize> = HashMap::new();
        if let Some(js) = b2j.get(&a[i]) {
            for &j in js {
                if j < blo {
                    continue;
                }
                if j >= bhi {
                    break;
                }
                let k = if j == 0 { 1 } else { j2len.get(&(j - 1)).copied().unwrap_or(0) + 1 };
                newj2len.insert(j, k);
                if k > best.2 {
                    best = (i + 1 - k, j + 1 - k, k);
                }
            }
        }
        j2len = newj2len;
    }
    best
}

fn matching_blocks_total(a: &[char], b: &[char]) -> usize {
    let mut b2j: HashMap<char, Vec<usize>> = HashMap::new();
    for (j, ch) in b.iter().enumerate() {
        b2j.entry(*ch).or_default().push(j);
    }
    fn recurse(
        a: &[char],
        b: &[char],
        alo: usize,
        ahi: usize,
        blo: usize,
        bhi: usize,
        b2j: &HashMap<char, Vec<usize>>,
    ) -> usize {
        let (i, j, k) = find_longest_match(a, alo, ahi, b, blo, bhi, b2j);
        if k == 0 {
            return 0;
        }
        let mut total = k;
        if alo < i && blo < j {
            total += recurse(a, b, alo, i, blo, j, b2j);
        }
        if i + k < ahi && j + k < bhi {
            total += recurse(a, b, i + k, ahi, j + k, bhi, b2j);
        }
        total
    }
    recurse(a, b, 0, a.len(), 0, b.len(), &b2j)
}

fn seq_ratio(a_s: &str, b_s: &str) -> f64 {
    let a: Vec<char> = a_s.chars().collect();
    let b: Vec<char> = b_s.chars().collect();
    if a.is_empty() && b.is_empty() {
        return 1.0;
    }
    if a.is_empty() || b.is_empty() {
        return 0.0;
    }
    let m = matching_blocks_total(&a, &b);
    2.0 * m as f64 / (a.len() + b.len()) as f64
}

fn get_close_match(word: &str, possibilities: &[String]) -> Option<String> {
    let mut best: Option<(f64, &String)> = None;
    for x in possibilities {
        let r = seq_ratio(word, x);
        if r >= 0.5 {
            let better = match best {
                None => true,
                Some((br, bx)) => r > br || (r == br && x.as_str() > bx.as_str()),
            };
            if better {
                best = Some((r, x));
            }
        }
    }
    best.map(|(_, x)| x.clone())
}

/// fuzzy_match_column: the five layers of ai_client.fuzzy_match_column.
fn fuzzy_match_column(candidate: &str, valid_columns: &[String]) -> String {
    if candidate.is_empty() || valid_columns.iter().any(|c| c == candidate) {
        return candidate.to_string();
    }
    let cand_lower = nfc_lower(candidate);
    for col in valid_columns {
        if nfc_lower(col) == cand_lower {
            return col.clone();
        }
    }
    let cand_c = clean_col_key(candidate);
    for col in valid_columns {
        let col_c = clean_col_key(col);
        if cand_c == col_c || cand_c.replace(' ', "") == col_c.replace(' ', "") {
            return col.clone();
        }
    }
    if let Some(syn) = find_synonym_match(candidate, valid_columns) {
        return syn;
    }
    for col in valid_columns {
        if char_len(&cand_lower) >= 2 && lower(col).contains(&cand_lower) {
            return col.clone();
        }
    }
    for col in valid_columns {
        let c_low = lower(strip(col));
        if char_len(&c_low) >= 3 && cand_lower.contains(&c_low) && (char_len(&c_low) as f64) / (char_len(&cand_lower) as f64) >= 0.5 {
            return col.clone();
        }
    }
    if let Some(m) = get_close_match(candidate, valid_columns) {
        return m;
    }
    candidate.to_string()
}

// ---------------------------------------------------------------------------
// Plan construction helpers
// ---------------------------------------------------------------------------

fn plan_of(pairs: Vec<(&str, Value)>) -> Value {
    let mut m = Map::new();
    for (k, v) in pairs {
        m.insert(k.to_string(), v);
    }
    Value::Object(m)
}

fn s(v: &str) -> Value {
    Value::String(v.to_string())
}

fn clarify(message: String) -> Value {
    plan_of(vec![
        ("action", s("clarify")),
        ("key", s("")),
        ("value", s("")),
        ("ref_key", s("")),
        ("ref_value", s("")),
        ("message", Value::String(message)),
    ])
}

fn contains_any(haystack: &str, needles: &[&str]) -> bool {
    needles.iter().any(|n| haystack.contains(n))
}

/// Python truthiness for an optional string: None and '' are both falsy.
fn truthy(v: &Option<String>) -> bool {
    v.as_deref().map_or(false, |x| !x.is_empty())
}

// ---------------------------------------------------------------------------
// extract_requested_columns
// ---------------------------------------------------------------------------

fn extract_requested_columns(prompt: &str, source_columns: &[String], target: Option<&str>) -> Vec<String> {
    let p_lower = lower(strip(prompt));
    let markers = ["chỉ lấy", "lấy ra", "lấy riêng", "bao gồm", "gồm", "trích xuất", "cột", "thông tin gồm", "gom lại", "chỉ cần lấy", "lấy tên", "lấy mssv"];
    if !contains_any(&p_lower, &markers) {
        return Vec::new();
    }
    let (is_team_focus, is_solo_focus) = match target {
        Some("don") => (false, true),
        Some("doi") => (true, false),
        _ => {
            let has_team = contains_any(&p_lower, &["đội", "team", "tv1", "thành viên 1"]);
            let has_don = contains_any(&p_lower, &["đơn", "cá nhân"]);
            if has_don && !has_team {
                (false, true)
            } else if has_team && !has_don {
                (true, false)
            } else {
                (false, true)
            }
        }
    };
    fn find_col(source_columns: &[String], keys: &[&str], prefer: Option<&str>, avoid: Option<&str>) -> Option<String> {
        let cands: Vec<&String> = source_columns
            .iter()
            .filter(|c| keys.iter().any(|k| lower(c).contains(k)))
            .collect();
        if cands.is_empty() {
            return None;
        }
        if let Some(p) = prefer {
            let pl = lower(p);
            if let Some(c) = cands.iter().find(|c| lower(c).contains(&pl)) {
                return Some((*c).clone());
            }
        }
        if let Some(a) = avoid {
            let al = lower(a);
            if let Some(c) = cands.iter().find(|c| !lower(c).contains(&al)) {
                return Some((*c).clone());
            }
        }
        Some(cands[0].clone())
    }
    let mut matched: Vec<String> = Vec::new();
    let mut push_unique = |matched: &mut Vec<String>, c: Option<String>| {
        if let Some(c) = c {
            if !matched.contains(&c) {
                matched.push(c);
            }
        }
    };
    if is_team_focus && contains_any(&p_lower, &["tên đội", "mỗi đội", "các đội", "đội", "team"]) {
        let c = find_col(source_columns, &["tên đội"], None, None);
        push_unique(&mut matched, c);
    }
    if contains_any(&p_lower, &["mssv", "mã sinh viên", "mã sv", "ma so"]) {
        let c = find_col(
            source_columns,
            &["mssv", "mã sinh viên"],
            if is_team_focus { Some("tv1") } else { None },
            if is_solo_focus { Some("tv") } else { None },
        );
        push_unique(&mut matched, c);
    }
    if contains_any(&p_lower, &["họ tên", "họ và tên", "tên"]) {
        let c = find_col(
            source_columns,
            &["họ và tên", "họ tên"],
            if is_team_focus { Some("tv1") } else { None },
            if is_solo_focus { Some("tv") } else { None },
        );
        push_unique(&mut matched, c);
    }
    if contains_any(&p_lower, &["sdt", "sđt", "điện thoại", "liên lạc", "zalo", "liên hệ", "phone"]) {
        let c = find_col(
            source_columns,
            &["số điện thoại", "sdt", "zalo", "liên hệ"],
            if is_team_focus { Some("tv1") } else { None },
            if is_solo_focus { Some("tv") } else { None },
        );
        push_unique(&mut matched, c);
    }
    for c in source_columns {
        let c_clean = lower(strip(c));
        if char_len(&c_clean) > 2 && p_lower.contains(&c_clean) && !matched.contains(c) {
            if is_solo_focus && c_clean.contains("tv") {
                continue;
            }
            if is_team_focus && !(c_clean.contains("tv") || c_clean.contains("đội")) {
                continue;
            }
            matched.push(c.clone());
        }
    }
    matched
}

// ---------------------------------------------------------------------------
// _qa_clarify_plan (section 1)
// ---------------------------------------------------------------------------

fn qa_clarify_plan(p_lower: &str, source_columns: &[String], reference_columns: &[String]) -> Option<Value> {
    if contains_any(p_lower, &["tại sao", "vì sao", "nguyên nhân"])
        && contains_any(p_lower, &["#n/a", "lỗi", "không tìm thấy", "na"])
    {
        return Some(clarify(
            "Lỗi #N/A (Not Available) trong Excel thường do 3 nguyên nhân chính:\n1. Khóa tra cứu không tồn tại trong danh mục tham chiếu.\n2. Khác biệt kiểu dữ liệu giữa 2 bảng (ví dụ: một bên là số 123, một bên là chuỗi \"123\").\n3. Dữ liệu có khoảng trắng thừa vô hình ở đầu/cuối mã.\n💡 Giải pháp: Dùng nút \"🧹 Chuẩn hóa chuỗi\" trước để làm sạch cột khóa, sau đó thực hiện đối chiếu.".to_string(),
        ));
    }
    if p_lower.contains("bao nhiêu cột") || p_lower.contains("số cột") || p_lower.contains("danh sách cột") {
        let src_cols_str = if source_columns.is_empty() { "Chưa có".to_string() } else { source_columns.join(", ") };
        let ref_cols_str = if !reference_columns.is_empty() {
            format!("\nBảng danh mục có {} cột: {}", reference_columns.len(), reference_columns.join(", "))
        } else {
            String::new()
        };
        return Some(clarify(format!(
            "Bảng nguồn hiện có {} cột: {}.{}\nBạn muốn thực hiện thao tác gì với các cột này?",
            source_columns.len(),
            src_cols_str,
            ref_cols_str
        )));
    }
    if contains_any(p_lower, &["hướng dẫn", "làm thế nào", "cách dùng", "cách sử dụng", "trợ giúp", "giúp gì", "chức năng gì"]) {
        return Some(clarify(
            "Trợ lý Excel hỗ trợ 4 nghiệp vụ tự động hóa an toàn:\n1. 🎯 Lọc & Trích xuất (Filter): Lọc dữ liệu từ 1 file đơn lẻ theo từ khóa (cán sự, lớp trưởng...), điều kiện số (>= 8.0) hoặc không trống (KHÔNG CẦN file đối chiếu).\n2. 🔍 Đối chiếu (Lookup): Tự động điền thông tin từ danh mục sang bảng nguồn theo khóa (VLOOKUP / INDEX-MATCH).\n3. 💰 Tổng hợp (Summary): Tính tổng tiền, học phí, điểm số theo từng lớp/khoa/nhóm.\n4. 🧹 Làm sạch (Clean): Xóa khoảng trắng thừa và chuẩn hóa tiếng Việt Unicode NFC.\n💡 Mẹo: Bạn có thể bấm các nút \"Gợi ý nhanh\" phía trên ô nhập để tạo lệnh mẫu nhanh chóng!".to_string(),
        ));
    }
    if contains_any(p_lower, &["vẽ biểu đồ", "chart", "xóa dòng trùng", "xóa trùng", "sắp xếp", "sort"]) {
        return Some(clarify(
            "Hệ thống hiện tập trung vào 4 nghiệp vụ bảng tính cốt lõi có kiểm chứng số học: Đối chiếu khóa, Tổng hợp theo nhóm, Lọc & Trích xuất dữ liệu từ 1 file đơn lẻ, và Làm sạch chuỗi.\nĐể bảo toàn dữ liệu gốc, hệ thống không tự xóa dòng trùng (chỉ đánh dấu KHOA_TRUNG để bạn rà soát). Biểu đồ và sắp xếp sẽ có ở bản kế tiếp.".to_string(),
        ));
    }
    None
}

// ---------------------------------------------------------------------------
// _verify_plan
// ---------------------------------------------------------------------------

fn verify_plan(p_lower: &str, source_columns: &[String], reference_columns: &[String]) -> Option<Value> {
    let markers = ["kiểm chứng", "kiểm tra dữ liệu", "kiểm tra file", "kiểm tra xem", "xác nhận thông tin", "xác nhận dữ liệu", "so khớp", "có khớp", "có đúng không", "đúng hay không", "sai lệch", "đối chiếu kiểm tra"];
    if !contains_any(p_lower, &markers) {
        return None;
    }
    if reference_columns.is_empty() {
        return Some(clarify(
            "Kiểm chứng cần có file đối chiếu.\nVui lòng chọn và nạp file ở khung \"File đối chiếu / Danh mục\" (ở bên dưới), sau đó bấm Đề xuất lại.".to_string(),
        ));
    }
    let mut ref_by_norm: HashMap<String, String> = HashMap::new();
    for rc in reference_columns {
        ref_by_norm.entry(clean_col_key(rc)).or_insert_with(|| rc.clone());
    }
    let common: Vec<&String> = source_columns
        .iter()
        .filter(|sc| ref_by_norm.contains_key(&clean_col_key(sc)))
        .collect();
    let skip = ["stt", "số thứ tự", "no", "seq"];
    let mut key_pair: Option<(&String, String)> = None;
    for sc in &common {
        let low_full = lower(strip(sc));
        if skip.contains(&low_full.as_str()) {
            continue;
        }
        if p_lower.contains(&format!("theo cột {low_full}"))
            || p_lower.contains(&format!("theo {low_full}"))
            || p_lower.contains(&format!("khóa {low_full}"))
        {
            key_pair = Some((sc, ref_by_norm[&clean_col_key(sc)].clone()));
            break;
        }
    }
    if key_pair.is_none() {
        for sc in &common {
            if !skip.contains(&lower(strip(sc)).as_str()) {
                key_pair = Some((sc, ref_by_norm[&clean_col_key(sc)].clone()));
                break;
            }
        }
    }
    let (key_src, key_ref) = match key_pair {
        None => {
            return Some(clarify(
                "Không tìm thấy cột chung nào giữa file gốc và file đối chiếu để làm khóa kiểm chứng. Hai file cần ít nhất một cột khóa giống nhau (ví dụ Mã SV).".to_string(),
            ));
        }
        Some((a, b)) => (a.clone(), b),
    };
    let mut compare: Vec<&String> = common.iter().filter(|sc| sc.as_str() != key_src.as_str()).cloned().collect();
    let mentioned: Vec<&String> = compare
        .iter()
        .filter(|sc| p_lower.contains(&lower(strip(sc))))
        .cloned()
        .collect();
    if !mentioned.is_empty() {
        compare = mentioned;
    }
    compare.truncate(20);
    if compare.is_empty() {
        return Some(plan_of(vec![
            ("action", s("clarify")),
            ("key", s(&key_src)),
            ("value", s("")),
            ("ref_key", s(&key_ref)),
            ("ref_value", s("")),
            ("message", s("Hai file chỉ có cột khóa chung, chưa có cột dữ liệu nào giống nhau để kiểm chứng. Hãy chọn các cột có cùng tên ở cả hai file.")),
        ]));
    }
    let compare_names: Vec<&str> = compare.iter().map(|c| c.as_str()).collect();
    Some(plan_of(vec![
        ("action", s("verify")),
        ("key", s(&key_src)),
        ("value", s("")),
        ("ref_key", s(&key_ref)),
        ("ref_value", s("")),
        ("selected_columns", Value::String(compare_names.join(", "))),
        ("message", Value::String(format!(
            "Kiểm chứng file gốc theo khóa '{}', so sánh các cột: {}.",
            key_src,
            compare_names.join(", ")
        ))),
    ]))
}

// ---------------------------------------------------------------------------
// _summary_plan (section 3)
// ---------------------------------------------------------------------------

/// re.sub(r'[\(\[\{].*?[\)\]\}]', '', name): drop bracketed segments.
fn clean_cname(name: &str) -> String {
    let chars: Vec<char> = name.chars().collect();
    let mut out: Vec<char> = Vec::new();
    let mut i = 0;
    while i < chars.len() {
        let c = chars[i];
        if matches!(c, '(' | '[' | '{') {
            let mut j = i + 1;
            let mut closed = false;
            while j < chars.len() {
                if matches!(chars[j], ')' | ']' | '}') {
                    closed = true;
                    break;
                }
                if chars[j] == '\n' {
                    break; // '.' does not match newline in Python re
                }
                j += 1;
            }
            if closed {
                i = j + 1;
                continue;
            }
            out.push(c);
            i += 1;
        } else {
            out.push(c);
            i += 1;
        }
    }
    let collected: String = out.into_iter().collect();
    lower(strip(&collected))
}

fn summary_plan(p_lower: &str, source_columns: &[String]) -> Option<Value> {
    if contains_any(p_lower, &["dưới trung bình", "trên trung bình", "duoi trung binh", "tren trung binh"])
        && contains_any(p_lower, &["những", "nào", "xem", "ai ", "liệt kê", "loc"])
    {
        return None;
    }
    let p_no_country = p_lower.replace("cộng hòa", "").replace("cong hoa", "");
    let explicit_summary = contains_any(
        &p_no_country,
        &["tổng", "cộng", "tính tổng", "thống kê", "bao nhiêu", "đếm", "sum", "count", "trung bình", "trung binh", "bình quân", "binh quan", "average"],
    );
    let has_so_luong = p_no_country.contains("số lượng");
    if has_so_luong && !explicit_summary {
        let has_filter_cue = contains_any(
            p_lower,
            &["lọc", "filter", "trích xuất", "lấy ra", "lấy riêng", "tách riêng", "chỉ lấy"],
        );
        if has_filter_cue || find_numeric_condition(p_lower).is_some() {
            return None;
        }
    }
    let is_summary = explicit_summary || has_so_luong;
    if !is_summary {
        return None;
    }
    let mut group_col: Option<String> = None;
    let mut val_col: Option<String> = None;
    // 1. Explicit prefix phrases; last match wins (no break in Python).
    for sc in source_columns {
        let sc_low = lower(strip(sc));
        let sc_clean = clean_cname(&sc_low);
        let group_phrases = [
            format!("theo {sc_low}"), format!("theo {sc_clean}"), format!("từng {sc_low}"), format!("từng {sc_clean}"),
            format!("mỗi {sc_low}"), format!("mỗi {sc_clean}"), format!("nhóm {sc_low}"), format!("nhóm {sc_clean}"),
        ];
        let val_phrases = [
            format!("tổng {sc_low}"), format!("tổng {sc_clean}"), format!("cộng {sc_low}"), format!("cộng {sc_clean}"),
            format!("tính {sc_low}"), format!("tính {sc_clean}"), format!("tính tổng {sc_low}"), format!("tính tổng {sc_clean}"),
        ];
        if group_phrases.iter().any(|w| p_lower.contains(w.as_str())) {
            group_col = Some(sc.clone());
        } else if val_phrases.iter().any(|w| p_lower.contains(w.as_str())) {
            val_col = Some(sc.clone());
        }
    }
    // 2. Column names mentioned in the prompt, by semantic category.
    for sc in source_columns {
        let sc_low = lower(strip(sc));
        let sc_clean = clean_cname(&sc_low);
        if !truthy(&group_col) && (p_lower.contains(&sc_clean) || p_lower.contains(&sc_low)) {
            if contains_any(&sc_low, &["kho", "lớp", "khoa", "nhóm", "phòng", "đơn vị", "ngành", "bộ môn", "danh mục", "loại"]) {
                group_col = Some(sc.clone());
            }
        }
        if !truthy(&val_col) && (p_lower.contains(&sc_clean) || p_lower.contains(&sc_low)) {
            if contains_any(&sc_low, &["tiền", "phí", "điểm", "lượng", "lương", "thu nhập", "có mặt", "ngày công", "số ngày", "số buổi", "giá"])
                && !contains_any(&sc_low, &["hạng mục", "loại", "tên", "mã"])
            {
                val_col = Some(sc.clone());
            }
        }
    }
    // 3. Semantic fallbacks.
    if !truthy(&group_col) {
        for sc in source_columns {
            let sc_low = lower(strip(sc));
            if contains_any(&sc_low, &["lớp", "khoa", "nhóm", "phòng", "đơn vị", "ngành", "bộ môn", "kho", "chi nhánh", "khu vực", "danh mục", "loại"]) {
                group_col = Some(sc.clone());
                break;
            }
        }
        if !truthy(&group_col) {
            // Python: find_synonym_match(...) or (source_columns[0] if any
            // else '') — and '' is falsy in the final truthiness check.
            let g = find_synonym_match("nhóm", source_columns)
                .or_else(|| source_columns.first().cloned())
                .unwrap_or_default();
            if !g.is_empty() {
                group_col = Some(g);
            }
        }
    }
    if !truthy(&val_col) {
        for sc in source_columns {
            let sc_low = lower(strip(sc));
            if contains_any(&sc_low, &["số tiền", "thành tiền", "học phí", "tiền", "lương", "thu nhập", "số lượng", "điểm", "đơn giá"])
                && !contains_any(&sc_low, &["hạng mục", "loại", "tên", "mã", "ghi chú"])
            {
                val_col = Some(sc.clone());
                break;
            }
        }
        if !truthy(&val_col) {
            for sc in source_columns {
                let sc_low = lower(strip(sc));
                if contains_any(&sc_low, &["tiền", "phí", "học phí", "điểm", "lương", "thu nhập", "số lượng", "thành tiền"]) {
                    val_col = Some(sc.clone());
                    break;
                }
            }
        }
        if !truthy(&val_col) {
            val_col = find_synonym_match("tiền", source_columns).or_else(|| find_synonym_match("điểm", source_columns));
        }
    }
    if truthy(&group_col) && !truthy(&val_col) && contains_any(&p_no_country, &["đếm", "số lượng", "bao nhiêu", "count"]) {
        let g = group_col.as_ref().unwrap();
        return Some(plan_of(vec![
            ("action", s("summary")),
            ("key", s(g)),
            ("value", s("")),
            ("ref_key", s("")),
            ("ref_value", s("")),
            ("agg", s("count")),
            ("lenient_numbers", Value::Bool(true)),
            ("message", Value::String(format!("Đếm số dòng theo từng nhóm '{g}'."))),
        ]));
    }
    if truthy(&group_col) && truthy(&val_col) {
        let (g, v) = (group_col.as_ref().unwrap(), val_col.as_ref().unwrap());
        if g != v {
            let has_avg = contains_any(p_lower, &["trung bình", "trung binh", "bình quân", "binh quan", "average"]);
            let has_sum = contains_any(&p_no_country, &["tính tổng", "tổng số", "tổng cộng", "cộng tổng"]);
            let agg = if has_avg && !has_sum { "avg" } else { "sum" };
            let message = if agg == "avg" {
                format!("Tính trung bình cột '{v}' theo từng nhóm '{g}'.")
            } else {
                format!("Tính tổng cột '{v}' theo từng nhóm '{g}'.")
            };
            return Some(plan_of(vec![
                ("action", s("summary")),
                ("key", s(g)),
                ("value", s(v)),
                ("ref_key", s("")),
                ("ref_value", s("")),
                ("agg", s(agg)),
                ("lenient_numbers", Value::Bool(true)),
                ("message", Value::String(message)),
            ]));
        }
    }
    None
}

// ---------------------------------------------------------------------------
// _clean_plan (section 4)
// ---------------------------------------------------------------------------

fn clean_plan(p_lower: &str, source_columns: &[String]) -> Option<Value> {
    let is_clean = contains_any(p_lower, &["làm sạch", "chuẩn hóa", "khoảng trắng", "dấu cách", "clean", "trim"]);
    if !is_clean {
        return None;
    }
    let mut clean_col: Option<String> = None;
    let exact: Vec<&String> = source_columns
        .iter()
        .filter(|sc| p_lower.contains(&lower(strip(sc))))
        .collect();
    if !exact.is_empty() {
        clean_col = max_by_len(exact.into_iter()).cloned();
    }
    if !truthy(&clean_col) {
        let mut scored: Vec<(usize, usize, &String)> = Vec::new();
        for sc in source_columns {
            let lowered = lower(strip(sc));
            let words: Vec<&str> = lowered.split_whitespace().filter(|w| char_len(w) >= 3).collect();
            let score = words.iter().filter(|w| p_lower.contains(**w)).count();
            if score > 0 {
                scored.push((score, char_len(sc), sc));
            }
        }
        // Python sort(reverse=True) on (score, len, name) tuples.
        scored.sort_by(|a, b| b.0.cmp(&a.0).then(b.1.cmp(&a.1)).then(b.2.cmp(a.2)));
        if !scored.is_empty() && (scored.len() == 1 || scored[0].0 > scored[1].0) {
            clean_col = Some(scored[0].2.clone());
        }
    }
    if !truthy(&clean_col) {
        clean_col = find_synonym_match("tên", source_columns)
            .or_else(|| source_columns.first().cloned());
    }
    if let Some(cc) = clean_col {
        if !cc.is_empty() {
            return Some(plan_of(vec![
                ("action", s("clean")),
                ("key", s(&cc)),
                ("value", s("")),
                ("ref_key", s("")),
                ("ref_value", s("")),
                ("message", Value::String(format!(
                    "Làm sạch khoảng trắng thừa và chuẩn hóa Unicode cột '{cc}'."
                ))),
            ]));
        }
    }
    None
}

// ---------------------------------------------------------------------------
// _filter_plan family (section 5)
// ---------------------------------------------------------------------------

fn filter_plan_of(key: &str, value: &str, req_cols_str: &str, message: String) -> Value {
    plan_of(vec![
        ("action", s("filter")),
        ("key", s(key)),
        ("value", s(value)),
        ("ref_key", s(req_cols_str)),
        ("selected_columns", s(req_cols_str)),
        ("message", Value::String(message)),
    ])
}

fn filter_registration_plan(prompt: &str, p_lower: &str, source_columns: &[String]) -> Option<Value> {
    let mut reg_col: Option<&String> = None;
    for sc in source_columns {
        if contains_any(&lower(sc), &["hình thức", "loại đăng ký", "đăng ký"]) {
            reg_col = Some(sc);
            break;
        }
    }
    let reg_col = reg_col?;
    if !contains_any(p_lower, &["đơn", "team", "đội", "tv1"]) {
        return None;
    }
    let has_don = contains_any(p_lower, &["đăng ký đơn", "đơn", "cá nhân"]);
    let has_team = contains_any(p_lower, &["đăng ký team", "đăng ký đội", "team", "đội", "tv1"]);
    // Python: p_lower.find('đơn') -> -1 when 'cá nhân' triggered has_don
    // without 'đơn' appearing; -1 wins every comparison. Mirror that.
    let idx_don = if has_don { p_lower.find("đơn").map(|i| i as i64).unwrap_or(-1) } else { 9999 };
    let mut idx_team: i64 = 9999;
    for w in ["team", "đội", "tv1"] {
        if let Some(i) = p_lower.find(w) {
            idx_team = idx_team.min(i as i64);
        }
    }
    if !has_team && idx_team == 9999 {
        // Python: team_indices empty -> idx_team stays 9999 sentinel.
    }
    if has_don && idx_don <= idx_team {
        let cols_target = extract_requested_columns(prompt, source_columns, Some("don"));
        let cols_str = if !cols_target.is_empty() {
            cols_target.join(", ")
        } else if source_columns.iter().any(|c| c == "MSSV" || c == "Họ và tên") {
            "MSSV, Họ và tên, Số điện thoại / Zalo".to_string()
        } else {
            String::new()
        };
        let mut msg = format!("Lọc người Đăng ký Đơn theo cột '{reg_col}'");
        if !cols_str.is_empty() {
            msg += &format!(", trích xuất các cột: {cols_str}.");
        }
        if has_team {
            msg += " (Mẹo: Sau khi xuất kết quả này, bạn có thể lọc tiếp nhóm Đội/TV1).";
        }
        return Some(filter_plan_of(reg_col, "Đơn", &cols_str, msg));
    } else if has_team {
        let cols_target = extract_requested_columns(prompt, source_columns, Some("doi"));
        let cols_str = if !cols_target.is_empty() {
            cols_target.join(", ")
        } else if source_columns.iter().any(|c| c.contains("TV1")) {
            "Tên đội, TV1 - Họ và tên, TV1 - MSSV".to_string()
        } else {
            String::new()
        };
        let mut msg = format!("Lọc người Đăng ký theo Đội theo cột '{reg_col}'");
        if !cols_str.is_empty() {
            msg += &format!(", trích xuất các cột: {cols_str}.");
        }
        return Some(filter_plan_of(reg_col, "Đội", &cols_str, msg));
    }
    None
}

fn filter_officer_plan(p_lower: &str, source_columns: &[String], req_cols_str: &str) -> Option<Value> {
    let is_can_su = contains_any(p_lower, &["cán sự", "lớp trưởng", "tổ trưởng", "bí thư", "ban cán sự", "chức vụ", "chức danh"]);
    if !is_can_su {
        return None;
    }
    let mut filter_col: Option<String> = None;
    for sc in source_columns {
        let sc_low = lower(strip(sc));
        if contains_any(&sc_low, &["chức vụ", "chức danh", "vai trò", "vị trí", "nhiệm vụ", "cán sự"]) {
            filter_col = Some(sc.clone());
            break;
        }
    }
    if !truthy(&filter_col) {
        filter_col = find_synonym_match("chức vụ", source_columns);
    }
    if !truthy(&filter_col) {
        for sc in source_columns {
            if p_lower.contains(&lower(strip(sc))) {
                filter_col = Some(sc.clone());
                break;
            }
        }
    }
    if !truthy(&filter_col) && !source_columns.is_empty() {
        filter_col = Some(source_columns[0].clone());
    }
    // Python leaves filter_col=None for empty source columns: the plan
    // key is then None and the message renders 'None'. Mirror exactly.
    let filter_col_disp = filter_col.clone().unwrap_or_else(|| "None".to_string());
    let canonical = "lớp trưởng, tổ trưởng, bí thư, phó bí thư, lớp phó, thủ quỹ, cán sự";
    let filter_val = if contains_any(p_lower, &["cán sự", "ban cán sự"]) {
        canonical.to_string()
    } else {
        let roles = ["lớp trưởng", "tổ trưởng", "bí thư", "phó bí thư", "lớp phó", "thủ quỹ", "cán sự", "chi hội trưởng", "ủy viên"];
        let found: Vec<&str> = roles.iter().filter(|r| p_lower.contains(**r)).cloned().collect();
        if found.is_empty() { canonical.to_string() } else { found.join(", ") }
    };
    let mut msg = format!("Lọc danh sách các cán sự ({filter_val}) theo cột '{filter_col_disp}'.");
    if !req_cols_str.is_empty() {
        msg += &format!(" Trích xuất các cột: {req_cols_str}.");
    }
    let mut plan = filter_plan_of(&filter_col_disp, &filter_val, req_cols_str, msg);
    if filter_col.is_none() {
        plan["key"] = Value::Null;
    }
    Some(plan)
}

/// The numeric-condition regex of _filter_numeric_plan, hand-rolled:
/// ([><!=]=?|\blớn hơn hoặc bằng\b|...|\btừ\b|\btrên\b|\bdưới\b)\s*([0-9]+(?:[\.,][0-9]+)?)
fn find_numeric_condition(p_lower: &str) -> Option<(String, String)> {
    let chars: Vec<char> = p_lower.chars().collect();
    let word_ops = ["lớn hơn hoặc bằng", "nhỏ hơn hoặc bằng", "lớn hơn", "nhỏ hơn", "từ", "trên", "dưới"];
    let starts_with = |pos: usize, pat: &str| -> bool {
        let p: Vec<char> = pat.chars().collect();
        pos + p.len() <= chars.len() && chars[pos..pos + p.len()] == p[..]
    };
    for pos in 0..chars.len() {
        let mut op: Option<String> = None;
        let mut after = pos;
        let c = chars[pos];
        if matches!(c, '>' | '<' | '!' | '=') {
            let mut txt = c.to_string();
            after = pos + 1;
            if after < chars.len() && chars[after] == '=' {
                txt.push('=');
                after += 1;
            }
            op = Some(txt);
        } else {
            for w in word_ops {
                if starts_with(pos, w) && is_boundary(&chars, pos) && is_boundary(&chars, pos + char_len(w)) {
                    op = Some(w.to_string());
                    after = pos + char_len(w);
                    break;
                }
            }
        }
        let op = match op {
            Some(o) => o,
            None => continue,
        };
        // \s* then the number
        let mut p = after;
        while p < chars.len() && is_py_space(chars[p]) {
            p += 1;
        }
        let num_start = p;
        while p < chars.len() && chars[p].is_ascii_digit() {
            p += 1;
        }
        if p == num_start {
            continue;
        }
        if p + 1 < chars.len() && matches!(chars[p], '.' | ',') && chars[p + 1].is_ascii_digit() {
            p += 1;
            while p < chars.len() && chars[p].is_ascii_digit() {
                p += 1;
            }
        }
        let num: String = chars[num_start..p].iter().collect();
        return Some((op, num));
    }
    None
}

fn filter_numeric_plan(p_lower: &str, source_columns: &[String], req_cols_str: &str) -> Option<Value> {
    let (op_text, num_val) = find_numeric_condition(p_lower)?;
    let num_clean = num_val.replace(',', ".");
    let op = if op_text.contains("lớn hơn hoặc bằng") || op_text.contains("từ") {
        ">=".to_string()
    } else if op_text.contains("nhỏ hơn hoặc bằng") {
        "<=".to_string()
    } else if op_text.contains("lớn hơn") || op_text.contains("trên") {
        ">".to_string()
    } else if op_text.contains("nhỏ hơn") || op_text.contains("dưới") {
        "<".to_string()
    } else {
        op_text.clone()
    };
    let mentioned: Vec<&String> = source_columns
        .iter()
        .filter(|sc| p_lower.contains(&lower(strip(sc))))
        .collect();
    let mut filter_col: Option<String> = None;
    if !mentioned.is_empty() {
        filter_col = max_by_len(mentioned.into_iter()).cloned();
    } else {
        for sc in source_columns {
            let sc_low = lower(strip(sc));
            if contains_any(&sc_low, &["điểm", "tiền", "học phí", "lương", "số lượng"]) {
                filter_col = Some(sc.clone());
                break;
            }
        }
    }
    if !truthy(&filter_col) && !source_columns.is_empty() {
        filter_col = Some(source_columns[0].clone());
    }
    let filter_col_disp = filter_col.clone().unwrap_or_else(|| "None".to_string());
    let filter_val = format!("{op} {num_clean}");
    let mut msg = format!("Lọc các dòng có '{filter_col_disp}' {filter_val}.");
    if !req_cols_str.is_empty() {
        msg += &format!(" Trích xuất các cột: {req_cols_str}.");
    }
    let mut plan = filter_plan_of(&filter_col_disp, &filter_val, req_cols_str, msg);
    if filter_col.is_none() {
        plan["key"] = Value::Null;
    }
    Some(plan)
}

fn is_value_char(c: char) -> bool {
    // [A-Za-z0-9_\-À-ỹ\s] with À-ỹ = U+00C0..=U+1EF9
    c.is_ascii_alphanumeric() || c == '_' || c == '-' || (0x00C0..=0x1EF9).contains(&(c as u32)) || is_py_space(c)
}

/// 5d's trailing-value regex: {sc_low}\s*(?:là|=|\:)?\s*([class]+)
fn capture_after_column(p_lower: &str, sc_low: &str) -> Option<String> {
    let chars: Vec<char> = p_lower.chars().collect();
    let needle: Vec<char> = sc_low.chars().collect();
    // An empty needle is legal: Python's pattern then matches at the
    // first position whose tail succeeds (whitespace-only column names).
    if needle.len() > chars.len() {
        return None;
    }
    for start in 0..=(chars.len() - needle.len()) {
        if chars[start..start + needle.len()] != needle[..] {
            continue;
        }
        let mut pos = start + needle.len();
        // Variant A: optional (là|=|:) present.
        let mut p = pos;
        while p < chars.len() && is_py_space(chars[p]) {
            p += 1;
        }
        let mut q = p;
        let mut consumed_marker = false;
        if q + 1 < chars.len() && chars[q] == 'l' && chars[q + 1] == 'à' {
            q += 2;
            consumed_marker = true;
        } else if q < chars.len() && (chars[q] == '=' || chars[q] == ':') {
            q += 1;
            consumed_marker = true;
        }
        if consumed_marker {
            while q < chars.len() && is_py_space(chars[q]) {
                q += 1;
            }
            let cap_start = q;
            while q < chars.len() && is_value_char(chars[q]) {
                q += 1;
            }
            if q > cap_start {
                return Some(chars[cap_start..q].iter().collect());
            }
        }
        // Variant B: no marker group.
        let mut q = pos;
        while q < chars.len() && is_py_space(chars[q]) {
            q += 1;
        }
        let cap_start = q;
        while q < chars.len() && is_value_char(chars[q]) {
            q += 1;
        }
        if q > cap_start {
            return Some(chars[cap_start..q].iter().collect());
        }
        pos = start + 1;
        let _ = pos;
    }
    None
}

fn is_class_char(c: char) -> bool {
    // [a-zà-ỹ]: a-z plus U+00E0..=U+1EF9
    c.is_ascii_lowercase() || (0x00E0..=0x1EF9).contains(&(c as u32))
}

/// \blớp\s+([a-zà-ỹ]{1,12}\d[\w-]*)
fn class_match(p_lower: &str) -> Option<String> {
    let chars: Vec<char> = p_lower.chars().collect();
    for start in 0..chars.len() {
        if !(chars[start] == 'l' && start + 2 < chars.len() && chars[start + 1] == 'ớ' && chars[start + 2] == 'p') {
            continue;
        }
        if !is_boundary(&chars, start) {
            continue;
        }
        let mut p = start + 3;
        let space_start = p;
        while p < chars.len() && is_py_space(chars[p]) {
            p += 1;
        }
        if p == space_start {
            continue;
        }
        // {1,12} greedy with backtracking so a digit follows.
        let mut run = 0;
        while run < 12 && p + run < chars.len() && is_class_char(chars[p + run]) {
            run += 1;
        }
        let mut found: Option<String> = None;
        for take in (1..=run).rev() {
            let dpos = p + take;
            if dpos < chars.len() && chars[dpos].is_ascii_digit() {
                let mut q = dpos + 1;
                while q < chars.len() && (is_word_char(chars[q]) || chars[q] == '-') {
                    q += 1;
                }
                found = Some(chars[p..q].iter().collect());
                break;
            }
        }
        if found.is_some() {
            return found;
        }
    }
    None
}

/// (?:của|cho)\s+(khách(?:\s+[a-z0-9à-ỹ]+)?) -> group 1
fn customer_match(p_lower: &str) -> Option<String> {
    let chars: Vec<char> = p_lower.chars().collect();
    let starts = |pos: usize, pat: &str| -> bool {
        let pv: Vec<char> = pat.chars().collect();
        pos + pv.len() <= chars.len() && chars[pos..pos + pv.len()] == pv[..]
    };
    for pos in 0..chars.len() {
        let kw_len = if starts(pos, "của") {
            3
        } else if starts(pos, "cho") {
            3
        } else {
            continue;
        };
        let mut p = pos + kw_len;
        let sp = p;
        while p < chars.len() && is_py_space(chars[p]) {
            p += 1;
        }
        if p == sp || !starts(p, "khách") {
            continue;
        }
        let cap_start = p;
        p += 5; // 'khách' is 5 chars
        // Optional (\s+[a-z0-9à-ỹ]+)
        let mut q = p;
        let sp2 = q;
        while q < chars.len() && is_py_space(chars[q]) {
            q += 1;
        }
        if q > sp2 {
            let run_start = q;
            while q < chars.len() && (chars[q].is_ascii_lowercase() || chars[q].is_ascii_digit() || (0x00E0..=0x1EF9).contains(&(chars[q] as u32))) {
                q += 1;
            }
            if q > run_start {
                p = q;
            }
        }
        return Some(chars[cap_start..p].iter().collect());
    }
    None
}

/// (?:nhân viên|nhân sự|người lao động)\s+([a-zà-ỹ][a-zà-ỹ\s]{1,40})$
fn dept_match(p_lower: &str) -> Option<String> {
    let chars: Vec<char> = p_lower.chars().collect();
    let keywords = ["nhân viên", "nhân sự", "người lao động"];
    let starts = |pos: usize, pat: &str| -> bool {
        let pv: Vec<char> = pat.chars().collect();
        pos + pv.len() <= chars.len() && chars[pos..pos + pv.len()] == pv[..]
    };
    for pos in 0..chars.len() {
        for kw in keywords {
            if !starts(pos, kw) {
                continue;
            }
            let rest = pos + char_len(kw);
            // \s+ : at least one py-space, then capture must start at the
            // first non-space char (any other split fails the first-char
            // class or the \s+ itself).
            let mut p = rest;
            while p < chars.len() && is_py_space(chars[p]) {
                p += 1;
            }
            if p == rest || p >= chars.len() {
                continue;
            }
            let cap_len = chars.len() - p;
            if !(2..=41).contains(&cap_len) {
                continue;
            }
            if !is_class_char(chars[p]) {
                continue;
            }
            if chars[p..].iter().all(|&c| is_class_char(c) || is_py_space(c)) {
                return Some(chars[p..].iter().collect());
            }
        }
    }
    None
}

fn filter_plan(prompt: &str, p_lower: &str, source_columns: &[String]) -> Option<Value> {
    let is_filter = contains_any(
        p_lower,
        &["lọc", "filter", "trích xuất", "lấy ra", "lấy riêng", "tách riêng", "cán sự", "lớp trưởng", "tổ trưởng", "bí thư", "thủ quỹ", "chỉ lấy", "danh sách các", "danh sách", "danh sách ban cán sự", "những ai", "đăng ký đơn", "đăng ký team", "đăng ký đội"],
    );
    if !is_filter {
        return None;
    }
    let req_cols = extract_requested_columns(prompt, source_columns, None);
    let req_cols_str = req_cols.join(", ");
    if let Some(p) = filter_registration_plan(prompt, p_lower, source_columns) {
        return Some(p);
    }
    if let Some(p) = filter_officer_plan(p_lower, source_columns, &req_cols_str) {
        return Some(p);
    }
    if let Some(p) = filter_numeric_plan(p_lower, source_columns, &req_cols_str) {
        return Some(p);
    }
    let mut filter_col: Option<String> = None;
    let mut filter_val = String::new();
    // 5d: first column named in the prompt.
    for sc in source_columns {
        let sc_low = lower(strip(sc));
        if p_lower.contains(&sc_low) {
            if let Some(raw) = capture_after_column(p_lower, &sc_low) {
                let mut val_cand = strip(&raw).to_string();
                for stop_w in ["và", "để", "xong", "lấy", "rồi", "vào"] {
                    let wrapped = format!(" {val_cand} ");
                    if wrapped.contains(&format!(" {stop_w} ")) {
                        val_cand = strip(val_cand.split(stop_w).next().unwrap_or("")).to_string();
                    }
                }
                if !val_cand.is_empty() {
                    filter_val = val_cand;
                }
            }
            filter_col = Some(sc.clone());
            break;
        }
    }
    // 5d-bis: value shapes mapped to categorical columns.
    let mut has_status_word = false;
    if !truthy(&filter_col) {
        let status_words = ["không có mặt", "vắng mặt", "vắng", "có mặt", "đi muộn", "đi trễ", "nghỉ phép", "nghỉ", "chưa hoàn thành", "hoàn thành", "chờ duyệt", "đã duyệt", "chưa thanh toán", "đã thanh toán", "chưa giao", "đang giao", "đã giao", "đã hủy"];
        has_status_word = contains_any(p_lower, &status_words);
        let status_col = source_columns
            .iter()
            .find(|sc| contains_any(&lower(sc), &["trạng thái", "tình trạng", "tình hình"]))
            .cloned();
        if let Some(sc) = &status_col {
            for w in status_words {
                if p_lower.contains(w) {
                    filter_col = Some(sc.clone());
                    filter_val = w.to_string();
                    break;
                }
            }
        }
        if !truthy(&filter_col) {
            if let Some(cm) = class_match(p_lower) {
                if let Some(cc) = source_columns.iter().find(|sc| lower(sc).contains("lớp")) {
                    filter_col = Some(cc.clone());
                    filter_val = cm;
                }
            }
        }
        if !truthy(&filter_col) && contains_any(p_lower, &["khách", "người mua"]) {
            if let Some(cc) = source_columns.iter().find(|sc| lower(sc).contains("khách")) {
                if let Some(cm) = customer_match(p_lower) {
                    filter_col = Some(cc.clone());
                    filter_val = strip(&cm).to_string();
                }
            }
        }
        if !truthy(&filter_col) {
            let dept_col = source_columns
                .iter()
                .find(|sc| contains_any(&lower(sc), &["phòng ban", "bộ phận", "đơn vị"]))
                .cloned();
            if let Some(dc) = dept_col {
                if let Some(dm) = dept_match(p_lower) {
                    let dept_val: String = dm
                        .trim_matches(|c| matches!(c, ' ' | '.' | ',' | ';'))
                        .to_string();
                    if !dept_val.is_empty() {
                        filter_col = Some(dc);
                        filter_val = dept_val;
                    }
                }
            }
        }
    }
    if truthy(&filter_col) {
        let fc = filter_col.as_ref().unwrap();
        let mut fv = filter_val.clone();
        if fv.is_empty() {
            fv = "*".to_string();
        } else if matches!(lower(strip(&fv)).as_str(), "khác rỗng" | "không rỗng") {
            fv = "*".to_string();
        }
        let mut msg = format!("Lọc dữ liệu bảng nguồn theo cột '{fc}' với điều kiện '{fv}'.");
        if !req_cols_str.is_empty() {
            msg += &format!(" Trích xuất các cột: {req_cols_str}.");
        }
        return Some(filter_plan_of(fc, &fv, &req_cols_str, msg));
    }
    // 5e: generic single-file fallback.
    if has_status_word {
        return None;
    }
    if !source_columns.is_empty() {
        let mut fc: Option<String> = None;
        for sc in source_columns {
            if contains_any(&lower(sc), &["chức vụ", "trạng thái", "tình trạng", "loại", "lớp", "khoa", "phòng ban", "bộ phận", "nhóm"]) {
                fc = Some(sc.clone());
                break;
            }
        }
        let fc = fc.unwrap_or_else(|| source_columns[0].clone());
        let mut msg = format!("Lọc các dòng theo cột '{fc}' (bỏ dòng trống).");
        if !req_cols_str.is_empty() {
            msg += &format!(" Trích xuất các cột: {req_cols_str}.");
        }
        return Some(filter_plan_of(&fc, "*", &req_cols_str, msg));
    }
    None
}

// ---------------------------------------------------------------------------
// _lookup_plan family (section 2)
// ---------------------------------------------------------------------------

/// Match a phrase whose words are joined by \s+ (each gap >= 1 space),
/// starting exactly at `pos`. Returns the end position.
fn match_phrase(chars: &[char], pos: usize, phrase: &str) -> Option<usize> {
    let words: Vec<&str> = phrase.split(' ').collect();
    let mut p = pos;
    for (i, w) in words.iter().enumerate() {
        if i > 0 {
            let sp = p;
            while p < chars.len() && is_py_space(chars[p]) {
                p += 1;
            }
            if p == sp {
                return None;
            }
        }
        let wv: Vec<char> = w.chars().collect();
        if p + wv.len() > chars.len() || chars[p..p + wv.len()] != wv[..] {
            return None;
        }
        p += wv.len();
    }
    Some(p)
}

fn is_token_char(c: char) -> bool {
    !is_py_space(c) && c != ',' && c != ';'
}

/// (?:phrases)\s+(?:cột\s+)?([^\s,;]+) — the _lookup_dest_column regex.
fn dest_column_capture(p_lower: &str) -> Option<String> {
    let chars: Vec<char> = p_lower.chars().collect();
    let phrases = ["áp lên", "áp vào", "ghi đè lên", "đè lên", "điền vào", "cập nhật vào", "ghi vào", "vào", "sang", "lên", "thay cho"];
    for pos in 0..chars.len() {
        for phrase in phrases {
            let after_phrase = match match_phrase(&chars, pos, phrase) {
                Some(e) => e,
                None => continue,
            };
            let mut p = after_phrase;
            let sp = p;
            while p < chars.len() && is_py_space(chars[p]) {
                p += 1;
            }
            if p == sp {
                continue;
            }
            // Variant A: (?:cột\s+) present.
            if let Some(after_col) = match_phrase(&chars, p, "cột") {
                let mut q = after_col;
                let sp2 = q;
                while q < chars.len() && is_py_space(chars[q]) {
                    q += 1;
                }
                if q > sp2 {
                    let cap_start = q;
                    while q < chars.len() && is_token_char(chars[q]) {
                        q += 1;
                    }
                    if q > cap_start {
                        return Some(chars[cap_start..q].iter().collect());
                    }
                }
            }
            // Variant B: no cột group.
            let cap_start = p;
            let mut q = p;
            while q < chars.len() && is_token_char(chars[q]) {
                q += 1;
            }
            if q > cap_start {
                return Some(chars[cap_start..q].iter().collect());
            }
        }
    }
    None
}

fn lookup_dest_column(p_lower: &str, source_columns: &[String]) -> Option<String> {
    let cand_dest = strip(&dest_column_capture(p_lower)?).to_string();
    for sc in source_columns {
        if lower(strip(sc)) == cand_dest || clean_col_key(sc) == clean_col_key(&cand_dest) {
            if !sc.is_empty() {
                return Some(sc.clone());
            }
        }
    }
    for sc in source_columns {
        let sc_low = lower(strip(sc));
        if sc_low.starts_with(&format!("{cand_dest} "))
            || format!(" {sc_low} ").contains(&format!(" {cand_dest} "))
            || sc_low.ends_with(&format!(" {cand_dest}"))
        {
            return Some(sc.clone());
        }
    }
    let fm = fuzzy_match_column(&cand_dest, source_columns);
    if !fm.is_empty() && source_columns.contains(&fm) {
        return Some(fm);
    }
    for sc in source_columns {
        let sc_clean = clean_col_key(sc);
        let cand_clean = clean_col_key(&cand_dest);
        if !cand_clean.is_empty() && (sc_clean.contains(&cand_clean) || cand_clean.contains(&sc_clean)) {
            return Some(sc.clone());
        }
    }
    None
}

/// (?:lấy|kéo|điền|chèn|bổ sung)\s+(?:cột\s+|giá trị\s+)?(tokens{1,4} lazy)\s+(stop|$)
fn value_column_capture(p_lower: &str) -> Option<String> {
    let chars: Vec<char> = p_lower.chars().collect();
    let verbs = ["lấy", "kéo", "điền", "chèn", "bổ sung"];
    let stops = ["ở", "từ", "trong", "sang", "vào", "lên", "áp", "theo"];
    let starts = |pos: usize, pat: &str| -> bool {
        let pv: Vec<char> = pat.chars().collect();
        pos + pv.len() <= chars.len() && chars[pos..pos + pv.len()] == pv[..]
    };
    for pos in 0..chars.len() {
        for verb in verbs {
            let after_verb = match match_phrase(&chars, pos, verb) {
                Some(e) => e,
                None => continue,
            };
            let mut p = after_verb;
            let sp = p;
            while p < chars.len() && is_py_space(chars[p]) {
                p += 1;
            }
            if p == sp {
                continue;
            }
            // Optional group variants: present (cột / giá trị), then absent.
            let mut starts_list: Vec<usize> = Vec::new();
            if let Some(after_col) = match_phrase(&chars, p, "cột") {
                let mut q = after_col;
                let sp2 = q;
                while q < chars.len() && is_py_space(chars[q]) {
                    q += 1;
                }
                if q > sp2 {
                    starts_list.push(q);
                }
            }
            if starts_list.is_empty() {
                if let Some(after_gt) = match_phrase(&chars, p, "giá trị") {
                    let mut q = after_gt;
                    let sp2 = q;
                    while q < chars.len() && is_py_space(chars[q]) {
                        q += 1;
                    }
                    if q > sp2 {
                        starts_list.push(q);
                    }
                }
            }
            starts_list.push(p);
            for cap_start in starts_list {
                // Lazy token expansion 1..=4.
                let mut tok_end = cap_start;
                let mut tokens = 0;
                loop {
                    let ts = tok_end;
                    while tok_end < chars.len() && is_token_char(chars[tok_end]) {
                        tok_end += 1;
                    }
                    if tok_end == ts {
                        break;
                    }
                    tokens += 1;
                    // After this token: \s+ then stop word or end.
                    let mut q = tok_end;
                    let sp3 = q;
                    while q < chars.len() && is_py_space(chars[q]) {
                        q += 1;
                    }
                    if q > sp3 && (q >= chars.len() || stops.iter().any(|w| starts(q, w))) {
                        return Some(chars[cap_start..tok_end].iter().collect());
                    }
                    if tokens >= 4 || q >= chars.len() || q == sp3 {
                        break;
                    }
                    tok_end = q;
                }
            }
        }
    }
    None
}

fn lookup_value_column(p_lower: &str, reference_columns: &[String]) -> Option<String> {
    let mut target_val: Option<String> = None;
    if let Some(cand_raw) = value_column_capture(p_lower) {
        let cand_val = strip(&cand_raw).to_string();
        let exact_vals: Vec<&String> = reference_columns
            .iter()
            .filter(|rc| lower(strip(rc)) == cand_val || clean_col_key(rc) == clean_col_key(&cand_val))
            .collect();
        if !exact_vals.is_empty() {
            target_val = Some(exact_vals[0].clone());
        } else {
            for rc in reference_columns {
                if find_synonym_match(&cand_val, std::slice::from_ref(rc)).is_some() {
                    target_val = Some(rc.clone());
                    break;
                }
            }
        }
    }
    if target_val.is_none() {
        for rc in reference_columns {
            let rc_low = lower(strip(rc));
            let phrases = [
                format!("{rc_low} ở file danh mục"), format!("{rc_low} từ file danh mục"), format!("{rc_low} trong file danh mục"),
                format!("{rc_low} ở danh mục"), format!("{rc_low} từ danh mục"), format!("{rc_low} trong danh mục"),
                format!("lấy {rc_low}"), format!("kéo {rc_low}"), format!("điền {rc_low}"), format!("bổ sung {rc_low}"),
            ];
            if phrases.iter().any(|ph| p_lower.contains(ph.as_str())) {
                target_val = Some(rc.clone());
                break;
            }
        }
    }
    target_val
}

/// (?:theo|dựa vào|khóa|khớp|bằng)\s+(?:cột\s+)?(token) — lazy single token.
fn key_capture(p_lower: &str) -> Option<String> {
    let chars: Vec<char> = p_lower.chars().collect();
    let prefixes = ["theo", "dựa vào", "khóa", "khớp", "bằng"];
    for pos in 0..chars.len() {
        for prefix in prefixes {
            let after = match match_phrase(&chars, pos, prefix) {
                Some(e) => e,
                None => continue,
            };
            let mut p = after;
            let sp = p;
            while p < chars.len() && is_py_space(chars[p]) {
                p += 1;
            }
            if p == sp {
                continue;
            }
            let mut starts_list = Vec::new();
            if let Some(after_col) = match_phrase(&chars, p, "cột") {
                let mut q = after_col;
                let sp2 = q;
                while q < chars.len() && is_py_space(chars[q]) {
                    q += 1;
                }
                if q > sp2 {
                    starts_list.push(q);
                }
            }
            starts_list.push(p);
            for cap_start in starts_list {
                let mut q = cap_start;
                while q < chars.len() && is_token_char(chars[q]) {
                    q += 1;
                }
                if q > cap_start {
                    return Some(chars[cap_start..q].iter().collect());
                }
            }
        }
    }
    None
}

fn lookup_shared_key(p_lower: &str, avail_src: &[String], avail_ref: &[String]) -> Option<(String, String)> {
    fn exact_key(cols: &[String], name: &str) -> Option<String> {
        for col in cols {
            if lower(strip(col)) == name || clean_col_key(col) == clean_col_key(name) {
                return Some(col.clone());
            }
        }
        None
    }
    let mut explicit_key: Option<String> = None;
    let mut all_key_cols: Vec<String> = Vec::new();
    for c in avail_src.iter().chain(avail_ref.iter()) {
        if !all_key_cols.contains(c) {
            all_key_cols.push(c.clone());
        }
    }
    for prefix in ["theo cột ", "dựa vào cột ", "khóa ", "khớp ", "bằng ", "theo ", "dựa vào "] {
        let matches: Vec<&String> = all_key_cols
            .iter()
            .filter(|col| p_lower.contains(&format!("{prefix}{}", lower(strip(col)))))
            .collect();
        if !matches.is_empty() {
            explicit_key = max_by_len(matches.into_iter()).cloned();
            break;
        }
    }
    let cand_k = explicit_key
        .filter(|k| !k.is_empty())
        .or_else(|| key_capture(p_lower).map(|c| strip(&c).to_string()));
    let mut shared_key: Option<(String, String)> = None;
    if let Some(cand) = cand_k {
        let sk = exact_key(avail_src, &cand).or_else(|| {
            let fm = fuzzy_match_column(&cand, avail_src);
            if avail_src.contains(&fm) { Some(fm) } else { None }
        });
        let rk = exact_key(avail_ref, &cand).or_else(|| {
            let fm = fuzzy_match_column(&cand, avail_ref);
            if avail_ref.contains(&fm) { Some(fm) } else { None }
        });
        if truthy(&sk) && truthy(&rk) {
            shared_key = Some((sk.clone().unwrap(), rk.clone().unwrap()));
        } else if truthy(&sk) {
            let s = sk.as_ref().unwrap();
            if let Some(rm) = find_synonym_match(s, avail_ref) {
                if !rm.is_empty() {
                    shared_key = Some((s.clone(), rm));
                }
            }
        } else if truthy(&rk) {
            let r = rk.as_ref().unwrap();
            if let Some(sm) = find_synonym_match(r, avail_src) {
                if !sm.is_empty() {
                    shared_key = Some((sm, r.clone()));
                }
            }
        }
    }
    if shared_key.is_none() {
        let id_keywords = ["mã", "id", "mssv", "code", "số thẻ", "cccd", "cmnd", "sbd", "key"];
        let src_ids: Vec<&String> = avail_src
            .iter()
            .filter(|c| id_keywords.iter().any(|k| lower(strip(c)).contains(k)))
            .collect();
        let ref_ids: Vec<&String> = avail_ref
            .iter()
            .filter(|c| id_keywords.iter().any(|k| lower(strip(c)).contains(k)))
            .collect();
        if !src_ids.is_empty() && !ref_ids.is_empty() {
            let mut paired: Option<(String, String)> = None;
            'outer: for sid in &src_ids {
                for rid in &ref_ids {
                    if lower(strip(sid)) == lower(strip(rid)) {
                        paired = Some(((*sid).clone(), (*rid).clone()));
                        break 'outer;
                    }
                }
            }
            shared_key = paired.or_else(|| Some((src_ids[0].clone(), ref_ids[0].clone())));
        }
    }
    if shared_key.is_none() {
        'outer2: for sc in avail_src {
            for rc in avail_ref {
                if lower(strip(sc)) == lower(strip(rc)) {
                    shared_key = Some((sc.clone(), rc.clone()));
                    break 'outer2;
                }
            }
        }
    }
    if shared_key.is_none() {
        'outer3: for sc in avail_src {
            for rc in avail_ref {
                if find_synonym_match(sc, std::slice::from_ref(rc)).is_some() {
                    shared_key = Some((sc.clone(), rc.clone()));
                    break 'outer3;
                }
            }
        }
    }
    if shared_key.is_none() && !avail_src.is_empty() && !avail_ref.is_empty() {
        shared_key = Some((avail_src[0].clone(), avail_ref[0].clone()));
    }
    shared_key
}

/// áp\s+\S+\s+(?:lên|vào)\b
fn ap_pattern(p_lower: &str) -> bool {
    let chars: Vec<char> = p_lower.chars().collect();
    for pos in 0..chars.len() {
        if chars[pos] != 'á' {
            continue;
        }
        if let Some(after) = match_phrase(&chars, pos, "áp") {
            let mut p = after;
            let sp = p;
            while p < chars.len() && is_py_space(chars[p]) {
                p += 1;
            }
            if p == sp {
                continue;
            }
            let ts = p;
            while p < chars.len() && !is_py_space(chars[p]) {
                p += 1;
            }
            if p == ts {
                continue;
            }
            let sp2 = p;
            while p < chars.len() && is_py_space(chars[p]) {
                p += 1;
            }
            if p == sp2 {
                continue;
            }
            for w in ["lên", "vào"] {
                let wv: Vec<char> = w.chars().collect();
                if p + wv.len() <= chars.len()
                    && chars[p..p + wv.len()] == wv[..]
                    && is_boundary(&chars, p + wv.len())
                {
                    return true;
                }
            }
        }
    }
    false
}

fn lookup_plan(p_lower: &str, source_columns: &[String], reference_columns: &[String]) -> Option<Value> {
    let is_filter_intent = contains_any(
        p_lower,
        &["lọc", "filter", "trích xuất", "lấy ra", "lấy riêng", "tách riêng", "cán sự", "lớp trưởng", "tổ trưởng", "bí thư", "thủ quỹ", "chỉ lấy", "file đơn lẻ", "1 file", "đăng ký đơn", "đăng ký team", "đăng ký đội"],
    );
    let is_lookup = (!reference_columns.is_empty()
        && (contains_any(p_lower, &["đối chiếu", "tra cứu", "vlookup", "ghép", "điền", "kéo", "lấy", "bổ sung", "chèn", "áp lên", "áp vào"]) || ap_pattern(p_lower)))
        || (reference_columns.is_empty()
            && !is_filter_intent
            && contains_any(p_lower, &["đối chiếu", "tra cứu", "vlookup", "danh mục", "tham chiếu"]));
    if !is_lookup {
        return None;
    }
    if reference_columns.is_empty() {
        return Some(clarify(
            "Yêu cầu đối chiếu/tra cứu cần có file Danh mục tham chiếu.\nVui lòng chọn và nạp file ở khung \"File đối chiếu / Danh mục\" (ở bên dưới), sau đó bấm Đề xuất lại.".to_string(),
        ));
    }
    let target_dest = lookup_dest_column(p_lower, source_columns);
    let mut target_val = lookup_value_column(p_lower, reference_columns);
    let mut exclude_src: HashSet<String> = ["stt", "số thứ tự", "no", "seq"].iter().map(|x| x.to_string()).collect();
    let mut exclude_ref: HashSet<String> = exclude_src.clone();
    if truthy(&target_dest) {
        exclude_src.insert(target_dest.clone().unwrap());
    }
    if truthy(&target_val) {
        exclude_src.insert(target_val.clone().unwrap());
        exclude_ref.insert(target_val.clone().unwrap());
    }
    let avail_src: Vec<String> = source_columns
        .iter()
        .filter(|c| !exclude_src.contains(*c) && !exclude_src.contains(&lower(strip(c))))
        .cloned()
        .collect();
    let avail_ref: Vec<String> = reference_columns
        .iter()
        .filter(|c| !exclude_ref.contains(*c) && !exclude_ref.contains(&lower(strip(c))))
        .cloned()
        .collect();
    let shared_key = lookup_shared_key(p_lower, &avail_src, &avail_ref);
    if let Some((sk, rk)) = &shared_key {
        if !truthy(&target_val) {
            for rc in reference_columns {
                if rc != rk {
                    let rc_low = lower(strip(rc));
                    let word_hit = rc_low
                        .split_whitespace()
                        .filter(|w| char_len(w) >= 2)
                        .any(|w| p_lower.contains(w));
                    if p_lower.contains(&rc_low) || word_hit {
                        target_val = Some(rc.clone());
                        break;
                    }
                    if find_synonym_match(rc, &[p_lower.to_string()]).is_some() {
                        target_val = Some(rc.clone());
                        break;
                    }
                }
            }
            if !truthy(&target_val) {
                let non_keys: Vec<String> = reference_columns.iter().filter(|c| *c != rk).cloned().collect();
                target_val = find_synonym_match("tên", &non_keys).or_else(|| non_keys.first().cloned());
            }
        }
        if truthy(&target_val) {
            let tv = target_val.as_ref().unwrap();
            let dest_msg = if truthy(&target_dest) {
                format!(" vào cột '{}'", target_dest.as_ref().unwrap())
            } else {
                String::new()
            };
            return Some(plan_of(vec![
                ("action", s("lookup")),
                ("key", s(sk)),
                ("value", s(target_dest.as_deref().unwrap_or(""))),
                ("ref_key", s(rk)),
                ("ref_value", s(tv)),
                ("message", Value::String(format!(
                    "Đối chiếu cột '{sk}' với '{rk}' để lấy giá trị '{tv}' từ danh mục{dest_msg}."
                ))),
            ]));
        }
    }
    None
}

// ---------------------------------------------------------------------------
// infer_smart_plan + protocol entry
// ---------------------------------------------------------------------------

fn restore_col_expr(val: &str, restore: &HashMap<String, String>) -> String {
    if val.is_empty() {
        return String::new();
    }
    if let Some(orig) = restore.get(val) {
        return orig.clone();
    }
    if val.contains(", ") {
        return val
            .split(", ")
            .map(|p| restore.get(p).cloned().unwrap_or_else(|| p.to_string()))
            .collect::<Vec<String>>()
            .join(", ");
    }
    val.to_string()
}

fn restore_plan_columns(
    mut plan: Value,
    src_restore: &HashMap<String, String>,
    ref_restore: &HashMap<String, String>,
) -> Value {
    if let Some(obj) = plan.as_object_mut() {
        let is_filter = obj.get("action").and_then(Value::as_str) == Some("filter");
        for field in ["key", "value", "selected_columns"] {
            if let Some(val) = obj.get(field).and_then(Value::as_str).map(|s| s.to_string()) {
                obj.insert(field.to_string(), Value::String(restore_col_expr(&val, src_restore)));
            }
        }
        if let Some(val) = obj.get("ref_key").and_then(Value::as_str).map(|s| s.to_string()) {
            let map = if is_filter { src_restore } else { ref_restore };
            obj.insert("ref_key".to_string(), Value::String(restore_col_expr(&val, map)));
        }
        if let Some(val) = obj.get("ref_value").and_then(Value::as_str).map(|s| s.to_string()) {
            obj.insert("ref_value".to_string(), Value::String(restore_col_expr(&val, ref_restore)));
        }
    }
    plan
}

fn infer_smart_plan(prompt: &str, source_columns: &[String], reference_columns: &[String]) -> Option<Value> {
    let prompt_nfc = nfc(prompt);
    let p_lower = lower(strip(&prompt_nfc));
    let mut src_nfc = Vec::with_capacity(source_columns.len());
    let mut src_restore: HashMap<String, String> = HashMap::new();
    for orig in source_columns {
        let norm = nfc(orig);
        src_restore.entry(norm.clone()).or_insert_with(|| orig.clone());
        src_nfc.push(norm);
    }
    let mut ref_nfc = Vec::with_capacity(reference_columns.len());
    let mut ref_restore: HashMap<String, String> = HashMap::new();
    for orig in reference_columns {
        let norm = nfc(orig);
        ref_restore.entry(norm.clone()).or_insert_with(|| orig.clone());
        ref_nfc.push(norm);
    }

    if let Some(p) = qa_clarify_plan(&p_lower, &src_nfc, &ref_nfc) {
        return Some(restore_plan_columns(p, &src_restore, &ref_restore));
    }
    if let Some(p) = verify_plan(&p_lower, &src_nfc, &ref_nfc) {
        return Some(restore_plan_columns(p, &src_restore, &ref_restore));
    }
    if let Some(p) = lookup_plan(&p_lower, &src_nfc, &ref_nfc) {
        return Some(restore_plan_columns(p, &src_restore, &ref_restore));
    }
    if let Some(p) = summary_plan(&p_lower, &src_nfc) {
        return Some(restore_plan_columns(p, &src_restore, &ref_restore));
    }
    if let Some(p) = clean_plan(&p_lower, &src_nfc) {
        return Some(restore_plan_columns(p, &src_restore, &ref_restore));
    }
    if let Some(p) = filter_plan(&prompt_nfc, &p_lower, &src_nfc) {
        return Some(restore_plan_columns(p, &src_restore, &ref_restore));
    }
    None
}

fn str_array(params: &Value, key: &str) -> Result<Vec<String>, AppError> {
    match params.get(key) {
        None => Ok(Vec::new()),
        Some(Value::Array(items)) => {
            let mut out = Vec::new();
            for it in items {
                match it.as_str() {
                    Some(v) => out.push(v.to_string()),
                    None => {
                        return Err(AppError {
                            code: "bad_request",
                            message: format!("'{key}' must be an array of strings"),
                        })
                    }
                }
            }
            Ok(out)
        }
        Some(_) => Err(AppError {
            code: "bad_request",
            message: format!("'{key}' must be an array of strings"),
        }),
    }
}

pub fn infer_plan(params: &Value) -> Result<Value, AppError> {
    let prompt = params
        .get("prompt")
        .and_then(Value::as_str)
        .ok_or(AppError { code: "bad_request", message: "missing 'prompt'".into() })?;
    let source_columns = str_array(params, "source_columns")?;
    let reference_columns = str_array(params, "reference_columns")?;
    let plan = infer_smart_plan(prompt, &source_columns, &reference_columns);
    Ok(json!({ "plan": plan }))
}
