"""Fireman PrintOps MCP server.

Exposes tools that call the live Fireman HTTP API at FIREMAN_BASE_URL
(default http://127.0.0.1:8085). Does not talk to CUPS/Fiery itself.

Transports:
  stdio (default) — Cursor / Claude Desktop / local MCP clients
  streamable-http / http — optional remote MCP (bind 127.0.0.1 only)
  sse             — legacy HTTP transport

HTTP MCP always uses EmberLoginOAuthProvider (OAuth 2.1/PKCE + Ember
username/password). MCP↔Fireman remains FIREMAN_API_TOKEN bearer.
"""

from __future__ import annotations

import argparse
import logging
import os
import time
from typing import Annotated, Any, Literal

from fastmcp import FastMCP
from pydantic import Field
from starlette.middleware import Middleware

from fireman_mcp.auth import (
    _QueryCredentialMiddleware,
    build_ember_auth,
    public_hostnames,
    register_login_routes,
)
from fireman_mcp.client import (
    IMPOSE_PATH,
    PRODUCT_TYPES,
    SEND_PATH,
    UPLOAD_PATH,
    WAIT_STATUSES,
    FiremanClient,
    error_payload,
    job_as_dict,
    load_pdf_source,
)

logger = logging.getLogger("fireman_mcp")
if not logging.getLogger().handlers:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

oauth_provider = build_ember_auth()
mcp = FastMCP(
    "Fireman PrintOps",
    auth=oauth_provider,
)
register_login_routes(mcp, oauth_provider)


DuplexMode = Literal["simplex", "duplex_long", "duplex_short"]
FitMode = Literal["cover", "center"]

DuplexArg = Annotated[
    DuplexMode | None,
    Field(
        description=(
            "Per-job duplex override (Fireman API DuplexMode): "
            "'simplex' = 1-sided, 'duplex_long' = 2-sided long-edge, "
            "'duplex_short' = 2-sided short-edge. Omit/null to use the "
            "job/template/preset default."
        )
    ),
]
FitArg = Annotated[
    FitMode | None,
    Field(
        description=(
            "Per-job fit mode used at imposition (Fireman PrintJob.FitMode): "
            "'cover' = stretch artwork to fill trim + bleed (Fireman default); "
            "'center' = actual size, fitted inside the cut size and centred. "
            "Omit/null to keep the job's current setting."
        )
    ),
]


def _client() -> FiremanClient:
    return FiremanClient()


def _option_params(duplex: str | None, fit_mode: str | None) -> list[str]:
    names: list[str] = []
    if duplex:
        names.append("duplex")
    if fit_mode:
        names.append("fit_mode")
    return names


def _product_type_note(product_type: str) -> str | None:
    if product_type and product_type not in PRODUCT_TYPES:
        return (
            f"product_type {product_type!r} is not one of Fireman's choices "
            f"{list(PRODUCT_TYPES)}; it was stored as given."
        )
    return None


def _poll_job(
    client: FiremanClient, job_id: str, wait_seconds: float, poll_interval: float
) -> tuple[dict[str, Any], bool]:
    """Poll GET /api/jobs/{id} until status leaves pending/processing.

    Returns (last_job, settled).
    """
    deadline = time.monotonic() + max(0.0, wait_seconds)
    last = job_as_dict(client.get_job(job_id))
    while True:
        status = str(last.get("status") or "").lower()
        if status not in WAIT_STATUSES:
            return last, True
        if time.monotonic() >= deadline:
            return last, False
        time.sleep(max(0.1, poll_interval))
        last = job_as_dict(client.get_job(job_id))


@mcp.tool()
def fireman_health() -> dict[str, Any]:
    """Health check: GET /api/hello on the live Fireman PrintOps API.

    Also reports which per-job options (duplex, fit_mode) the live API
    accepts on upload / impose / send.
    """
    client = _client()
    try:
        body = client.hello()
        result: dict[str, Any] = {
            "ok": True,
            "base_url": client.base_url.rstrip("/"),
            "body": body,
        }
        try:
            result["job_option_support"] = client.job_option_support()
        except Exception as exc:  # capability probe is best-effort
            result["job_option_support"] = {"error": str(exc)}
        return result
    except Exception as exc:
        return error_payload(exc)


@mcp.tool()
def fireman_list_jobs() -> dict[str, Any]:
    """List the most recent print jobs (GET /api/jobs/, up to 100)."""
    try:
        jobs = _client().list_jobs()
        count = len(jobs) if isinstance(jobs, list) else None
        return {"ok": True, "count": count, "jobs": jobs}
    except Exception as exc:
        return error_payload(exc)


@mcp.tool()
def fireman_get_job(job_id: str) -> dict[str, Any]:
    """Get one print job by UUID (GET /api/jobs/{job_id})."""
    try:
        job = _client().get_job(job_id)
        return {"ok": True, "job": job}
    except Exception as exc:
        return error_payload(exc)


@mcp.tool()
def fireman_get_job_file(job_id: str) -> dict[str, Any]:
    """Get the absolute file path of a job's original uploaded PDF (GET /api/jobs/{job_id}/file).

    The path is on the Fireman server's disk. A local tool on that machine can
    open it directly. Read-only: this does not change the job.
    """
    try:
        return {"ok": True, **_client().get_job_file(job_id)}
    except Exception as exc:
        return error_payload(exc)


@mcp.tool()
def fireman_list_imposition_templates() -> dict[str, Any]:
    """List imposition templates (GET /api/impose/templates). Read-only.

    Each template has id, name, sheet_width / sheet_height (points; 72 pt =
    1 in) and the columns x rows grid. Pass a template id to fireman_impose
    (impose only, no print) or impose_template_id on fireman_upload_and_print.
    """
    try:
        templates = _client().list_templates()
        if isinstance(templates, list):
            for t in templates:
                if isinstance(t, dict):
                    try:
                        w = float(t.get("sheet_width") or 0) / 72
                        h = float(t.get("sheet_height") or 0) / 72
                        t["sheet_size_in"] = f"{w:.4g} x {h:.4g}"
                        t["up"] = int(t.get("columns") or 0) * int(t.get("rows") or 0)
                    except (TypeError, ValueError):
                        pass
        count = len(templates) if isinstance(templates, list) else None
        return {"ok": True, "count": count, "templates": templates}
    except Exception as exc:
        return error_payload(exc)


@mcp.tool()
def fireman_upload(
    file_path: str = "",
    pdf_base64: str = "",
    name: str = "",
    product_type: str = "",
    printer_profile_id: int = 0,
    file_url: str = "",
    duplex: DuplexArg = None,
    fit_mode: FitArg = None,
) -> dict[str, Any]:
    """Upload a PDF and create a PrintJob (POST /api/jobs/upload). No print.

    Provide exactly one PDF source:
      - file_url: https:// direct-download link. The MCP server fetches it
        server-side (https only, public hosts only, max 50 MB by default,
        60 s timeout, up to 5 redirects; body must start with %PDF). Best
        choice for remote MCP clients. Use a direct/signed download link,
        not a share/preview page.
      - file_path: local path on the MCP host (only useful for local clients).
      - pdf_base64: raw or data-URL base64 (small files only).
    name: job name (defaults to the file name). Preserved for every source.
    product_type: business_card, postcard, rack_card, flyer, brochure,
      envelope, sticker, or other.
    Optional printer_profile_id assigns a per-job PrinterProfile override; a
    template with a paired PrinterProfile is still required for impose/send.
    Optional duplex / fit_mode set the job's double-sided and fit options
    (exact Fireman enums). If the live Fireman API does not accept them yet,
    the tool refuses before uploading rather than silently dropping them.

    Fireman then runs process_job_task (metadata + optional imposition).
    This tool never sends to the printer.
    """
    try:
        client = _client()
        client.require_params("post", UPLOAD_PATH, _option_params(duplex, fit_mode))
        filename, content, source = load_pdf_source(
            file_path=file_path or None,
            pdf_base64=pdf_base64 or None,
            file_url=file_url or None,
        )
        profile_id = printer_profile_id if printer_profile_id else None
        job = client.upload_pdf(
            filename=filename,
            content=content,
            name=name or filename,
            product_type=product_type,
            printer_profile_id=profile_id,
            duplex=duplex,
            fit_mode=fit_mode,
        )
        notes = [
            "Job created and process_job_task queued. "
            + (
                f"printer_profile_id={profile_id}."
                if profile_id
                else (
                    "No printer_profile assigned; the template's paired "
                    "PrinterProfile is used at impose/send."
                )
            )
        ]
        pt_note = _product_type_note(product_type)
        if pt_note:
            notes.append(pt_note)
        return {
            "ok": True,
            "job": job,
            "source": source,
            "options": {"duplex": duplex, "fit_mode": fit_mode},
            "note": " ".join(notes),
        }
    except Exception as exc:
        return error_payload(exc)


@mcp.tool()
def fireman_impose(
    job_id: str,
    template_id: int,
    duplex: DuplexArg = None,
    fit_mode: FitArg = None,
    wait_seconds: float = 30.0,
    poll_interval: float = 1.0,
) -> dict[str, Any]:
    """Impose an existing job with an imposition template. Does NOT print.

    Calls POST /api/impose/{job_id}/impose?template_id=... which runs
    impose_job_task and writes job.imposed_file (status -> imposed, or
    error with error_message). Nothing is sent to the Fiery/CUPS; use
    fireman_send separately (operator-approved) to print.

    template_id: an id from fireman_list_imposition_templates (validated
    first; Fireman would otherwise silently fall back to the job's own
    template or skip imposition).
    duplex: 'duplex_long'/'duplex_short' impose double-sided (each source
    page fills its own sheet so fronts/backs line up); 'simplex' gangs pages
    single-sided. fit_mode: 'cover' (stretch to trim + bleed) or 'center'
    (actual size, centred in the cut size). Both are exact Fireman enums;
    if the live API does not accept them yet the tool refuses (no impose).
    wait_seconds: how long to poll the job afterwards (0 = don't wait).
    """
    client = _client()
    try:
        if not template_id or template_id <= 0:
            raise ValueError(
                "template_id is required (see fireman_list_imposition_templates)"
            )
        client.require_params("post", IMPOSE_PATH, _option_params(duplex, fit_mode))
        template = client.get_template(template_id)  # 404 -> FiremanError
        before = job_as_dict(client.get_job(job_id))  # 404 -> FiremanError
        queued = client.impose_job(
            job_id, template_id, duplex=duplex, fit_mode=fit_mode
        )
        last, settled = _poll_job(client, job_id, wait_seconds, poll_interval)
        status = str(last.get("status") or "").lower()
        if status == "error":
            note = (
                f"Imposition failed: {last.get('error_message') or 'see Fireman logs'}"
            )
        elif settled:
            note = f"Imposition finished (status={status!r}). Not sent to any printer."
        else:
            note = (
                f"Imposition queued; job still {status!r} after {wait_seconds}s. "
                "Poll fireman_get_job. Not sent to any printer."
            )
        return {
            "ok": status != "error",
            "job_id": job_id,
            "template": template,
            "options": {"duplex": duplex, "fit_mode": fit_mode},
            "status_before": before.get("status"),
            "impose": queued,
            "job": last,
            "printed": False,
            "note": note,
        }
    except Exception as exc:
        return error_payload(exc)


@mcp.tool()
def fireman_list_printer_profiles() -> dict[str, Any]:
    """List active printer profiles (GET /api/routing/printer-profiles).

    Each profile pairs print settings (copies, duplex, color_mode, finishing,
    fiery_options, extra_lpr_options, fiery_preset_id, queue/Hold) with a
    PaperStock (paper_stock_key) carrying the Fiery media identity. Print path
    is Fiery/CUPS, not Brother email-to-print.
    """
    try:
        profiles = _client().list_printer_profiles()
        count = len(profiles) if isinstance(profiles, list) else None
        return {"ok": True, "count": count, "printer_profiles": profiles}
    except Exception as exc:
        return error_payload(exc)


@mcp.tool()
def fireman_list_presets() -> dict[str, Any]:
    """Deprecated alias for fireman_list_printer_profiles."""
    result = fireman_list_printer_profiles()
    if result.get("ok") and "printer_profiles" in result:
        result = {**result, "presets": result["printer_profiles"]}
    return result


@mcp.tool()
def fireman_send(
    job_id: str,
    printer_profile_id: int = 0,
    duplex: DuplexArg = None,
) -> dict[str, Any]:
    """Queue a job to the Fiery via Fireman (POST /api/routing/{job_id}/send).

    This only enqueues send_job_task, which resolves the job's JobSpec from
    its imposition template + paired PrinterProfile (and JobSpec snapshot) and
    uses job.imposed_file or job.file to reach the Fiery. Pass
    printer_profile_id to override the template's profile for this job before
    queueing.
    duplex overrides the profile's duplex for this send only (exact Fireman
    enum: simplex / duplex_long / duplex_short). If the live API does not
    accept it yet, the tool refuses and nothing is sent.
    Fit/scaling is baked in at imposition (fit_mode on fireman_impose /
    fireman_upload); the send path always prints at actual size
    (fit-to-page=false, EFScaleToFit=OFF).

    This submits a real print path. Confirm with an operator before use.
    """
    try:
        client = _client()
        client.require_params("post", SEND_PATH, _option_params(duplex, None))
        profile_id = printer_profile_id if printer_profile_id else None
        result = client.send_job(job_id, printer_profile_id=profile_id, duplex=duplex)
        return {
            "ok": True,
            "queued": result,
            "options": {"duplex": duplex},
            "note": (
                "send_job_task queued. The job must have an imposition template "
                "with a paired PrinterProfile or a per-job printer_profile; "
                "otherwise Celery logs a warning and does not print. Check "
                "Fireman job status / celery logs; do not assume paper came out."
            ),
        }
    except Exception as exc:
        return error_payload(exc)


@mcp.tool()
def fireman_upload_and_print(
    file_path: str = "",
    pdf_base64: str = "",
    name: str = "",
    product_type: str = "",
    wait_seconds: float = 15.0,
    poll_interval: float = 0.5,
    impose_template_id: int = 0,
    printer_profile_id: int = 0,
    file_url: str = "",
    duplex: DuplexArg = None,
    fit_mode: FitArg = None,
) -> dict[str, Any]:
    """Upload a PDF then queue send-to-printer on the live Fireman API.

    PDF source: exactly one of file_url (https direct-download link fetched
    server-side; https + public hosts only, max 50 MB default, 60 s timeout,
    must start with %PDF), file_path (path on the MCP host), or pdf_base64
    (small files only). Prefer file_url from remote MCP clients.
    name / product_type are preserved for every source.

    duplex (simplex / duplex_long / duplex_short) and fit_mode (cover /
    center) are exact Fireman enums. They are set on the job at upload (so
    imposition uses them) and duplex is also passed to send. If the live
    API does not accept them yet, the tool refuses before uploading.

    Steps:
      0. If file_url: fetch the PDF server-side (fails before any upload)
      1. POST /api/jobs/upload (optional printer_profile_id, duplex, fit_mode)
      2. Optionally POST /api/impose/{id}/impose if impose_template_id > 0
      3. Poll GET /api/jobs/{id} until status leaves pending/processing,
         or wait_seconds elapses
      4. POST /api/routing/{id}/send (optional printer_profile_id, duplex)

    Limitations:
      - send_job_task needs an imposition template whose paired PrinterProfile
        resolves a JobSpec. Pass impose_template_id or use fireman_impose
        before fireman_send; a per-job printer_profile_id can override it.
      - Without a template, process_job_task may leave status=processing.
      - Polling cannot wait for paper; send only queues Celery.
      - Print path is Fiery/CUPS (e.g. fiery_hold), not Brother email.

    To impose without printing use fireman_upload + fireman_impose.
    This submits a real print path. Confirm with an operator before use.
    """
    client = _client()
    notes: list[str] = []
    try:
        # Capability checks first: refuse before any side effect.
        client.require_params("post", UPLOAD_PATH, _option_params(duplex, fit_mode))
        client.require_params("post", SEND_PATH, _option_params(duplex, None))
        if impose_template_id:
            client.get_template(impose_template_id)  # 404 before upload
        filename, content, source = load_pdf_source(
            file_path=file_path or None,
            pdf_base64=pdf_base64 or None,
            file_url=file_url or None,
        )
        profile_id = printer_profile_id if printer_profile_id else None
        job = job_as_dict(
            client.upload_pdf(
                filename=filename,
                content=content,
                name=name or filename,
                product_type=product_type,
                template_id=impose_template_id or None,
                printer_profile_id=profile_id,
                duplex=duplex,
                fit_mode=fit_mode,
            )
        )
        job_id = str(job.get("id") or "")
        if not job_id:
            return {"ok": False, "error": "Upload succeeded but no job id", "job": job}
        pt_note = _product_type_note(product_type)
        if pt_note:
            notes.append(pt_note)

        impose_result = None
        if impose_template_id:
            impose_result = client.impose_job(job_id, impose_template_id)
            notes.append(
                f"Queued impose_job_task with template_id={impose_template_id}."
            )

        last, settled = _poll_job(client, job_id, wait_seconds, poll_interval)
        if not settled:
            notes.append(
                f"Timed out after {wait_seconds}s waiting for job status "
                f"(last status={last.get('status')!r}). Sending anyway."
            )

        send_result = client.send_job(
            job_id, printer_profile_id=profile_id, duplex=duplex
        )
        notes.append(
            "send_job_task queued. The job needs a template with a paired "
            "PrinterProfile or a printer_profile override, or the worker will "
            "not print. First real print needs operator/CoS approval."
        )
        return {
            "ok": True,
            "job_id": job_id,
            "source": source,
            "options": {"duplex": duplex, "fit_mode": fit_mode},
            "job_after_wait": last,
            "impose": impose_result,
            "send": send_result,
            "notes": notes,
        }
    except Exception as exc:
        payload = error_payload(exc)
        payload["notes"] = notes
        return payload


def _refuse_public_bind(host: str) -> None:
    if host in {"0.0.0.0", "::", "[::]"}:
        raise SystemExit(
            f"Refuse to bind {host}. MCP HTTP stays on 127.0.0.1; "
            "publish it via the Ember proxy or a tunnel, not 0.0.0.0."
        )


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(
        description="Fireman PrintOps MCP server (wraps live HTTP API)."
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http", "http", "sse"),
        default=os.environ.get("MCP_TRANSPORT", "stdio"),
        help="stdio for local MCP clients (default); HTTP/SSE optional.",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("MCP_HOST", "127.0.0.1"),
        help="Bind host for HTTP/SSE (default 127.0.0.1). Ignored for stdio.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("MCP_PORT", "8766")),
        help="Bind port for HTTP/SSE (default 8766). Ignored for stdio.",
    )
    args = parser.parse_args(argv)

    if args.transport == "stdio":
        mcp.run(transport="stdio")
        return

    _refuse_public_bind(args.host)
    if mcp.auth is None:
        raise SystemExit(
            "Refuse to serve HTTP MCP without EmberLoginOAuthProvider. "
            "Never start streamable-http without auth."
        )
    # HTTP. Bind 127.0.0.1 only. A tunnel, or Ember's proxy, presents the
    # public Host header, so every accepted hostname is listed here.
    hosts = public_hostnames()
    mcp.run(
        transport=args.transport,
        host=args.host,
        port=args.port,
        host_origin_protection=True,
        allowed_hosts=[
            "127.0.0.1:*",
            "localhost:*",
            "[::1]:*",
            *(h for host in hosts for h in (host, f"{host}:*")),
        ],
        allowed_origins=[
            *(f"https://{host}" for host in hosts),
            "http://127.0.0.1:*",
            "http://localhost:*",
        ],
        # The Composio bridge POSTs /token with client credentials in the
        # query string; the OAuth SDK only reads the form body.
        middleware=[Middleware(_QueryCredentialMiddleware)],
    )


@mcp.tool()
def fireman_estimate_options() -> dict[str, Any]:
    """List what an estimate part can use (GET /api/estimates/options). Read-only.

    Returns job_types (sheet, booklet, cut_9_5x13, envelope), stocks (each with
    a key such as "8.5x11-60-omnilux" to pass as stock_key), and ink choices
    (color / bw). Sheet parts also need a template id from
    fireman_list_imposition_templates.
    """
    try:
        return {"ok": True, **_client().estimate_options()}
    except Exception as exc:
        return error_payload(exc)


@mcp.tool()
def fireman_create_estimate(
    title: str,
    lines: list[dict[str, Any]],
    ministry: str = "",
    gl_number: str = "",
    account_name: str = "",
    notes: str = "",
) -> dict[str, Any]:
    """Create and price an estimate (POST /api/estimates/). It appears in Ember's Estimates list.

    lines holds exactly one part. Its fields are the same as the Ember estimate
    form: job_type ("sheet" by default), quantity, template (imposition template
    id, required for sheet parts), stock_key (from fireman_estimate_options),
    sides (1 or 2), side1 / side2 ("color" or "bw"), spoilage_pct, staples_each.
    Booklets also take booklet_size, inside_pages, inside_stock_key,
    cover_pages, cover_stock_key. Omitted fields take the Ember form defaults.

    Returns the saved estimate with its total, per_piece, one_line summary,
    and the URL to open it in Ember.
    """
    body = {
        "title": title,
        "lines": lines,
        "ministry": ministry,
        "gl_number": gl_number,
        "account_name": account_name,
        "notes": notes,
    }
    try:
        estimate = _client().create_estimate(body)
        return {"ok": True, "estimate": estimate}
    except Exception as exc:
        return error_payload(exc)


@mcp.tool()
def fireman_create_link(
    destination: str, vanity: str = "", note: str = ""
) -> dict[str, Any]:
    """Create a short link with a QR code (POST /api/links/). It appears in Ember's Links list.

    destination is the URL people will open. vanity is an optional custom short
    name. note is an internal label shown only in Ember. Requires Zipline to be
    configured in Ember.
    """
    try:
        link = _client().create_link(destination, vanity, note)
        return {"ok": True, "link": link}
    except Exception as exc:
        return error_payload(exc)


if __name__ == "__main__":
    main()
