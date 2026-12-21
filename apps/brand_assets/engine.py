"""Feature-flagged SVG rendering shim for brand assets.

When ``settings.EMBER_ENGINE_BIN`` is configured (via the ``EMBER_ENGINE_BIN``
environment variable), SVG -> PNG and SVG -> PDF conversions are delegated to
the standalone Rust ``ember-engine`` CLI binary (``resvg`` + ``svg2pdf``).

When unset or empty, conversions fall back to the existing ``cairosvg``
implementation so rollout is completely reversible.
"""

from __future__ import annotations

import json
import logging
import subprocess
import tempfile
from pathlib import Path

from django.conf import settings

logger = logging.getLogger(__name__)

EMBER_ENGINE_TIMEOUT = 30


class EmberEngineError(RuntimeError):
    """Raised when the external ``ember-engine`` binary fails."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "ENGINE_ERROR",
        stderr: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.stderr = stderr


def get_ember_engine_bin() -> str:
    """Return the configured ``ember-engine`` binary path, or empty string."""
    return str(getattr(settings, "EMBER_ENGINE_BIN", "") or "").strip()


def _parse_engine_error(stderr: str, returncode: int) -> tuple[str, str]:
    """Extract structured ``(code, message)`` from ``ember-engine`` JSON stderr."""
    raw = stderr.strip()
    if raw:
        try:
            payload = json.loads(raw)
            err = payload.get("error") or {}
            code = str(err.get("code") or "ENGINE_ERROR")
            msg = str(err.get("message") or raw)
            return code, msg
        except ValueError:
            return "ENGINE_ERROR", raw
    return "ENGINE_ERROR", f"ember-engine exited with status {returncode}"


def _run_ember_engine(
    engine_bin: str,
    subcommand: str,
    svg_bytes: bytes,
    output_ext: str,
    extra_args: list[str] | None = None,
) -> bytes:
    with tempfile.TemporaryDirectory(prefix="ember-engine-") as tmp:
        tmp_dir = Path(tmp)
        in_path = tmp_dir / "input.svg"
        out_path = tmp_dir / f"output.{output_ext}"
        in_path.write_bytes(svg_bytes)

        cmd = [
            engine_bin,
            subcommand,
            "--input",
            str(in_path),
            "--output",
            str(out_path),
            *(extra_args or []),
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=EMBER_ENGINE_TIMEOUT,
                check=False,
            )
        except FileNotFoundError as exc:
            raise EmberEngineError(
                f"ember-engine binary not found: {engine_bin}",
                code="ENGINE_NOT_FOUND",
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise EmberEngineError(
                f"ember-engine {subcommand} timed out after {EMBER_ENGINE_TIMEOUT}s",
                code="ENGINE_TIMEOUT",
            ) from exc
        except OSError as exc:
            raise EmberEngineError(
                f"failed to execute ember-engine ({engine_bin}): {exc}",
                code="ENGINE_EXEC_ERROR",
            ) from exc

        if proc.returncode != 0:
            code, msg = _parse_engine_error(proc.stderr, proc.returncode)
            raise EmberEngineError(msg, code=code, stderr=proc.stderr)

        if not out_path.is_file():
            raise EmberEngineError(
                f"ember-engine {subcommand} succeeded without creating output file",
                code="ENGINE_NO_OUTPUT",
                stderr=proc.stderr,
            )

        return out_path.read_bytes()


def render_svg_to_png(svg_bytes: bytes, *, scale: float) -> bytes:
    """Render SVG bytes to PNG using ``ember-engine`` if enabled, else ``cairosvg``."""
    engine_bin = get_ember_engine_bin()
    if engine_bin:
        return _run_ember_engine(
            engine_bin,
            "svg2png",
            svg_bytes,
            "png",
            extra_args=["--scale", f"{scale:g}"],
        )

    import cairosvg

    return cairosvg.svg2png(bytestring=svg_bytes, scale=scale)


def render_svg_to_pdf(svg_bytes: bytes) -> bytes:
    """Convert SVG bytes to PDF using ``ember-engine`` if enabled, else ``cairosvg``."""
    engine_bin = get_ember_engine_bin()
    if engine_bin:
        return _run_ember_engine(engine_bin, "svg2pdf", svg_bytes, "pdf")

    import cairosvg

    return cairosvg.svg2pdf(bytestring=svg_bytes)
