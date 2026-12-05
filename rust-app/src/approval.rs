use std::{
    fs::{self, File, OpenOptions},
    io::{Read, Write},
    path::{Path, PathBuf},
    sync::atomic::{AtomicU64, Ordering},
    time::{SystemTime, UNIX_EPOCH},
};

static REPORT_NONCE_SEQ: AtomicU64 = AtomicU64::new(0);

use chrono::Local;
use csv::WriterBuilder;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

use crate::domain::{
    Plan, Snapshot, ValidatedPlan, approval_token, run_verify, snapshot_digest, validate_plan,
};

/// Build the read-only `verify` preview used to calculate a bound approval
/// token. `output_directory` must already be resolved by the caller, matching
/// Python's `Path.resolve()` before `preview_plan` constructs its payload.
pub fn verify_preview(
    plan: &Plan,
    source: &Snapshot,
    reference: Option<&Snapshot>,
    export_pdf: bool,
    output_directory: &str,
) -> Result<Value, String> {
    let reference = reference.ok_or_else(|| "Thao tác verify cần file đối chiếu.".to_owned())?;
    let plan = match validate_plan(plan.clone(), source, Some(reference), false)? {
        ValidatedPlan::Ready(plan) => plan,
        ValidatedPlan::Clarify(_) => return Err("Yêu cầu chưa đủ rõ.".to_owned()),
    };
    if plan.action != "verify" {
        return Err("Preview Rust hiện chỉ hỗ trợ thao tác verify.".to_owned());
    }
    let checked = run_verify(source, reference, &plan)?;
    let columns = [
        "Dòng",
        "Khóa",
        "Cột",
        "Giá trị file gốc",
        "Giá trị file đối chiếu",
        "Kết quả",
    ];
    let samples: Vec<Value> = checked
        .issues
        .iter()
        .take(10)
        .map(|issue| {
            json!([
                issue.row,
                issue.key,
                issue.column,
                issue.source_value,
                issue.reference_value,
                issue.status
            ])
        })
        .collect();
    let snapshot_info = |snapshot: &Snapshot| {
        json!({
            "path": snapshot.path,
            "sheet": snapshot.sheet,
            "hash": snapshot.hash,
            "header_row": snapshot.header_row,
            "column_offset": snapshot.column_offset,
        })
    };
    let plan_json = plan_preview_payload(&plan);
    let mut preview = json!({
        "plan": plan_json,
        "source": snapshot_info(source),
        "reference": snapshot_info(reference),
        "export_pdf": export_pdf,
        "stats": checked.summary,
        "columns": columns,
        "sample_rows": samples,
        "formula_checks": 0,
        "output_directory": output_directory,
        "scope": "Chỉ đọc hai file, không sửa file gốc hay file đối chiếu; khi chấp nhận sẽ xuất báo cáo CSV vào thư mục kết quả.",
        "status": "Chưa thực hiện; kết quả dự kiến tính hoàn toàn bằng Python (không ghi qua Excel).",
    });
    let digest = snapshot_digest(source, Some(reference))?;
    preview["snapshot_digest"] = Value::String(digest);
    let token = approval_token(&preview)?;
    preview["approval_token"] = Value::String(token);
    Ok(preview)
}

pub fn simple_preview(
    plan: &Plan,
    source: &Snapshot,
    export_pdf: bool,
    output_directory: &str,
) -> Result<Value, String> {
    if !matches!(plan.action.as_str(), "clean" | "filter") {
        return Err("Rust preview hiện chỉ hỗ trợ clean và filter.".to_owned());
    }
    verify_input_hash(source)?;
    let plan = match validate_plan(plan.clone(), source, None, false)? {
        ValidatedPlan::Ready(plan) => plan,
        ValidatedPlan::Clarify(_) => return Err("Yêu cầu chưa đủ rõ.".to_owned()),
    };
    build_simple_preview(&plan, source, export_pdf, output_directory)
}

fn build_simple_preview(
    plan: &Plan,
    source: &Snapshot,
    export_pdf: bool,
    output_directory: &str,
) -> Result<Value, String> {
    let prepared = crate::prepare::prepare_clean_filter(source, &plan, "preview")?;
    let sheet = prepared
        .sheets
        .iter()
        .find(|sheet| sheet.name == prepared.result_name)
        .ok_or_else(|| "Không tạo được sheet kết quả dự kiến.".to_owned())?;
    let mut preview = json!({
        "plan": plan_preview_payload(plan),
        "source": snapshot_preview(source),
        "reference": Value::Null,
        "export_pdf": export_pdf,
        "stats": prepared.stats,
        "columns": sheet.rows.first().cloned().unwrap_or_default(),
        "sample_rows": sheet.rows.iter().skip(1).take(10).cloned().collect::<Vec<_>>(),
        "formula_checks": sheet.formulas.len(),
        "output_directory": output_directory,
        "scope": "Tạo workbook mới; thêm sheet kết quả, dữ liệu đối soát và kiểm tra. Giữ file gốc.",
        "status": "Chưa thực hiện; kết quả dự kiến tính bằng Python, sẽ đối soát bằng Excel sau khi chấp nhận.",
    });
    preview["snapshot_digest"] = Value::String(snapshot_digest(source, None)?);
    preview["approval_token"] = Value::String(approval_token(&preview)?);
    Ok(preview)
}

fn snapshot_preview(snapshot: &Snapshot) -> Value {
    json!({
        "path": snapshot.path,
        "sheet": snapshot.sheet,
        "hash": snapshot.hash,
        "header_row": snapshot.header_row,
        "column_offset": snapshot.column_offset,
    })
}

pub fn plan_preview_payload(plan: &Plan) -> Value {
    let mut payload = json!({
        "action": plan.action,
        "key": plan.key,
        "value": plan.value,
        "ref_key": plan.ref_key,
        "ref_value": plan.ref_value,
        "selected_columns": plan.selected_columns,
        "message": plan.message,
    });
    for (field, enabled) in [
        ("lenient_numbers", plan.lenient_numbers),
        ("allow_dates", plan.allow_dates),
        ("clean_output", plan.clean_output),
    ] {
        if enabled {
            payload[field] = Value::Bool(true);
        }
    }
    for (field, value) in [
        ("provider", plan.provider.as_str()),
        ("engine_used", plan.engine_used.as_str()),
        ("condition", plan.condition.as_str()),
    ] {
        if !value.is_empty() {
            payload[field] = Value::String(value.to_owned());
        }
    }
    if plan.agg != "sum" {
        payload["agg"] = Value::String(plan.agg.clone());
    }
    payload
}

/// Recalculate the same preview token and refuse stale or modified approvals.
pub fn require_verify_approval(
    plan: &Plan,
    source: &Snapshot,
    reference: Option<&Snapshot>,
    export_pdf: bool,
    output_directory: &str,
    submitted_token: &str,
) -> Result<(), String> {
    let preview = verify_preview(plan, source, reference, export_pdf, output_directory)?;
    let token = preview["approval_token"]
        .as_str()
        .ok_or_else(|| "Không tạo được token chấp nhận.".to_owned())?;
    if token == submitted_token {
        Ok(())
    } else {
        Err(
            "Thiếu chấp nhận hoặc bản xem trước đã đổi; cần kiểm tra kết quả dự kiến lại."
                .to_owned(),
        )
    }
}

/// Execute the read-only reconciliation after rechecking approval and input
/// hashes. The only files created are the requested CSV and JSON reports.
pub fn execute_verify(
    plan: &Plan,
    source: &Snapshot,
    reference: Option<&Snapshot>,
    export_pdf: bool,
    output_directory: &Path,
    submitted_token: &str,
) -> Result<Value, String> {
    let reference = reference.ok_or_else(|| "Thao tác verify cần file đối chiếu.".to_owned())?;
    let resolved_output = resolve_output_directory(output_directory)?;
    require_verify_approval(
        plan,
        source,
        Some(reference),
        export_pdf,
        &resolved_output.to_string_lossy(),
        submitted_token,
    )?;
    verify_input_hash(source)?;
    verify_input_hash(reference)?;

    let plan = match validate_plan(plan.clone(), source, Some(reference), false)? {
        ValidatedPlan::Ready(plan) => plan,
        ValidatedPlan::Clarify(_) => return Err("Yêu cầu chưa đủ rõ.".to_owned()),
    };
    let checked = run_verify(source, reference, &plan)?;
    verify_input_hash(source)?;
    verify_input_hash(reference)?;

    fs::create_dir_all(&resolved_output)
        .map_err(|error| format!("Không thể tạo thư mục kết quả: {error}"))?;
    let timestamp = Local::now().format("%Y%m%d-%H%M%S").to_string();
    let nonce = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|error| error.to_string())?
        .as_nanos();
    let seq = REPORT_NONCE_SEQ.fetch_add(1, Ordering::Relaxed);
    let material = format!("{nonce}:{seq}:{}:{}", std::process::id(), source.hash);
    let short = format!("{:x}", Sha256::digest(material.as_bytes()));
    let basename = format!("{timestamp}_verify_{}", &short[..8]);
    let csv_target = resolved_output.join(format!("{basename}.csv"));
    let json_target = resolved_output.join(format!("{basename}.json"));
    if csv_target.exists() || json_target.exists() {
        return Err("Tên báo cáo đã tồn tại; hãy chạy lại để tạo tên mới.".to_owned());
    }
    let csv_staging = resolved_output.join(format!(".{basename}.csv.partial"));
    let json_staging = resolved_output.join(format!(".{basename}.json.partial"));
    let result = (|| {
        write_verify_csv(&csv_staging, &checked)?;
        let report = verify_report(&checked, submitted_token, &plan, &csv_target, &csv_staging)?;
        write_json(&json_staging, &report)?;
        fs::rename(&csv_staging, &csv_target)
            .map_err(|error| format!("Không thể công bố báo cáo CSV: {error}"))?;
        if let Err(error) = fs::rename(&json_staging, &json_target) {
            let _ = fs::remove_file(&csv_target);
            return Err(format!("Không thể công bố báo cáo JSON: {error}"));
        }
        Ok(report)
    })();
    if result.is_err() {
        let _ = fs::remove_file(&csv_staging);
        let _ = fs::remove_file(&json_staging);
    }
    result
}

pub fn resolve_output_directory(path: &Path) -> Result<PathBuf, String> {
    if path.exists() {
        return path.canonicalize().map_err(|error| error.to_string());
    }
    let absolute = if path.is_absolute() {
        path.to_owned()
    } else {
        std::env::current_dir()
            .map_err(|error| error.to_string())?
            .join(path)
    };
    let mut normalized = PathBuf::new();
    for component in absolute.components() {
        match component {
            std::path::Component::CurDir => {}
            std::path::Component::ParentDir => {
                normalized.pop();
            }
            other => normalized.push(other.as_os_str()),
        }
    }
    Ok(normalized)
}

fn verify_input_hash(snapshot: &Snapshot) -> Result<(), String> {
    let mut file = File::open(&snapshot.path)
        .map_err(|_| "Không thể mở lại file đã đọc; hãy nạp lại file.".to_owned())?;
    let mut digest = Sha256::new();
    let mut buffer = [0u8; 64 * 1024];
    loop {
        let count = file.read(&mut buffer).map_err(|error| error.to_string())?;
        if count == 0 {
            break;
        }
        digest.update(&buffer[..count]);
    }
    let actual = format!("{:x}", digest.finalize());
    if actual == snapshot.hash {
        Ok(())
    } else {
        Err("File đã thay đổi sau khi đọc; nạp lại để kiểm tra kết quả dự kiến.".to_owned())
    }
}

fn write_verify_csv(path: &Path, checked: &crate::domain::VerifyResult) -> Result<(), String> {
    let file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)
        .map_err(|error| format!("Không tạo được báo cáo CSV: {error}"))?;
    let mut writer = WriterBuilder::new()
        .has_headers(false)
        .terminator(csv::Terminator::CRLF)
        .from_writer(file);
    writer
        .write_record([
            "Dòng",
            "Khóa",
            "Cột",
            "Giá trị file gốc",
            "Giá trị file đối chiếu",
            "Kết quả",
        ])
        .map_err(|error| error.to_string())?;
    for issue in &checked.issues {
        writer
            .write_record([
                issue.row.to_string(),
                issue.key.clone(),
                issue.column.clone(),
                issue.source_value.clone(),
                issue.reference_value.clone(),
                issue.status.clone(),
            ])
            .map_err(|error| error.to_string())?;
    }
    for key in &checked.extra_ref_keys {
        writer
            .write_record(["", key, "", "", "", "Chỉ có trong file đối chiếu"])
            .map_err(|error| error.to_string())?;
    }
    writer.flush().map_err(|error| error.to_string())?;
    let mut file = writer
        .into_inner()
        .map_err(|error| error.into_error().to_string())?;
    file.flush().map_err(|error| error.to_string())?;
    file.sync_all().map_err(|error| error.to_string())?;
    drop(file);
    let bytes = fs::read(path).map_err(|error| error.to_string())?;
    let mut with_bom = b"\xef\xbb\xbf".to_vec();
    with_bom.extend_from_slice(&bytes);
    fs::write(path, with_bom).map_err(|error| error.to_string())
}

fn verify_report(
    checked: &crate::domain::VerifyResult,
    submitted_token: &str,
    plan: &Plan,
    target: &Path,
    csv_file: &Path,
) -> Result<Value, String> {
    let bytes = fs::read(csv_file).map_err(|error| error.to_string())?;
    let mut report = serde_json::to_value(&checked.summary).map_err(|error| error.to_string())?;
    let object = report
        .as_object_mut()
        .ok_or("verify summary is not an object")?;
    object.insert(
        "approval".to_owned(),
        json!({
            "token": submitted_token,
            "plan": plan_preview_payload(plan),
            "export_pdf": false,
        }),
    );
    object.insert("formula_checks".to_owned(), json!(0));
    object.insert("saved_cell_checks".to_owned(), json!(0));
    object.insert(
        "preservation".to_owned(),
        json!({"original_sheets":0,"unchanged":true}),
    );
    object.insert("source_unchanged".to_owned(), json!(true));
    object.insert("output".to_owned(), json!(target.to_string_lossy()));
    object.insert("pdf".to_owned(), Value::Null);
    object.insert("pdf_layout".to_owned(), json!("Không yêu cầu"));
    object.insert(
        "security".to_owned(),
        json!("Local; kiểm chứng chỉ đọc, không ghi file nguồn hay file đối chiếu"),
    );
    object.insert(
        "key_policy".to_owned(),
        json!("NFC + trim + casefold; giữ 0 đầu; số so theo giá trị"),
    );
    object.insert(
        "output_sha256".to_owned(),
        json!(format!("{:x}", Sha256::digest(bytes))),
    );
    Ok(report)
}

fn write_json(path: &Path, value: &Value) -> Result<(), String> {
    let file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)
        .map_err(|error| format!("Không tạo được báo cáo JSON: {error}"))?;
    let mut writer = std::io::BufWriter::new(file);
    serde_json::to_writer_pretty(&mut writer, value).map_err(|error| error.to_string())?;
    writer.write_all(b"\n").map_err(|error| error.to_string())?;
    writer.flush().map_err(|error| error.to_string())?;
    writer
        .get_ref()
        .sync_all()
        .map_err(|error| error.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    struct TempDir(PathBuf);
    impl TempDir {
        fn new() -> Self {
            static NEXT_TMP: AtomicU64 = AtomicU64::new(0);
            let nonce = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos();
            let seq = NEXT_TMP.fetch_add(1, Ordering::Relaxed);
            let path = std::env::temp_dir().join(format!(
                "excel-local-rust-verify-{}-{}-{nonce}",
                std::process::id(),
                seq
            ));
            fs::create_dir_all(&path).unwrap();
            Self(path)
        }
    }
    impl Drop for TempDir {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn verify_preview_matches_python_payload_and_token_golden() {
        let golden: Value =
            serde_json::from_str(include_str!("../tests/fixtures/verify_preview_golden.json"))
                .unwrap();
        let source: Snapshot = serde_json::from_value(golden["source"].clone()).unwrap();
        let reference: Snapshot = serde_json::from_value(golden["reference"].clone()).unwrap();
        let plan: Plan = serde_json::from_value(golden["plan"].clone()).unwrap();
        let preview = verify_preview(&plan, &source, Some(&reference), false, "output").unwrap();
        assert_eq!(preview, golden["preview"]);
        let token = preview["approval_token"].as_str().unwrap();
        assert!(
            require_verify_approval(&plan, &source, Some(&reference), false, "output", token)
                .is_ok()
        );
        let changed = require_verify_approval(
            &plan,
            &source,
            Some(&reference),
            false,
            "other-output",
            token,
        );
        assert!(changed.is_err());
    }

    #[test]
    fn clean_filter_previews_match_python_payload_and_token_goldens() {
        let golden: Value =
            serde_json::from_str(include_str!("../tests/fixtures/simple_preview_golden.json"))
                .unwrap();
        let source: Snapshot = serde_json::from_value(golden["source"].clone()).unwrap();
        for case in golden["cases"].as_array().unwrap() {
            let plan: Plan = serde_json::from_value(case["plan"].clone()).unwrap();
            let preview = build_simple_preview(&plan, &source, false, "output").unwrap();
            assert_eq!(preview, case["preview"], "{}", plan.action);
        }
    }

    #[test]
    fn clean_filter_preview_rejects_source_changed_after_inspection() {
        let root = TempDir::new();
        let source_path = root.0.join("source.csv");
        fs::write(&source_path, "ID,Name\n1,Alice\n").unwrap();
        let source = crate::inspect::inspect_file(&source_path, None, 1, false, false).unwrap();
        let plan = Plan {
            action: "clean".into(),
            key: "Name".into(),
            ..Plan::default()
        };
        assert!(simple_preview(&plan, &source, false, "output").is_ok());
        fs::write(&source_path, "ID,Name\n1,Bob\n").unwrap();
        assert!(simple_preview(&plan, &source, false, "output").is_err());
    }

    #[test]
    fn verify_execute_requires_approval_writes_reports_and_preserves_inputs() {
        let root = TempDir::new();
        let source_path = root.0.join("source.csv");
        let reference_path = root.0.join("reference.csv");
        let source_bytes = "Mã SV,Họ tên,Điểm\r\nSV01,Nguyễn Văn An,8\r\nSV02,Trần Thị Bình,9\r\n";
        let reference_bytes = "Mã SV,Họ tên,Điểm\r\nSV01,nguyễn văn an,8\r\nSV02,Trần Thị Bình,9.5\r\nSV03,Lê Văn Cường,7\r\n";
        fs::write(&source_path, source_bytes).unwrap();
        fs::write(&reference_path, reference_bytes).unwrap();
        let source = crate::inspect::inspect_file(&source_path, None, 1, false, false).unwrap();
        let reference =
            crate::inspect::inspect_file(&reference_path, None, 1, false, false).unwrap();
        let output = root.0.join("results");
        fs::create_dir_all(&output).unwrap();
        let output_resolved = output
            .canonicalize()
            .unwrap()
            .to_string_lossy()
            .into_owned();
        let plan = Plan {
            action: "verify".into(),
            key: "Mã SV".into(),
            ref_key: "Mã SV".into(),
            selected_columns: "Họ tên, Điểm".into(),
            message: "Kiểm chứng bảng mẫu.".into(),
            ..Plan::default()
        };
        let preview =
            verify_preview(&plan, &source, Some(&reference), false, &output_resolved).unwrap();
        let token = preview["approval_token"].as_str().unwrap();
        let rejected_output = root.0.join("must-not-exist");
        assert!(
            execute_verify(
                &plan,
                &source,
                Some(&reference),
                false,
                &rejected_output,
                "bad-token"
            )
            .is_err()
        );
        assert!(!rejected_output.exists());

        fs::write(&source_path, "changed after preview").unwrap();
        assert!(execute_verify(&plan, &source, Some(&reference), false, &output, token).is_err());
        assert_eq!(fs::read_dir(&output).unwrap().count(), 0);
        fs::write(&source_path, source_bytes).unwrap();

        let report =
            execute_verify(&plan, &source, Some(&reference), false, &output, token).unwrap();
        assert_eq!(report["mismatch_rows"], 1);
        assert_eq!(report["extra_ref_rows"], 1);
        assert_eq!(fs::read(&source_path).unwrap(), source_bytes.as_bytes());
        assert_eq!(
            fs::read(&reference_path).unwrap(),
            reference_bytes.as_bytes()
        );
        let csv_path = PathBuf::from(report["output"].as_str().unwrap());
        assert_eq!(
            fs::read(&csv_path).unwrap(),
            "\u{feff}Dòng,Khóa,Cột,Giá trị file gốc,Giá trị file đối chiếu,Kết quả\r\n3,SV02,Điểm,9,9.5,Lệch\r\n,sv03,,,,Chỉ có trong file đối chiếu\r\n".as_bytes()
        );
        assert!(csv_path.with_extension("json").exists());

        // Rapid back-to-back execute_verify on Windows timer granularity must produce distinct filenames.
        let report2 =
            execute_verify(&plan, &source, Some(&reference), false, &output, token).unwrap();
        assert_ne!(report["output"], report2["output"]);
    }
}
