"""
Unit tests for saving a Gmail message as .eml + PDF.
"""

import base64
import shutil
from email.message import EmailMessage
from unittest.mock import MagicMock, patch

import pytest
from google_workspace_mcp.services import gmail_export
from google_workspace_mcp.services.gmail_export import build_print_html, parse_eml, save_message

PNG_1PX = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


def _html_message() -> bytes:
    msg = EmailMessage()
    msg["From"] = "Shop <sales@shop.example>"
    msg["To"] = "alex@example.com"
    msg["Date"] = "Fri, 30 Oct 2026 01:13:12 +0000"
    msg["Subject"] = "Order #42 <received>"
    msg.set_content("Plain fallback")
    msg.add_alternative('<p>Total: <b>£64.73</b></p><img src="cid:logo@shop">', subtype="html")
    msg.get_payload()[1].add_related(PNG_1PX, maintype="image", subtype="png", cid="<logo@shop>")
    return msg.as_bytes()


def _plain_message() -> bytes:
    msg = EmailMessage()
    msg["From"] = "sales@shop.example"
    msg["Subject"] = "Order"
    msg.set_content("Total: £6.98 <inc VAT>")
    return msg.as_bytes()


def _api_returning(raw: bytes) -> MagicMock:
    api = MagicMock()
    api.users.return_value.messages.return_value.get.return_value.execute.return_value = {
        "raw": base64.urlsafe_b64encode(raw).decode("ascii")
    }
    return api


class TestBuildPrintHtml:
    def test_html_body_with_escaped_headers_and_inlined_cid(self):
        page = build_print_html(parse_eml(_html_message()))
        assert "Total: <b>£64.73</b>" in page
        assert "Order #42 &lt;received&gt;" in page
        assert "cid:logo@shop" not in page
        assert "data:image/png;base64," in page

    def test_plain_text_fallback_is_escaped(self):
        page = build_print_html(parse_eml(_plain_message()))
        assert "<pre" in page
        assert "Total: £6.98 &lt;inc VAT&gt;" in page

    def test_no_text_body_raises(self):
        msg = EmailMessage()
        msg["Subject"] = "Only an image"
        msg.set_content(PNG_1PX, maintype="image", subtype="png")
        with pytest.raises(ValueError, match="neither an HTML nor a plain-text body"):
            build_print_html(parse_eml(msg.as_bytes()))


class TestSaveMessage:
    def test_writes_original_eml_and_pdf(self, tmp_path):
        raw = _html_message()

        def fake_render(page_html, pdf_path):
            pdf_path.write_bytes(b"%PDF-1.4 fake")

        with patch.object(gmail_export, "render_pdf", side_effect=fake_render):
            result = save_message(_api_returning(raw), "msg1", str(tmp_path), "2026-10-30 Shop order 42")

        assert (tmp_path / "2026-10-30 Shop order 42.eml").read_bytes() == raw
        assert (tmp_path / "2026-10-30 Shop order 42.pdf").exists()
        assert result["subject"] == "Order #42 <received>"
        assert result["from"] == "Shop <sales@shop.example>"

    def test_refuses_to_overwrite(self, tmp_path):
        (tmp_path / "receipt.pdf").write_bytes(b"existing")
        with pytest.raises(FileExistsError):
            save_message(_api_returning(_plain_message()), "msg1", str(tmp_path), "receipt")
        assert (tmp_path / "receipt.pdf").read_bytes() == b"existing"

    def test_missing_output_dir_raises(self, tmp_path):
        with pytest.raises(ValueError, match="does not exist"):
            save_message(_api_returning(_plain_message()), "msg1", str(tmp_path / "nope"), "receipt")

    def test_basename_with_slash_rejected(self, tmp_path):
        with pytest.raises(ValueError, match="plain file name"):
            save_message(_api_returning(_plain_message()), "msg1", str(tmp_path), "../escape")

    def test_failed_render_removes_eml(self, tmp_path):
        with (
            patch.object(gmail_export, "render_pdf", side_effect=RuntimeError("chromium crashed")),
            pytest.raises(RuntimeError, match="chromium crashed"),
        ):
            save_message(_api_returning(_plain_message()), "msg1", str(tmp_path), "receipt")
        assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(not any(shutil.which(n) for n in gmail_export.CHROMIUM_CANDIDATES), reason="no Chromium installed")
def test_render_pdf_with_real_chromium(tmp_path):
    pdf = tmp_path / "out.pdf"
    gmail_export.render_pdf(build_print_html(parse_eml(_html_message())), pdf)
    assert pdf.read_bytes().startswith(b"%PDF")
