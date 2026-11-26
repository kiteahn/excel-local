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
    if command != "inspect" {
        return Err(usage());
    }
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

fn usage() -> String {
    "Dùng: excel-local-lazy inspect <file.xlsx|file.csv> [--sheet TÊN] [--header-row N] [--lenient] [--auto-heal]".to_owned()
}
