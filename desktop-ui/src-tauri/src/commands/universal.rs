use crate::model::{UniversalCapabilities, UniversalConvertResult};
use crate::paths::{find_python, packaged_engine, project_root};
use rfd::FileDialog;
use std::process::Command;
use std::time::Duration;

/// Probing Pandoc and LibreOffice can launch a process or two, so the detect
/// pass gets the same headroom as the RenderWare inspector.
const UNIVERSAL_DETECT_TIMEOUT: Duration = Duration::from_secs(30);
/// Document, archive and font conversions run through Pandoc, LibreOffice or
/// pure-Python writers and can take minutes on large inputs.
const UNIVERSAL_CONVERT_TIMEOUT: Duration = Duration::from_secs(900);

/// Source extensions accepted by the Documents & Files picker, covering the
/// document, data, archive and font families the universal engine reads.
const UNIVERSAL_SOURCE_EXTENSIONS: &[&str] = &[
    "md", "html", "txt", "rst", "rtf", "docx", "odt", "epub", "pdf", "doc", "pptx", "ppt", "csv",
    "tsv", "json", "jsonl", "yaml", "yml", "toml", "xml", "xlsx", "sqlite", "db", "zip", "tar",
    "gz", "bz2", "xz", "tgz", "tbz2", "txz", "zst", "7z", "ttf", "otf", "woff", "woff2",
];

/// Target formats the universal engine can write. Compound archive targets
/// (`tar.gz`, `tar.bz2`, `tar.xz`, `tar.zst`) are first-class members so the
/// allowlist stays exact instead of guessing from the final extension.
const UNIVERSAL_TARGET_FORMATS: &[&str] = &[
    "md", "html", "txt", "rst", "rtf", "docx", "odt", "epub", "pdf", "csv", "tsv", "json", "jsonl",
    "yaml", "toml", "xml", "xlsx", "sqlite", "zip", "tar", "tar.gz", "tar.bz2", "tar.xz",
    "tar.zst", "7z", "ttf", "otf", "woff", "woff2",
];

const UNIVERSAL_DOCUMENT_EXTENSIONS: &[&str] = &[
    "md", "html", "txt", "rst", "rtf", "docx", "odt", "epub", "pdf", "doc", "pptx", "ppt",
];
const UNIVERSAL_DATA_EXTENSIONS: &[&str] = &[
    "csv", "tsv", "json", "jsonl", "yaml", "yml", "toml", "xml", "xlsx", "sqlite", "db",
];
const UNIVERSAL_ARCHIVE_EXTENSIONS: &[&str] = &[
    "zip", "tar", "gz", "bz2", "xz", "tgz", "tbz2", "txz", "zst", "7z",
];
const UNIVERSAL_FONT_EXTENSIONS: &[&str] = &["ttf", "otf", "woff", "woff2"];

fn universal_dialog() -> FileDialog {
    FileDialog::new()
        .set_title("Choose a document, data, archive or font file")
        .add_filter(
            "Documents, Data, Archives & Fonts",
            UNIVERSAL_SOURCE_EXTENSIONS,
        )
        .add_filter(
            "Documents (*.md;*.html;*.txt;*.rst;*.rtf;*.docx;*.odt;*.epub;*.pdf;*.doc;*.pptx;*.ppt)",
            UNIVERSAL_DOCUMENT_EXTENSIONS,
        )
        .add_filter(
            "Data (*.csv;*.tsv;*.json;*.jsonl;*.yaml;*.yml;*.toml;*.xml;*.xlsx;*.sqlite;*.db)",
            UNIVERSAL_DATA_EXTENSIONS,
        )
        .add_filter(
            "Archives (*.zip;*.tar;*.gz;*.bz2;*.xz;*.tgz;*.tbz2;*.txz;*.zst;*.7z)",
            UNIVERSAL_ARCHIVE_EXTENSIONS,
        )
        .add_filter(
            "Fonts (*.ttf;*.otf;*.woff;*.woff2)",
            UNIVERSAL_FONT_EXTENSIONS,
        )
}

#[tauri::command]
pub async fn choose_universal_file() -> Option<String> {
    tauri::async_runtime::spawn_blocking(|| {
        universal_dialog()
            .pick_file()
            .map(|path| path.display().to_string())
    })
    .await
    .ok()
    .flatten()
}

async fn run_universal_engine_json<T: serde::de::DeserializeOwned + Send + 'static>(
    args: Vec<String>,
    timeout: Duration,
    run_context: &'static str,
    exit_label: &'static str,
    parse_context: &'static str,
) -> Result<T, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let engine = find_python();
        let mut command = Command::new(&engine);
        if !packaged_engine(&engine) {
            command.args(["run", "--locked", "janeconverter"]);
        }
        command.args(&args).current_dir(project_root());
        let output = crate::process::bounded_output(
            &mut command,
            timeout,
            &std::sync::atomic::AtomicBool::new(false),
        )
        .map_err(|error| format!("{run_context}: {error}"))?;
        if !output.status.success() {
            if let Ok(val) = serde_json::from_slice::<serde_json::Value>(&output.stdout) {
                if let Some(err_msg) = val.get("error").and_then(|v| v.as_str()) {
                    if !err_msg.trim().is_empty() {
                        return Err(err_msg.trim().to_string());
                    }
                }
            }
            let detail = String::from_utf8_lossy(&output.stderr).trim().to_string();
            return Err(if detail.is_empty() {
                format!("{exit_label} exited with status {}.", output.status)
            } else {
                detail
            });
        }
        serde_json::from_slice(&output.stdout).map_err(|error| format!("{parse_context}: {error}"))
    })
    .await
    .map_err(|e| format!("Task execution error: {e}"))?
}

/// Builds the engine arguments for a universal Documents & Files conversion.
/// Validates both source and target, rejects a leading `-` on every path so a
/// crafted value can never be parsed as a flag, and normalises the target
/// against the strict allowlist of supported formats (including compound
/// archive targets such as `tar.gz`).
pub fn universal_convert_args(
    source: &str,
    target_format: &str,
    output_dir: Option<&str>,
) -> Result<Vec<String>, String> {
    let source = source.trim();
    if source.is_empty() {
        return Err("Choose a document, data, archive or font file to convert.".to_string());
    }
    if source.starts_with('-') {
        return Err(format!("Source path cannot start with '-': {source}"));
    }

    let target = target_format
        .trim()
        .trim_start_matches('.')
        .to_ascii_lowercase();
    if target.is_empty() {
        return Err("Choose a target format.".to_string());
    }
    if !UNIVERSAL_TARGET_FORMATS.contains(&target.as_str()) {
        return Err(format!(
            "Unsupported universal target format: {target}. Supported: {}.",
            UNIVERSAL_TARGET_FORMATS.join(", ")
        ));
    }

    let mut args = vec![
        format!("--universal-convert={source}"),
        format!("--to={target}"),
    ];

    if let Some(dir) = output_dir {
        let dir = dir.trim();
        if !dir.is_empty() {
            if dir.starts_with('-') {
                return Err(format!("Output directory cannot start with '-': {dir}"));
            }
            args.push(format!("--universal-output-dir={dir}"));
        }
    }

    Ok(args)
}

#[tauri::command]
pub async fn universal_capabilities() -> Result<UniversalCapabilities, String> {
    run_universal_engine_json(
        vec!["--universal-detect".to_string()],
        UNIVERSAL_DETECT_TIMEOUT,
        "Could not detect universal conversion tools",
        "Universal capability detector",
        "Could not read universal capability output",
    )
    .await
}

#[tauri::command]
pub async fn universal_convert(
    source: String,
    target_format: String,
    output_dir: Option<String>,
) -> Result<UniversalConvertResult, String> {
    let args = universal_convert_args(&source, &target_format, output_dir.as_deref())?;
    run_universal_engine_json(
        args,
        UNIVERSAL_CONVERT_TIMEOUT,
        "Could not convert file",
        "Universal converter",
        "Could not read universal converter output",
    )
    .await
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn source_extensions_cover_every_family_without_duplicates() {
        let mut seen = std::collections::HashSet::new();
        for extension in UNIVERSAL_SOURCE_EXTENSIONS {
            assert!(seen.insert(*extension), "{extension} is listed twice");
        }
        for extension in UNIVERSAL_FONT_EXTENSIONS {
            assert!(UNIVERSAL_SOURCE_EXTENSIONS.contains(extension));
        }
        assert!(UNIVERSAL_SOURCE_EXTENSIONS.contains(&"pdf"));
        assert!(UNIVERSAL_SOURCE_EXTENSIONS.contains(&"csv"));
        assert!(UNIVERSAL_SOURCE_EXTENSIONS.contains(&"7z"));
        assert!(UNIVERSAL_SOURCE_EXTENSIONS.contains(&"woff2"));
    }

    #[test]
    fn convert_args_accept_every_supported_target_including_compound_archives() {
        for target in [
            "md", "html", "txt", "pdf", "docx", "epub", "csv", "json", "xlsx", "sqlite", "zip",
            "tar", "tar.gz", "tar.bz2", "tar.xz", "tar.zst", "7z", "ttf", "woff2",
        ] {
            let args = universal_convert_args("D:\\Docs\\report.md", target, None)
                .unwrap_or_else(|error| panic!("{target} should be accepted: {error}"));
            assert_eq!(args[0], "--universal-convert=D:\\Docs\\report.md");
            assert_eq!(args[1], format!("--to={target}"));
            assert_eq!(args.len(), 2);
        }
    }

    #[test]
    fn convert_args_normalise_case_and_leading_dot_on_target() {
        let args = universal_convert_args(" D:\\Docs\\report.md ", " .TAR.GZ ", Some(" D:\\Out "))
            .expect("normalised target must be accepted");
        assert_eq!(
            args,
            vec![
                "--universal-convert=D:\\Docs\\report.md".to_string(),
                "--to=tar.gz".to_string(),
                "--universal-output-dir=D:\\Out".to_string(),
            ]
        );
    }

    #[test]
    fn convert_args_reject_invalid_targets() {
        let error = universal_convert_args("D:\\Docs\\report.md", "exe", None)
            .expect_err("exe is not a universal target");
        assert!(error.contains("Unsupported universal target format"));
        assert!(universal_convert_args("D:\\Docs\\report.md", "mp4", None).is_err());
        assert!(universal_convert_args("D:\\Docs\\report.md", "targz", None).is_err());
        assert!(universal_convert_args("D:\\Docs\\report.md", "   ", None).is_err());
    }

    #[test]
    fn convert_args_reject_empty_and_leading_dash_paths() {
        assert!(universal_convert_args("", "pdf", None).is_err());
        assert!(universal_convert_args("   ", "pdf", None).is_err());
        let source_error = universal_convert_args("--universal-convert=x", "pdf", None)
            .expect_err("leading dash source must be rejected");
        assert!(source_error.contains("cannot start with '-'"));
        let output_error = universal_convert_args("D:\\Docs\\report.md", "pdf", Some("-out"))
            .expect_err("leading dash output dir must be rejected");
        assert!(output_error.contains("cannot start with '-'"));
    }

    #[test]
    fn convert_args_skip_blank_output_dir() {
        let args = universal_convert_args("D:\\Docs\\report.md", "pdf", Some("   "))
            .expect("blank output dir is ignored");
        assert_eq!(args.len(), 2);
    }

    #[test]
    fn capabilities_deserialize_from_camel_case_engine_json() {
        let payload = r#"{
            "families": ["documents", "data", "archives", "fonts"],
            "pandoc": {"available": true, "path": "C:\\Tools\\pandoc.exe", "version": "3.1.9"},
            "libreoffice": {"available": false, "path": "", "version": ""},
            "fonttools": true,
            "brotli": true,
            "py7zr": true,
            "zstandard": false
        }"#;
        let caps: UniversalCapabilities =
            serde_json::from_str(payload).expect("capabilities JSON must deserialize");
        assert_eq!(
            caps.families,
            vec!["documents", "data", "archives", "fonts"]
        );
        assert!(caps.pandoc.available);
        assert_eq!(caps.pandoc.version, "3.1.9");
        assert!(!caps.libreoffice.available);
        assert!(caps.fonttools);
        assert!(caps.brotli);
        assert!(caps.py7zr);
        assert!(!caps.zstandard);
    }

    #[test]
    fn convert_result_deserializes_from_camel_case_engine_json() {
        let payload = r#"{
            "success": true,
            "family": "data",
            "sourcePath": "D:\\Data\\sales.csv",
            "outputPath": "D:\\Data\\sales.json",
            "sourceFormat": "csv",
            "targetFormat": "json",
            "backend": "native",
            "outputSizeBytes": 4096
        }"#;
        let result: UniversalConvertResult =
            serde_json::from_str(payload).expect("convert result JSON must deserialize");
        assert!(result.success);
        assert_eq!(result.family, "data");
        assert_eq!(result.source_path, "D:\\Data\\sales.csv");
        assert_eq!(result.output_path, "D:\\Data\\sales.json");
        assert_eq!(result.source_format, "csv");
        assert_eq!(result.target_format, "json");
        assert_eq!(result.backend, "native");
        assert_eq!(result.output_size_bytes, 4096);
        assert!(result.error.is_none());

        let failure: UniversalConvertResult = serde_json::from_str(
            r#"{"success":false,"family":"documents","sourcePath":"a.md","outputPath":"","sourceFormat":"md","targetFormat":"pdf","backend":"","outputSizeBytes":0,"error":"Pandoc not found"}"#,
        )
        .expect("failure result JSON must deserialize");
        assert!(!failure.success);
        assert_eq!(failure.error.as_deref(), Some("Pandoc not found"));
    }
}
