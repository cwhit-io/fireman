use std::fs;
use std::process::Command;
use tempfile::tempdir;

const BIN: &str = env!("CARGO_BIN_EXE_ember-engine");
const SAMPLE_SVG: &[u8] = include_bytes!("fixtures/ember_mark.svg");

#[test]
fn cli_health_outputs_json_ok() {
    let out = Command::new(BIN)
        .arg("health")
        .output()
        .expect("run ember-engine health");
    assert!(out.status.success());

    let json: serde_json::Value =
        serde_json::from_slice(&out.stdout).expect("stdout must be valid JSON");
    assert_eq!(json["ok"], true);
    assert_eq!(json["command"], "health");
    assert!(json["tools"]["qpdf"]["available"].is_boolean());
}

#[test]
fn cli_svg2png_and_svg2pdf_end_to_end() {
    let dir = tempdir().expect("tempdir");
    let svg_path = dir.path().join("mark.svg");
    let png_path = dir.path().join("mark.png");
    let pdf_path = dir.path().join("mark.pdf");
    fs::write(&svg_path, SAMPLE_SVG).expect("write svg");

    let png_out = Command::new(BIN)
        .args([
            "svg2png",
            "--input",
            svg_path.to_str().unwrap(),
            "--output",
            png_path.to_str().unwrap(),
            "--scale",
            "2.0",
        ])
        .output()
        .expect("run svg2png");
    assert!(
        png_out.status.success(),
        "stderr: {}",
        String::from_utf8_lossy(&png_out.stderr)
    );
    let png_json: serde_json::Value =
        serde_json::from_slice(&png_out.stdout).expect("svg2png JSON stdout");
    assert_eq!(png_json["ok"], true);
    assert_eq!(png_json["width"], 240);
    assert_eq!(png_json["height"], 120);
    assert!(fs::read(&png_path)
        .expect("read png")
        .starts_with(b"\x89PNG"));

    let pdf_out = Command::new(BIN)
        .args([
            "svg2pdf",
            "--input",
            svg_path.to_str().unwrap(),
            "--output",
            pdf_path.to_str().unwrap(),
        ])
        .output()
        .expect("run svg2pdf");
    assert!(
        pdf_out.status.success(),
        "stderr: {}",
        String::from_utf8_lossy(&pdf_out.stderr)
    );
    let pdf_json: serde_json::Value =
        serde_json::from_slice(&pdf_out.stdout).expect("svg2pdf JSON stdout");
    assert_eq!(pdf_json["ok"], true);
    assert!(fs::read(&pdf_path).expect("read pdf").starts_with(b"%PDF-"));
}

#[test]
fn cli_bad_svg_prints_structured_error_to_stderr() {
    let dir = tempdir().expect("tempdir");
    let bad_svg = dir.path().join("bad.svg");
    let out_png = dir.path().join("out.png");
    fs::write(&bad_svg, b"<<<not xml>>>").expect("write bad svg");

    let out = Command::new(BIN)
        .args([
            "svg2png",
            "--input",
            bad_svg.to_str().unwrap(),
            "--output",
            out_png.to_str().unwrap(),
        ])
        .output()
        .expect("run svg2png on bad input");

    assert!(!out.status.success());
    let err_json: serde_json::Value =
        serde_json::from_slice(&out.stderr).expect("stderr must be structured JSON");
    assert_eq!(err_json["ok"], false);
    assert_eq!(err_json["error"]["code"], "SVG_PARSE_ERROR");
}

#[test]
fn cli_negative_scale_prints_structured_json_error() {
    let dir = tempdir().expect("tempdir");
    let svg_path = dir.path().join("mark.svg");
    let png_path = dir.path().join("mark.png");
    fs::write(&svg_path, SAMPLE_SVG).expect("write svg");

    let out = Command::new(BIN)
        .args([
            "svg2png",
            "--input",
            svg_path.to_str().unwrap(),
            "--output",
            png_path.to_str().unwrap(),
            "--scale",
            "-1.0",
        ])
        .output()
        .expect("run svg2png with negative scale");

    assert!(!out.status.success());
    let err_json: serde_json::Value =
        serde_json::from_slice(&out.stderr).expect("stderr must be structured JSON");
    assert_eq!(err_json["ok"], false);
    assert_eq!(err_json["error"]["code"], "INVALID_SCALE");
}

#[test]
fn cli_oversized_svg_prints_image_too_large_json() {
    let dir = tempdir().expect("tempdir");
    let svg_path = dir.path().join("huge.svg");
    let png_path = dir.path().join("huge.png");
    fs::write(
        &svg_path,
        br#"<svg xmlns="http://www.w3.org/2000/svg" width="20000" height="20000"/>"#,
    )
    .expect("write huge svg");

    let out = Command::new(BIN)
        .args([
            "svg2png",
            "--input",
            svg_path.to_str().unwrap(),
            "--output",
            png_path.to_str().unwrap(),
        ])
        .output()
        .expect("run svg2png on huge svg");

    assert!(!out.status.success());
    let err_json: serde_json::Value =
        serde_json::from_slice(&out.stderr).expect("stderr must be structured JSON");
    assert_eq!(err_json["ok"], false);
    assert_eq!(err_json["error"]["code"], "IMAGE_TOO_LARGE");
}
