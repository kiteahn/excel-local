use std::{env, path::PathBuf, process::ExitCode};

fn main() -> ExitCode {
    match run(env::args().skip(1).collect()) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("{error}");
            ExitCode::FAILURE
        }
    }
}

fn run(args: Vec<String>) -> Result<(), String> {
    let Some(command) = args.first().map(String::as_str) else {
        return Err(usage());
    };
    match command {
        "inspect" => run_inspect(args),
        "verify-preview" => run_verify(args, false),
        "verify-execute" => run_verify(args, true),
        _ => Err(usage()),
    }
}

fn run_inspect(args: Vec<String>) -> Result<(), String> {
    let mut path: Option<PathBuf> = None;
    let mut sheet = None;
    let mut header_row = 1usize;
    let mut lenient = false;
    let mut auto_heal = false;
    let mut index = 1;
    while index < args.len() {
        match args[index].as_str() {
            "--sheet" => {
                index += 1;
                sheet = Some(args.get(index).ok_or_else(usage)?.clone());
            }
            "--header-row" => {
                index += 1;
                let value = args.get(index).ok_or_else(usage)?;
                header_row = if value.eq_ignore_ascii_case("auto") {
                    0
                } else {
                    value
                        .parse()
                        .map_err(|_| "Dòng tiêu đề phải là số nguyên dương hoặc auto.".to_owned())?
                };
            }
            "--lenient" => lenient = true,
            "--auto-heal" => auto_heal = true,
            option if option.starts_with('-') => {
                return Err(format!("Tùy chọn không hỗ trợ: {option}\n{}", usage()));
            }
            file if path.is_none() => path = Some(PathBuf::from(file)),
            _ => return Err("Chỉ nhận một đường dẫn file.".to_owned()),
        }
        index += 1;
    }
    let path = path.ok_or_else(usage)?;
    let snapshot = excel_local_lazy::inspect::inspect_file(
        &path,
        sheet.as_deref(),
        header_row,
        lenient,
        auto_heal,
    )?;
    println!(
        "{}",
        serde_json::to_string_pretty(&snapshot)
            .map_err(|error| format!("Không thể tuần tự hóa snapshot: {error}"))?
    );
    Ok(())
}

fn run_verify(args: Vec<String>, execute: bool) -> Result<(), String> {
    let source_path = args.get(1).map(PathBuf::from).ok_or_else(usage)?;
    let reference_path = args.get(2).map(PathBuf::from).ok_or_else(usage)?;
    let mut options = std::collections::HashMap::<String, String>::new();
    let mut index = 3;
    while index < args.len() {
        let name = args[index].as_str();
        if !name.starts_with("--") {
            return Err(format!("Tùy chọn không hợp lệ: {name}\n{}", usage()));
        }
        index += 1;
        let value = match name {
            "--lenient" | "--auto-heal" | "--export-pdf" => "true".to_owned(),
            "--key"
            | "--ref-key"
            | "--columns"
            | "--source-sheet"
            | "--reference-sheet"
            | "--header-row"
            | "--reference-header-row"
            | "--output-dir"
            | "--approve" => {
                let value = args.get(index).ok_or_else(usage)?.clone();
                index += 1;
                value
            }
            _ => return Err(format!("Tùy chọn không hỗ trợ: {name}\n{}", usage())),
        };
        options.insert(name.to_owned(), value);
    }
    for required in ["--key", "--ref-key", "--columns", "--output-dir"] {
        if !options.contains_key(required) {
            return Err(format!("Thiếu {required}.\n{}", usage()));
        }
    }
    if execute && !options.contains_key("--approve") {
        return Err(format!(
            "verify-execute cần --approve <token>.\n{}",
            usage()
        ));
    }
    let header_row = parse_header_row(options.get("--header-row"))?;
    let reference_header_row = parse_header_row(options.get("--reference-header-row"))?;
    let lenient = options.contains_key("--lenient");
    let auto_heal = options.contains_key("--auto-heal");
    let source = excel_local_lazy::inspect::inspect_file(
        &source_path,
        options.get("--source-sheet").map(String::as_str),
        header_row,
        lenient,
        auto_heal,
    )?;
    let reference = excel_local_lazy::inspect::inspect_file(
        &reference_path,
        options.get("--reference-sheet").map(String::as_str),
        reference_header_row,
        lenient,
        auto_heal,
    )?;
    let plan = excel_local_lazy::domain::sanitize_plan(
        excel_local_lazy::domain::Plan {
            action: "verify".to_owned(),
            key: options["--key"].clone(),
            ref_key: options["--ref-key"].clone(),
            selected_columns: options["--columns"].clone(),
            ..Default::default()
        },
        &source.headers,
        &reference.headers,
    );
    let output = excel_local_lazy::approval::resolve_output_directory(
        PathBuf::from(&options["--output-dir"]).as_path(),
    )?;
    let output = output.to_string_lossy();
    if execute {
        let report = excel_local_lazy::approval::execute_verify(
            &plan,
            &source,
            Some(&reference),
            options.contains_key("--export-pdf"),
            PathBuf::from(output.as_ref()).as_path(),
            &options["--approve"],
        )?;
        println!(
            "{}",
            serde_json::to_string_pretty(&report).map_err(|error| error.to_string())?
        );
    } else {
        let preview = excel_local_lazy::approval::verify_preview(
            &plan,
            &source,
            Some(&reference),
            options.contains_key("--export-pdf"),
            output.as_ref(),
        )?;
        println!(
            "{}",
            serde_json::to_string_pretty(&preview).map_err(|error| error.to_string())?
        );
    }
    Ok(())
}

fn parse_header_row(value: Option<&String>) -> Result<usize, String> {
    value.map_or(Ok(1), |value| {
        if value.eq_ignore_ascii_case("auto") {
            Ok(0)
        } else {
            value
                .parse()
                .map_err(|_| "Dòng tiêu đề phải là số nguyên dương hoặc auto.".to_owned())
        }
    })
}

fn usage() -> String {
    "Dùng:\n  excel-local-lazy inspect <file.xlsx|file.csv> [--sheet TÊN] [--header-row N|auto] [--lenient] [--auto-heal]\n  excel-local-lazy verify-preview <source.csv|xlsx> <reference.csv|xlsx> --key CỘT --ref-key CỘT --columns CỘT1,CỘT2 --output-dir DIR [header options]\n  excel-local-lazy verify-execute <source> <reference> [cùng options] --approve TOKEN".to_owned()
}
