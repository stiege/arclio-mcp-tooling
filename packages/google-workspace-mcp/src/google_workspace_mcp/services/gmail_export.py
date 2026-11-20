"""
Save a Gmail message to disk as the original .eml plus a rendered PDF.

Used to keep supplier receipts and order confirmations as records: the .eml is
the untouched original (headers included), the PDF is what a person reads.
"""

import base64
import html
import logging
import shutil
import subprocess
import tempfile
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

CHROMIUM_CANDIDATES = ("chromium", "chromium-browser", "google-chrome")
RENDER_TIMEOUT_SECONDS = 60


def parse_eml(raw: bytes) -> EmailMessage:
    """Parse raw RFC 822 bytes into an EmailMessage."""
    return BytesParser(policy=policy.default).parsebytes(raw)


def _inline_cid_images(body_html: str, msg: EmailMessage) -> str:
    """Replace cid: references with data: URIs from the message's own parts."""
    for part in msg.walk():
        cid = part.get("Content-ID")
        if not cid or part.get_content_maintype() != "image":
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        data_uri = f"data:{part.get_content_type()};base64,{base64.b64encode(payload).decode('ascii')}"
        body_html = body_html.replace(f"cid:{cid.strip('<>')}", data_uri)
    return body_html


def build_print_html(msg: EmailMessage) -> str:
    """Build a printable HTML page: a header block followed by the message body.

    Prefers the HTML part; falls back to the plain-text part in a <pre>.
    Raises ValueError if the message has no text body at all.
    """
    header_rows = "".join(
        f"<tr><th>{name}</th><td>{html.escape(str(msg.get(name, '')))}</td></tr>"
        for name in ("From", "To", "Cc", "Date", "Subject")
        if msg.get(name)
    )
    header = (
        '<table style="font:13px sans-serif;border-collapse:collapse;margin:0 0 12px;width:100%">'
        f'{header_rows}</table><hr style="margin:0 0 12px">'
    )

    html_part = msg.get_body(preferencelist=("html",))
    if html_part is not None:
        body = _inline_cid_images(html_part.get_content(), msg)
    else:
        text_part = msg.get_body(preferencelist=("plain",))
        if text_part is None:
            raise ValueError("Message has neither an HTML nor a plain-text body")
        body = f'<pre style="white-space:pre-wrap;font:13px monospace">{html.escape(text_part.get_content())}</pre>'

    style = "<style>th{text-align:left;padding:2px 12px 2px 0;vertical-align:top;white-space:nowrap}td{padding:2px 0}</style>"
    return f'<!doctype html><html><head><meta charset="utf-8">{style}</head><body>{header}{body}</body></html>'


def find_chromium() -> str:
    """Return the path to a Chromium/Chrome binary, or raise if none is installed."""
    for name in CHROMIUM_CANDIDATES:
        path = shutil.which(name)
        if path:
            return path
    raise RuntimeError(f"No Chromium found on PATH (tried {', '.join(CHROMIUM_CANDIDATES)}); needed to render the PDF")


def render_pdf(page_html: str, pdf_path: Path) -> None:
    """Render HTML to PDF with headless Chromium. Raises on failure."""
    chromium = find_chromium()
    with tempfile.TemporaryDirectory() as tmp:
        html_path = Path(tmp) / "message.html"
        html_path.write_text(page_html, encoding="utf-8")
        result = subprocess.run(
            [
                chromium,
                "--headless",
                "--disable-gpu",
                "--no-pdf-header-footer",
                f"--user-data-dir={tmp}/profile",
                f"--print-to-pdf={pdf_path}",
                html_path.as_uri(),
            ],
            capture_output=True,
            text=True,
            timeout=RENDER_TIMEOUT_SECONDS,
            check=False,
        )
    if result.returncode != 0 or not pdf_path.exists() or pdf_path.stat().st_size == 0:
        raise RuntimeError(f"Chromium failed to render {pdf_path} (exit {result.returncode}): {result.stderr.strip()[-500:]}")


def save_message(gmail_api: Any, message_id: str, output_dir: str, basename: str) -> dict[str, Any]:
    """Save a message as <basename>.eml and <basename>.pdf in output_dir.

    Args:
        gmail_api: an authorised Gmail API resource (GmailService().service).
        message_id: Gmail message ID.
        output_dir: existing directory to write into.
        basename: file name without extension.

    Refuses to overwrite existing files. Raises on any failure; if the PDF
    render fails, the .eml already written is removed so no half-pair is left.
    """
    out = Path(output_dir)
    if not out.is_dir():
        raise ValueError(f"Output directory does not exist: {output_dir}")
    if not basename or "/" in basename:
        raise ValueError(f"basename must be a plain file name without '/': {basename!r}")
    eml_path = out / f"{basename}.eml"
    pdf_path = out / f"{basename}.pdf"
    for path in (eml_path, pdf_path):
        if path.exists():
            raise FileExistsError(f"Refusing to overwrite {path}")

    response = gmail_api.users().messages().get(userId="me", id=message_id, format="raw").execute()
    raw = base64.urlsafe_b64decode(response["raw"])
    msg = parse_eml(raw)
    page_html = build_print_html(msg)

    eml_path.write_bytes(raw)
    try:
        render_pdf(page_html, pdf_path)
    except Exception:
        eml_path.unlink(missing_ok=True)
        raise

    logger.info(f"Saved message {message_id} to {eml_path} and {pdf_path}")
    return {
        "eml_path": str(eml_path),
        "pdf_path": str(pdf_path),
        "subject": str(msg.get("Subject", "")),
        "from": str(msg.get("From", "")),
        "date": str(msg.get("Date", "")),
    }
