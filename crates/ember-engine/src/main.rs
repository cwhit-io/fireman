use clap::{Parser, Subcommand};
use ember_engine::{
    health_report, qpdf_check, qpdf_passthrough, svg_to_pdf, svg_to_png, EngineError, ErrorEnvelope,
};
use std::env;
use std::path::PathBuf;
use std::process::ExitCode;

#[derive(Parser)]
#[command(
    name = "ember-engine",
    version,
    about = "Standalone Rust rendering and PDF utility CLI for Fireman / Ember"
)]
struct Cli {
    #[command(subcommand)]
    command: Commands,
}

#[derive(Subcommand)]
enum Commands {
    /// Render an SVG file to a PNG image using resvg (no libcairo2 required)
    Svg2png {
        /// Path to source SVG file
        #[arg(long)]
        input: PathBuf,
        /// Path to output PNG file
        #[arg(long)]
        output: PathBuf,
        /// Resolution multiplier (e.g. 3.125 for 300 dpi from 96 dpi SVG)
        #[arg(long, default_value_t = 1.0, allow_hyphen_values = true)]
        scale: f32,
    },
    /// Convert an SVG file to a standalone vector PDF using svg2pdf
    Svg2pdf {
        /// Path to source SVG file
        #[arg(long)]
        input: PathBuf,
        /// Path to output PDF file
        #[arg(long)]
        output: PathBuf,
    },
    /// Check PDF structural integrity by wrapping `qpdf --check`
    QpdfCheck {
        /// Path to source PDF file
        #[arg(long)]
        input: PathBuf,
    },
    /// Pass a PDF through `qpdf` for structural rewrite or linearization
    Qpdf {
        /// Path to source PDF file
        #[arg(long)]
        input: PathBuf,
        /// Path to output PDF file
        #[arg(long)]
        output: PathBuf,
        /// Enable web/streaming linearization (`qpdf --linearize`)
        #[arg(long, default_value_t = false)]
        linearize: bool,
    },
    /// Report compiled engine features and external tool availability (qpdf, typst, pdfium)
    Health,
}

fn emit_json<T: serde::Serialize>(value: &T) -> ExitCode {
    match serde_json::to_string(value) {
        Ok(line) => {
            println!("{line}");
            ExitCode::SUCCESS
        }
        Err(err) => emit_error(EngineError::new(
            "JSON_SERIALIZE_ERROR",
            format!("failed to serialize JSON output: {err}"),
        )),
    }
}

fn emit_error(err: EngineError) -> ExitCode {
    let envelope = ErrorEnvelope::from_error(err);
    let serialized = serde_json::to_string(&envelope).unwrap_or_else(|_| {
        r#"{"ok":false,"error":{"code":"INTERNAL_ERROR","message":"failed to serialize error"}}"#
            .to_string()
    });
    eprintln!("{serialized}");
    ExitCode::FAILURE
}

fn main() -> ExitCode {
    let cli = Cli::parse();
    let qpdf_bin = env::var("EMBER_QPDF_BIN").unwrap_or_else(|_| "qpdf".to_string());

    match cli.command {
        Commands::Svg2png {
            input,
            output,
            scale,
        } => match svg_to_png(&input, &output, scale) {
            Ok(res) => emit_json(&res),
            Err(err) => emit_error(err),
        },
        Commands::Svg2pdf { input, output } => match svg_to_pdf(&input, &output) {
            Ok(res) => emit_json(&res),
            Err(err) => emit_error(err),
        },
        Commands::QpdfCheck { input } => match qpdf_check(&input, &qpdf_bin) {
            Ok(res) => emit_json(&res),
            Err(err) => emit_error(err),
        },
        Commands::Qpdf {
            input,
            output,
            linearize,
        } => match qpdf_passthrough(&input, &output, linearize, &qpdf_bin) {
            Ok(res) => emit_json(&res),
            Err(err) => emit_error(err),
        },
        Commands::Health => emit_json(&health_report()),
    }
}
