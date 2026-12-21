use serde::Serialize;
use std::env;
use std::fmt;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::process::Command;

/// Structured error returned by all `ember-engine` operations.
#[derive(Debug, Clone, Serialize)]
pub struct EngineError {
    pub code: &'static str,
    pub message: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub details: Option<serde_json::Value>,
}

impl EngineError {
    pub fn new(code: &'static str, message: impl Into<String>) -> Self {
        Self {
            code,
            message: message.into(),
            details: None,
        }
    }

    pub fn with_details(
        code: &'static str,
        message: impl Into<String>,
        details: serde_json::Value,
    ) -> Self {
        Self {
            code,
            message: message.into(),
            details: Some(details),
        }
    }
}

impl fmt::Display for EngineError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}: {}", self.code, self.message)
    }
}

impl std::error::Error for EngineError {}

#[derive(Debug, Serialize)]
pub struct ErrorEnvelope {
    pub ok: bool,
    pub error: EngineError,
}

impl ErrorEnvelope {
    pub fn from_error(error: EngineError) -> Self {
        Self { ok: false, error }
    }
}

#[derive(Debug, Serialize)]
pub struct Svg2PngOutput {
    pub ok: bool,
    pub command: &'static str,
    pub input: String,
    pub output: String,
    pub width: u32,
    pub height: u32,
    pub scale: f32,
    pub bytes: usize,
}

#[derive(Debug, Serialize)]
pub struct Svg2PdfOutput {
    pub ok: bool,
    pub command: &'static str,
    pub input: String,
    pub output: String,
    pub width_pt: f32,
    pub height_pt: f32,
    pub bytes: usize,
}

#[derive(Debug, Serialize)]
pub struct QpdfResult {
    pub ok: bool,
    pub command: &'static str,
    pub input: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub output: Option<String>,
    pub exit_code: i32,
    pub has_warnings: bool,
    pub stdout: String,
    pub stderr: String,
}

#[derive(Debug, Serialize)]
pub struct ToolStatus {
    pub available: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub path: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub version: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub note: Option<String>,
}

#[derive(Debug, Serialize)]
pub struct ToolsReport {
    pub qpdf: ToolStatus,
    pub typst: ToolStatus,
    pub pdfium: ToolStatus,
}

#[derive(Debug, Serialize)]
pub struct HealthOutput {
    pub ok: bool,
    pub command: &'static str,
    pub version: &'static str,
    pub compiled_features: Vec<&'static str>,
    pub tools: ToolsReport,
}

/// Maximum width or height (in pixels) permitted when rasterizing an SVG to PNG.
pub const MAX_PNG_DIMENSION: u32 = 16_384;

/// Maximum total pixel count permitted when rasterizing an SVG to PNG
/// (matches `apps/impose/image_utils.py`).
pub const MAX_PNG_PIXELS: u64 = 40_000_000;

/// Render an SVG file to a PNG using `resvg` + `tiny-skia`.
///
/// No `libcairo2` or `fontconfig` shared library is required at runtime.
/// `usvg`'s pure-Rust `fontdb` loads any installed system fonts so `<text>`
/// elements render when fonts are present; path-only SVGs need no fonts.
pub fn svg_to_png(input: &Path, output: &Path, scale: f32) -> Result<Svg2PngOutput, EngineError> {
    if !scale.is_finite() || scale <= 0.0 || scale > 64.0 {
        return Err(EngineError::new(
            "INVALID_SCALE",
            format!("scale must be a finite number in (0, 64], got {scale}"),
        ));
    }

    let svg_data = fs::read(input).map_err(|err| {
        EngineError::new(
            "IO_READ_ERROR",
            format!("failed to read SVG input '{}': {err}", input.display()),
        )
    })?;

    let mut options = resvg::usvg::Options::default();
    // Block external/local file image hrefs while preserving embedded data: URIs.
    options.image_href_resolver.resolve_string = Box::new(|_, _| None);
    options.fontdb_mut().load_system_fonts();

    let tree = resvg::usvg::Tree::from_data(&svg_data, &options).map_err(|err| {
        EngineError::new(
            "SVG_PARSE_ERROR",
            format!("failed to parse SVG '{}': {err}", input.display()),
        )
    })?;

    let size = tree.size();
    let raw_w = (f64::from(size.width()) * f64::from(scale)).ceil();
    let raw_h = (f64::from(size.height()) * f64::from(scale)).ceil();
    if !raw_w.is_finite()
        || !raw_h.is_finite()
        || raw_w > f64::from(MAX_PNG_DIMENSION)
        || raw_h > f64::from(MAX_PNG_DIMENSION)
    {
        return Err(EngineError::with_details(
            "IMAGE_TOO_LARGE",
            format!(
                "rendered PNG dimensions ({raw_w}x{raw_h}) exceed maximum {MAX_PNG_DIMENSION}px per side"
            ),
            serde_json::json!({
                "max_dimension": MAX_PNG_DIMENSION,
                "max_pixels": MAX_PNG_PIXELS,
            }),
        ));
    }

    let width = (raw_w as u32).max(1);
    let height = (raw_h as u32).max(1);
    let total_pixels = u64::from(width) * u64::from(height);
    if total_pixels > MAX_PNG_PIXELS {
        return Err(EngineError::with_details(
            "IMAGE_TOO_LARGE",
            format!(
                "rendered PNG ({width}x{height} = {total_pixels} pixels) exceeds maximum {MAX_PNG_PIXELS} pixels"
            ),
            serde_json::json!({
                "width": width,
                "height": height,
                "pixels": total_pixels,
                "max_dimension": MAX_PNG_DIMENSION,
                "max_pixels": MAX_PNG_PIXELS,
            }),
        ));
    }

    let mut pixmap = resvg::tiny_skia::Pixmap::new(width, height).ok_or_else(|| {
        EngineError::new(
            "PIXMAP_ALLOC_ERROR",
            format!("failed to allocate pixmap of size {width}x{height}"),
        )
    })?;

    let transform = resvg::tiny_skia::Transform::from_scale(scale, scale);
    resvg::render(&tree, transform, &mut pixmap.as_mut());

    let png_bytes = pixmap.encode_png().map_err(|err| {
        EngineError::new("PNG_ENCODE_ERROR", format!("failed to encode PNG: {err}"))
    })?;

    write_output_file(output, &png_bytes)?;

    Ok(Svg2PngOutput {
        ok: true,
        command: "svg2png",
        input: input.display().to_string(),
        output: output.display().to_string(),
        width,
        height,
        scale,
        bytes: png_bytes.len(),
    })
}

/// Convert an SVG file to a standalone vector PDF using `svg2pdf`.
pub fn svg_to_pdf(input: &Path, output: &Path) -> Result<Svg2PdfOutput, EngineError> {
    let svg_data = fs::read(input).map_err(|err| {
        EngineError::new(
            "IO_READ_ERROR",
            format!("failed to read SVG input '{}': {err}", input.display()),
        )
    })?;

    let mut options = svg2pdf::usvg::Options::default();
    // Block external/local file image hrefs while preserving embedded data: URIs.
    options.image_href_resolver.resolve_string = Box::new(|_, _| None);
    options.fontdb_mut().load_system_fonts();

    let tree = svg2pdf::usvg::Tree::from_data(&svg_data, &options).map_err(|err| {
        EngineError::new(
            "SVG_PARSE_ERROR",
            format!("failed to parse SVG '{}': {err}", input.display()),
        )
    })?;

    let size = tree.size();
    let pdf_bytes = svg2pdf::to_pdf(
        &tree,
        svg2pdf::ConversionOptions::default(),
        svg2pdf::PageOptions::default(),
    )
    .map_err(|err| {
        EngineError::new(
            "SVG2PDF_ERROR",
            format!("failed to convert SVG to PDF: {err}"),
        )
    })?;

    write_output_file(output, &pdf_bytes)?;

    Ok(Svg2PdfOutput {
        ok: true,
        command: "svg2pdf",
        input: input.display().to_string(),
        output: output.display().to_string(),
        width_pt: size.width(),
        height_pt: size.height(),
        bytes: pdf_bytes.len(),
    })
}

/// Run `qpdf --check <input>` using the configured `qpdf` binary.
pub fn qpdf_check(input: &Path, qpdf_bin: &str) -> Result<QpdfResult, EngineError> {
    if !input.exists() {
        return Err(EngineError::new(
            "IO_READ_ERROR",
            format!("PDF input '{}' does not exist", input.display()),
        ));
    }

    let output = Command::new(qpdf_bin)
        .arg("--check")
        .arg(input)
        .output()
        .map_err(|err| map_tool_spawn_error("qpdf", qpdf_bin, err))?;

    let exit_code = output.status.code().unwrap_or(-1);
    let stdout = String::from_utf8_lossy(&output.stdout).trim().to_string();
    let stderr = String::from_utf8_lossy(&output.stderr).trim().to_string();

    // qpdf exit codes: 0 = no errors/warnings, 3 = succeeded with warnings, 2 = errors.
    if exit_code == 0 || exit_code == 3 {
        Ok(QpdfResult {
            ok: true,
            command: "qpdf-check",
            input: input.display().to_string(),
            output: None,
            exit_code,
            has_warnings: exit_code == 3,
            stdout,
            stderr,
        })
    } else {
        Err(EngineError::with_details(
            "QPDF_CHECK_FAILED",
            format!("qpdf --check failed with exit code {exit_code}"),
            serde_json::json!({
                "exit_code": exit_code,
                "stdout": stdout,
                "stderr": stderr,
            }),
        ))
    }
}

/// Thin file-path + JSON passthrough wrapper around `qpdf` for repair/linearization.
pub fn qpdf_passthrough(
    input: &Path,
    output: &Path,
    linearize: bool,
    qpdf_bin: &str,
) -> Result<QpdfResult, EngineError> {
    if !input.exists() {
        return Err(EngineError::new(
            "IO_READ_ERROR",
            format!("PDF input '{}' does not exist", input.display()),
        ));
    }

    let mut cmd = Command::new(qpdf_bin);
    if linearize {
        cmd.arg("--linearize");
    }
    cmd.arg(input).arg(output);

    let result = cmd
        .output()
        .map_err(|err| map_tool_spawn_error("qpdf", qpdf_bin, err))?;

    let exit_code = result.status.code().unwrap_or(-1);
    let stdout = String::from_utf8_lossy(&result.stdout).trim().to_string();
    let stderr = String::from_utf8_lossy(&result.stderr).trim().to_string();

    if exit_code == 0 || exit_code == 3 {
        Ok(QpdfResult {
            ok: true,
            command: "qpdf",
            input: input.display().to_string(),
            output: Some(output.display().to_string()),
            exit_code,
            has_warnings: exit_code == 3,
            stdout,
            stderr,
        })
    } else {
        Err(EngineError::with_details(
            "QPDF_FAILED",
            format!("qpdf failed with exit code {exit_code}"),
            serde_json::json!({
                "exit_code": exit_code,
                "stdout": stdout,
                "stderr": stderr,
            }),
        ))
    }
}

/// Collect compiled feature flags and external runtime tool availability.
pub fn health_report() -> HealthOutput {
    let qpdf_bin = env::var("EMBER_QPDF_BIN").unwrap_or_else(|_| "qpdf".to_string());
    let typst_bin = env::var("EMBER_TYPST_BIN").unwrap_or_else(|_| "typst".to_string());

    HealthOutput {
        ok: true,
        command: "health",
        version: env!("CARGO_PKG_VERSION"),
        compiled_features: vec!["svg2png", "svg2pdf", "qpdf-wrapper", "health"],
        tools: ToolsReport {
            qpdf: probe_cli_tool(&qpdf_bin, "--version"),
            typst: probe_cli_tool(&typst_bin, "--version"),
            pdfium: probe_pdfium_library(),
        },
    }
}

fn write_output_file(output: &Path, bytes: &[u8]) -> Result<(), EngineError> {
    match output.parent() {
        Some(parent) if !parent.as_os_str().is_empty() => {
            fs::create_dir_all(parent).map_err(|err| {
                EngineError::new(
                    "IO_WRITE_ERROR",
                    format!(
                        "failed to create output directory '{}': {err}",
                        parent.display()
                    ),
                )
            })?;
        }
        _ => {}
    }

    fs::write(output, bytes).map_err(|err| {
        EngineError::new(
            "IO_WRITE_ERROR",
            format!("failed to write output '{}': {err}", output.display()),
        )
    })
}

fn map_tool_spawn_error(tool: &str, bin: &str, err: io::Error) -> EngineError {
    if err.kind() == io::ErrorKind::NotFound {
        EngineError::new(
            "TOOL_NOT_FOUND",
            format!(
                "{tool} binary '{bin}' was not found on PATH (install {tool} or set EMBER_{}_BIN)",
                tool.to_uppercase()
            ),
        )
    } else {
        EngineError::new(
            "TOOL_EXEC_ERROR",
            format!("failed to execute {tool} ('{bin}'): {err}"),
        )
    }
}

fn probe_cli_tool(bin: &str, version_arg: &str) -> ToolStatus {
    let resolved = find_in_path(bin);
    let Some(path) = resolved else {
        return ToolStatus {
            available: false,
            path: None,
            version: None,
            note: Some(format!("{bin} not found on PATH")),
        };
    };

    let version = Command::new(&path)
        .arg(version_arg)
        .output()
        .ok()
        .and_then(|out| {
            let text = String::from_utf8_lossy(&out.stdout);
            text.lines().next().map(|line| line.trim().to_string())
        })
        .filter(|line| !line.is_empty());

    ToolStatus {
        available: true,
        path: Some(path.display().to_string()),
        version,
        note: None,
    }
}

fn probe_pdfium_library() -> ToolStatus {
    if let Ok(explicit) = env::var("EMBER_PDFIUM_LIB") {
        let p = PathBuf::from(&explicit);
        if p.is_file() {
            return ToolStatus {
                available: true,
                path: Some(p.display().to_string()),
                version: None,
                note: Some("detected via EMBER_PDFIUM_LIB".to_string()),
            };
        }
        return ToolStatus {
            available: false,
            path: Some(explicit),
            version: None,
            note: Some("EMBER_PDFIUM_LIB is set but file does not exist".to_string()),
        };
    }

    let candidates = [
        "/usr/local/lib/libpdfium.so",
        "/usr/lib/libpdfium.so",
        "/usr/lib/x86_64-linux-gnu/libpdfium.so",
        "/usr/lib/aarch64-linux-gnu/libpdfium.so",
        "/opt/pdfium/lib/libpdfium.so",
    ];
    for candidate in candidates {
        let path = Path::new(candidate);
        if path.is_file() {
            return ToolStatus {
                available: true,
                path: Some(candidate.to_string()),
                version: None,
                note: None,
            };
        }
    }

    ToolStatus {
        available: false,
        path: None,
        version: None,
        note: Some(
            "libpdfium shared library not detected (set EMBER_PDFIUM_LIB when Step 2 thumbnail renderer is enabled)"
                .to_string(),
        ),
    }
}

fn find_in_path(bin: &str) -> Option<PathBuf> {
    let candidate = Path::new(bin);
    if candidate.components().count() > 1 {
        return candidate.is_file().then(|| candidate.to_path_buf());
    }

    let paths = env::var_os("PATH")?;
    for dir in env::split_paths(&paths) {
        let full = dir.join(bin);
        if full.is_file() {
            return Some(full);
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    const SAMPLE_SVG: &[u8] = include_bytes!("../tests/fixtures/ember_mark.svg");

    #[test]
    fn svg_to_png_produces_valid_scaled_png() {
        let dir = tempdir().expect("tempdir");
        let input = dir.path().join("logo.svg");
        let output = dir.path().join("logo.png");
        fs::write(&input, SAMPLE_SVG).expect("write svg");

        let res = svg_to_png(&input, &output, 3.125).expect("svg_to_png should succeed");
        assert!(res.ok);
        assert_eq!(res.command, "svg2png");
        // Sample SVG is 120x60 -> ceil(120 * 3.125) = 375, ceil(60 * 3.125) = 188
        assert_eq!(res.width, 375);
        assert_eq!(res.height, 188);

        let png = fs::read(&output).expect("read png");
        assert!(png.len() > 24);
        assert_eq!(&png[..8], b"\x89PNG\r\n\x1a\n");

        // Verify IHDR dimensions match reported width/height
        let ihdr_w = u32::from_be_bytes([png[16], png[17], png[18], png[19]]);
        let ihdr_h = u32::from_be_bytes([png[20], png[21], png[22], png[23]]);
        assert_eq!(ihdr_w, res.width);
        assert_eq!(ihdr_h, res.height);
    }

    #[test]
    fn svg_to_png_handles_django_variant_style_override() {
        let dir = tempdir().expect("tempdir");
        let input = dir.path().join("white.svg");
        let output = dir.path().join("white.png");

        // Matches apps/brand_assets/views.py _apply_svg_variant injection
        let svg_text = String::from_utf8_lossy(SAMPLE_SVG);
        let style = concat!(
            r#"<style type="text/css">"#,
            r#"* { fill: #ffffff !important; stroke: #ffffff !important; }"#,
            r#" *[fill="none"] { fill: none !important; }"#,
            r#" *[stroke="none"] { stroke: none !important; }"#,
            r#"</style>"#
        );
        let recolored = svg_text.replacen('>', &format!(">{style}"), 1);
        fs::write(&input, recolored.as_bytes()).expect("write recolored svg");

        let res = svg_to_png(&input, &output, 2.0).expect("recolored svg_to_png should succeed");
        assert_eq!(res.width, 240);
        assert_eq!(res.height, 120);
        assert!(fs::read(&output).expect("read png").starts_with(b"\x89PNG"));
    }

    #[test]
    fn svg_to_pdf_produces_valid_pdf_header() {
        let dir = tempdir().expect("tempdir");
        let input = dir.path().join("logo.svg");
        let output = dir.path().join("logo.pdf");
        fs::write(&input, SAMPLE_SVG).expect("write svg");

        let res = svg_to_pdf(&input, &output).expect("svg_to_pdf should succeed");
        assert!(res.ok);
        assert_eq!(res.command, "svg2pdf");
        assert!(res.bytes > 0);

        let pdf = fs::read(&output).expect("read pdf");
        assert!(pdf.starts_with(b"%PDF-"));
    }

    #[test]
    fn invalid_svg_returns_structured_parse_error() {
        let dir = tempdir().expect("tempdir");
        let input = dir.path().join("bad.svg");
        let output = dir.path().join("bad.png");
        fs::write(&input, b"not valid xml at all <<<<").expect("write bad svg");

        let err = svg_to_png(&input, &output, 1.0).expect_err("bad svg should fail");
        assert_eq!(err.code, "SVG_PARSE_ERROR");

        let json = serde_json::to_value(ErrorEnvelope::from_error(err)).expect("serialize error");
        assert_eq!(json["ok"], false);
        assert_eq!(json["error"]["code"], "SVG_PARSE_ERROR");
    }

    #[test]
    fn invalid_scale_returns_error() {
        let dir = tempdir().expect("tempdir");
        let input = dir.path().join("logo.svg");
        let output = dir.path().join("logo.png");
        fs::write(&input, SAMPLE_SVG).expect("write svg");

        let err = svg_to_png(&input, &output, 0.0).expect_err("zero scale should fail");
        assert_eq!(err.code, "INVALID_SCALE");

        let err_neg = svg_to_png(&input, &output, -2.0).expect_err("negative scale should fail");
        assert_eq!(err_neg.code, "INVALID_SCALE");
    }

    #[test]
    fn qpdf_check_reports_missing_tool_cleanly() {
        let dir = tempdir().expect("tempdir");
        let input = dir.path().join("sample.pdf");
        fs::write(&input, b"%PDF-1.4\n%%EOF\n").expect("write dummy pdf");

        let err = qpdf_check(&input, "__nonexistent_qpdf_binary__")
            .expect_err("missing qpdf binary should return structured error");
        assert_eq!(err.code, "TOOL_NOT_FOUND");
    }

    #[test]
    fn health_report_serializes_expected_fields() {
        let report = health_report();
        let json = serde_json::to_value(&report).expect("serialize health");
        assert_eq!(json["ok"], true);
        assert_eq!(json["command"], "health");
        assert!(json["compiled_features"].is_array());
        assert!(json["tools"]["qpdf"]["available"].is_boolean());
        assert!(json["tools"]["typst"]["available"].is_boolean());
        assert!(json["tools"]["pdfium"]["available"].is_boolean());
    }

    #[test]
    fn svg_to_png_blocks_local_file_image_href() {
        let dir = tempdir().expect("tempdir");
        let secret_png = dir.path().join("secret.png");
        let mut secret = resvg::tiny_skia::Pixmap::new(4, 4).expect("secret pixmap");
        secret.fill(resvg::tiny_skia::Color::from_rgba8(255, 0, 0, 255));
        fs::write(&secret_png, secret.encode_png().expect("encode secret"))
            .expect("write secret png");

        let svg = format!(
            r#"<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><image href="{}" width="10" height="10"/></svg>"#,
            secret_png.display()
        );
        let input = dir.path().join("leak.svg");
        let output = dir.path().join("leak.png");
        fs::write(&input, svg.as_bytes()).expect("write svg");

        let res = svg_to_png(&input, &output, 1.0).expect("svg_to_png should succeed");
        assert_eq!(res.width, 10);
        assert_eq!(res.height, 10);

        let rendered = resvg::tiny_skia::Pixmap::decode_png(&fs::read(&output).expect("read png"))
            .expect("decode output png");
        assert!(
            rendered.pixels().iter().all(|px| px.alpha() == 0),
            "local file image href must not leak pixels into rendered PNG"
        );
    }

    #[test]
    fn svg_to_pdf_blocks_local_file_image_href() {
        let dir = tempdir().expect("tempdir");
        let secret_png = dir.path().join("secret.png");
        let mut secret = resvg::tiny_skia::Pixmap::new(4, 4).expect("secret pixmap");
        secret.fill(resvg::tiny_skia::Color::from_rgba8(255, 0, 0, 255));
        fs::write(&secret_png, secret.encode_png().expect("encode secret"))
            .expect("write secret png");

        let svg = format!(
            r#"<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><image href="{}" width="10" height="10"/></svg>"#,
            secret_png.display()
        );
        let input = dir.path().join("leak.svg");
        let output = dir.path().join("leak.pdf");
        fs::write(&input, svg.as_bytes()).expect("write svg");

        let res = svg_to_pdf(&input, &output).expect("svg_to_pdf should succeed");
        assert!(res.ok);
        let pdf = fs::read(&output).expect("read pdf");
        assert!(pdf.starts_with(b"%PDF-"));
        assert!(
            !pdf.windows(b"/Subtype /Image".len())
                .any(|w| w == b"/Subtype /Image"),
            "local file image href must not be embedded in rendered PDF"
        );
    }

    #[test]
    fn svg_to_png_allows_data_uri_image() {
        // 1x1 opaque red PNG (RGBA 255, 0, 0, 255)
        const RED_1X1_PNG_B64: &str =
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/iZk9HQAAAABJRU5ErkJggg==";
        let dir = tempdir().expect("tempdir");
        let svg = format!(
            r#"<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"><image href="data:image/png;base64,{RED_1X1_PNG_B64}" width="8" height="8"/></svg>"#
        );
        let input = dir.path().join("inline.svg");
        let output = dir.path().join("inline.png");
        fs::write(&input, svg.as_bytes()).expect("write svg");

        let res = svg_to_png(&input, &output, 1.0).expect("data URI SVG should succeed");
        assert_eq!(res.width, 8);
        assert_eq!(res.height, 8);

        let rendered = resvg::tiny_skia::Pixmap::decode_png(&fs::read(&output).expect("read png"))
            .expect("decode output png");
        let px = rendered.pixel(4, 4).expect("center pixel");
        assert_eq!(
            (px.red(), px.green(), px.blue(), px.alpha()),
            (255, 0, 0, 255)
        );
    }

    #[test]
    fn svg_to_png_rejects_oversized_dimensions() {
        let dir = tempdir().expect("tempdir");
        let input = dir.path().join("huge.svg");
        let output = dir.path().join("huge.png");
        fs::write(
            &input,
            br#"<svg xmlns="http://www.w3.org/2000/svg" width="20000" height="20000"/>"#,
        )
        .expect("write huge svg");

        let err = svg_to_png(&input, &output, 1.0).expect_err("20000x20000 must fail");
        assert_eq!(err.code, "IMAGE_TOO_LARGE");
    }

    #[test]
    fn svg_to_png_rejects_excessive_total_pixels() {
        let dir = tempdir().expect("tempdir");
        let input = dir.path().join("many_pixels.svg");
        let output = dir.path().join("many_pixels.png");
        // Each side is <= 16384, but 10000 * 10000 = 100_000_000 > 40_000_000.
        fs::write(
            &input,
            br#"<svg xmlns="http://www.w3.org/2000/svg" width="10000" height="10000"/>"#,
        )
        .expect("write large svg");

        let err = svg_to_png(&input, &output, 1.0).expect_err("100M pixels must fail");
        assert_eq!(err.code, "IMAGE_TOO_LARGE");
    }
}
