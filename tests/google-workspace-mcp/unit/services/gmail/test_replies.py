"""
Unit tests for GmailService reply methods.
"""

import base64
import email
from unittest.mock import patch

ORIGINAL_MESSAGE = {
    "id": "orig123",
    "threadId": "thread456",
    "from": "sender@example.com",
    "cc": "a@example.com, b@example.com",
    "subject": "Original Subject",
    "date": "Mon, 1 Jan 2024 12:00:00 +0000",
    "body": "Original body",
    "message_id": "<orig@example.com>",
}


def _decode_raw(message_body):
    raw = base64.urlsafe_b64decode(message_body["raw"])
    return email.message_from_bytes(raw)


class TestCreateReply:
    """Tests for GmailService.create_reply."""

    def test_draft_without_attachments(self, mock_gmail_service):
        """Without attachments the reply is a threaded plain-text draft."""
        drafts = mock_gmail_service.service.users.return_value.drafts.return_value
        drafts.create.return_value.execute.return_value = {"id": "draft1"}

        result = mock_gmail_service.create_reply(ORIGINAL_MESSAGE, "My reply")

        assert result == {"id": "draft1"}
        body = drafts.create.call_args.kwargs["body"]["message"]
        assert body["threadId"] == "thread456"
        msg = _decode_raw(body)
        assert msg["to"] == "sender@example.com"
        assert msg["subject"] == "Re: Original Subject"
        assert msg["In-Reply-To"] == "<orig@example.com>"
        assert not msg.is_multipart()
        assert "> Original body" in msg.get_payload(decode=True).decode("utf-8")
        mock_gmail_service.service.users.return_value.messages.return_value.send.assert_not_called()

    def test_send_with_attachments(self, mock_gmail_service, tmp_path):
        """With send=True and attachments the reply is sent as multipart."""
        attachment = tmp_path / "evidence.pdf"
        attachment.write_bytes(b"%PDF-1.4 test")
        messages = mock_gmail_service.service.users.return_value.messages.return_value
        messages.send.return_value.execute.return_value = {"id": "sent1"}

        result = mock_gmail_service.create_reply(
            ORIGINAL_MESSAGE, "See attached", send=True, attachments=[str(attachment)]
        )

        assert result == {"id": "sent1"}
        body = messages.send.call_args.kwargs["body"]
        assert body["threadId"] == "thread456"
        msg = _decode_raw(body)
        assert msg.is_multipart()
        assert msg["In-Reply-To"] == "<orig@example.com>"
        parts = msg.get_payload()
        assert parts[0].get_payload(decode=True).decode("utf-8").startswith("See attached")
        assert parts[1].get_filename() == "evidence.pdf"
        assert parts[1].get_payload(decode=True) == b"%PDF-1.4 test"
        mock_gmail_service.service.users.return_value.drafts.return_value.create.assert_not_called()

    def test_references_extends_parent_chain(self, mock_gmail_service):
        """References carries the parent's chain plus the parent's id; explicit to overrides sender."""
        drafts = mock_gmail_service.service.users.return_value.drafts.return_value
        drafts.create.return_value.execute.return_value = {"id": "draft1"}
        original = {**ORIGINAL_MESSAGE, "references": "<a@example.com> <b@example.com>"}

        mock_gmail_service.create_reply(original, "My reply", to="other@example.com")

        msg = _decode_raw(drafts.create.call_args.kwargs["body"]["message"])
        assert msg["References"] == "<a@example.com> <b@example.com> <orig@example.com>"
        assert msg["to"] == "other@example.com"

    def test_from_address_sets_from_header(self, mock_gmail_service):
        """from_address becomes the From header; without it none is set."""
        drafts = mock_gmail_service.service.users.return_value.drafts.return_value
        drafts.create.return_value.execute.return_value = {"id": "draft1"}

        mock_gmail_service.create_reply(ORIGINAL_MESSAGE, "My reply", from_address="Me <me@company.com>")
        assert _decode_raw(drafts.create.call_args.kwargs["body"]["message"])["from"] == "Me <me@company.com>"

        mock_gmail_service.create_reply(ORIGINAL_MESSAGE, "My reply")
        assert _decode_raw(drafts.create.call_args.kwargs["body"]["message"])["from"] is None

    def test_bcc_sets_bcc_header(self, mock_gmail_service):
        """bcc lands in the Bcc header of the draft."""
        drafts = mock_gmail_service.service.users.return_value.drafts.return_value
        drafts.create.return_value.execute.return_value = {"id": "draft1"}

        mock_gmail_service.create_reply(ORIGINAL_MESSAGE, "Thanks", bcc=["archive@example.com"])
        assert _decode_raw(drafts.create.call_args.kwargs["body"]["message"])["bcc"] == "archive@example.com"

    def test_missing_attachment_returns_error(self, mock_gmail_service):
        """A missing attachment path fails the reply rather than dropping the file."""
        result = mock_gmail_service.create_reply(
            ORIGINAL_MESSAGE, "See attached", attachments=["/nonexistent/file.pdf"]
        )

        assert result["error"] is True
        mock_gmail_service.service.users.return_value.drafts.return_value.create.assert_not_called()


class TestReplyToEmail:
    """Tests for GmailService.reply_to_email."""

    def _set_own_address(self, mock_gmail_service, address="me@example.com", aliases=()):
        send_as = mock_gmail_service.service.users.return_value.settings.return_value.sendAs.return_value
        send_as.list.return_value.execute.return_value = {
            "sendAs": [{"sendAsEmail": address, "displayName": "", "isPrimary": True}]
            + [{"sendAsEmail": a, "displayName": "Me", "verificationStatus": "accepted"} for a in aliases]
        }

    def test_passes_send_and_attachments(self, mock_gmail_service):
        """send, reply_all CCs and attachments reach create_reply."""
        self._set_own_address(mock_gmail_service)
        with (
            patch.object(mock_gmail_service, "get_email_by_id", return_value=ORIGINAL_MESSAGE),
            patch.object(mock_gmail_service, "create_reply", return_value={"id": "sent1"}) as create_reply,
        ):
            result = mock_gmail_service.reply_to_email(
                "orig123", "Reply", send=True, reply_all=True, attachments=["/tmp/x.pdf"]
            )

        assert result == {"id": "sent1"}
        create_reply.assert_called_once_with(
            original_message=ORIGINAL_MESSAGE,
            reply_body="Reply",
            send=True,
            cc=["a@example.com", "b@example.com"],
            attachments=["/tmp/x.pdf"],
            to=None,
            from_address=None,
            bcc=None,
        )

    def test_extra_cc_added_to_reply_to_own_message(self, mock_gmail_service):
        """cc brings someone new into our own thread, next to the original To; bcc passes through."""
        self._set_own_address(mock_gmail_service, "me@example.com", aliases=["me@company.com"])
        original = {**ORIGINAL_MESSAGE, "from": "Me <me@company.com>", "to": "client@example.com"}
        del original["cc"]
        with (
            patch.object(mock_gmail_service, "get_email_by_id", return_value=original),
            patch.object(mock_gmail_service, "create_reply", return_value={"id": "draft1"}) as create_reply,
        ):
            mock_gmail_service.reply_to_email("orig123", "Reply", cc=["colleague@example.com"], bcc=["archive@example.com"])

        assert create_reply.call_args.kwargs["to"] == "client@example.com"
        assert create_reply.call_args.kwargs["cc"] == ["colleague@example.com"]
        assert create_reply.call_args.kwargs["bcc"] == ["archive@example.com"]

    def test_extra_cc_merges_with_reply_all_without_duplicates(self, mock_gmail_service):
        """Extra CCs join reply_all's, skipping ourselves, the reply's To and anyone already CC'd."""
        self._set_own_address(mock_gmail_service)
        original = {**ORIGINAL_MESSAGE, "from": "sender@example.com", "to": "other@example.com, me@example.com"}
        del original["cc"]
        with (
            patch.object(mock_gmail_service, "get_email_by_id", return_value=original),
            patch.object(mock_gmail_service, "create_reply", return_value={"id": "draft1"}) as create_reply,
        ):
            mock_gmail_service.reply_to_email(
                "orig123",
                "Reply",
                reply_all=True,
                cc=["other@example.com", "Sender <sender@example.com>", "me@example.com", "New <new@example.com>"],
            )

        assert create_reply.call_args.kwargs["cc"] == ["other@example.com", "New <new@example.com>"]

    def test_reply_to_own_message_sent_from_alias(self, mock_gmail_service):
        """A message we sent from a send-as alias counts as ours; the reply goes to its To, from that alias."""
        self._set_own_address(mock_gmail_service, "me@example.com", aliases=["me@company.com"])
        original = {**ORIGINAL_MESSAGE, "from": "Me <me@company.com>", "to": "Vendor <vendor@example.com>"}
        del original["cc"]
        with (
            patch.object(mock_gmail_service, "get_email_by_id", return_value=original),
            patch.object(mock_gmail_service, "create_reply", return_value={"id": "draft1"}) as create_reply,
        ):
            mock_gmail_service.reply_to_email("orig123", "Reply")

        assert create_reply.call_args.kwargs["to"] == "Vendor <vendor@example.com>"
        assert create_reply.call_args.kwargs["from_address"] == "Me <me@company.com>"

    def test_reply_honours_reply_to_and_sends_from_addressed_alias(self, mock_gmail_service):
        """A forwarded message (From rewritten, Reply-To kept) is answered to Reply-To, from the alias it was sent to."""
        self._set_own_address(mock_gmail_service, "me@example.com", aliases=["me@company.com"])
        original = {
            **ORIGINAL_MESSAGE,
            "from": "forwarder@company.com",
            "reply_to": "Vendor <vendor@example.com>",
            "to": "Me <me@company.com>",
        }
        del original["cc"]
        with (
            patch.object(mock_gmail_service, "get_email_by_id", return_value=original),
            patch.object(mock_gmail_service, "create_reply", return_value={"id": "draft1"}) as create_reply,
        ):
            mock_gmail_service.reply_to_email("orig123", "Reply", reply_all=True)

        assert create_reply.call_args.kwargs["to"] == "Vendor <vendor@example.com>"
        assert create_reply.call_args.kwargs["from_address"] == "Me <me@company.com>"
        assert create_reply.call_args.kwargs["cc"] is None

    def test_reply_to_own_sent_message_goes_to_original_recipients(self, mock_gmail_service):
        """Replying to our own message addresses the original To, not ourselves."""
        self._set_own_address(mock_gmail_service, "me@example.com")
        original = {
            **ORIGINAL_MESSAGE,
            "from": "Me <ME@example.com>",
            "to": '"Cheung, Danny" <danny@example.com>, me@example.com',
            "cc": "ops@example.com, danny@example.com",
        }
        with (
            patch.object(mock_gmail_service, "get_email_by_id", return_value=original),
            patch.object(mock_gmail_service, "create_reply", return_value={"id": "draft1"}) as create_reply,
        ):
            mock_gmail_service.reply_to_email("orig123", "Reply", reply_all=True)

        assert create_reply.call_args.kwargs["to"] == '"Cheung, Danny" <danny@example.com>'
        assert create_reply.call_args.kwargs["cc"] == ["ops@example.com"]

    def test_reply_to_own_message_with_no_other_recipient_fails(self, mock_gmail_service):
        """A note-to-self has nobody to reply to; fail rather than address ourselves."""
        self._set_own_address(mock_gmail_service, "me@example.com")
        original = {**ORIGINAL_MESSAGE, "from": "me@example.com", "to": "me@example.com"}
        with (
            patch.object(mock_gmail_service, "get_email_by_id", return_value=original),
            patch.object(mock_gmail_service, "create_reply") as create_reply,
        ):
            result = mock_gmail_service.reply_to_email("orig123", "Reply")

        assert result["error"] is True
        create_reply.assert_not_called()

    def test_reply_all_includes_to_and_cc(self, mock_gmail_service):
        """reply_all CCs original To and Cc, minus own address, sender and duplicates."""
        self._set_own_address(mock_gmail_service, "Me@Example.com")
        original = {
            **ORIGINAL_MESSAGE,
            "from": "Sender <sender@example.com>",
            "to": '"Gao, Michael" <michael@example.com>, me@example.com, sender@example.com',
            "cc": '"Scougal, Catherine" <catherine@example.com>, michael@example.com',
        }
        with (
            patch.object(mock_gmail_service, "get_email_by_id", return_value=original),
            patch.object(mock_gmail_service, "create_reply", return_value={"id": "draft1"}) as create_reply,
        ):
            mock_gmail_service.reply_to_email("orig123", "Reply", reply_all=True)

        assert create_reply.call_args.kwargs["cc"] == [
            '"Gao, Michael" <michael@example.com>',
            '"Scougal, Catherine" <catherine@example.com>',
        ]

    def test_reply_all_without_cc_header_keeps_to_recipients(self, mock_gmail_service):
        """A missing Cc header must not wipe out the To recipients (getaddresses empty-entry quirk)."""
        self._set_own_address(mock_gmail_service)
        original = {**ORIGINAL_MESSAGE, "to": "other@example.com, me@example.com"}
        del original["cc"]
        with (
            patch.object(mock_gmail_service, "get_email_by_id", return_value=original),
            patch.object(mock_gmail_service, "create_reply", return_value={"id": "draft1"}) as create_reply,
        ):
            mock_gmail_service.reply_to_email("orig123", "Reply", reply_all=True)

        assert create_reply.call_args.kwargs["cc"] == ["other@example.com"]

    def test_reply_all_with_no_other_recipients(self, mock_gmail_service):
        """reply_all with only ourselves on the original leaves cc empty."""
        self._set_own_address(mock_gmail_service)
        original = {**ORIGINAL_MESSAGE, "to": "me@example.com"}
        del original["cc"]
        with (
            patch.object(mock_gmail_service, "get_email_by_id", return_value=original),
            patch.object(mock_gmail_service, "create_reply", return_value={"id": "draft1"}) as create_reply,
        ):
            mock_gmail_service.reply_to_email("orig123", "Reply", reply_all=True)

        assert create_reply.call_args.kwargs["cc"] is None

    def test_fetches_original_with_body(self, mock_gmail_service):
        """The original is fetched with its body so the reply quotes it."""
        self._set_own_address(mock_gmail_service)
        with (
            patch.object(mock_gmail_service, "get_email_by_id", return_value=ORIGINAL_MESSAGE) as get_email,
            patch.object(mock_gmail_service, "create_reply", return_value={"id": "draft1"}),
        ):
            mock_gmail_service.reply_to_email("orig123", "Reply")

        get_email.assert_called_once_with("orig123", parse_body=True)

    def test_defaults_to_draft(self, mock_gmail_service):
        """Without send the reply is saved as a draft."""
        self._set_own_address(mock_gmail_service)
        with (
            patch.object(mock_gmail_service, "get_email_by_id", return_value=ORIGINAL_MESSAGE),
            patch.object(mock_gmail_service, "create_reply", return_value={"id": "draft1"}) as create_reply,
        ):
            mock_gmail_service.reply_to_email("orig123", "Reply")

        assert create_reply.call_args.kwargs["send"] is False
        assert create_reply.call_args.kwargs["attachments"] is None
