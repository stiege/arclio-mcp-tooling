"""
Google Gmail service implementation.
"""

import base64
import json
import logging
import mimetypes
import tempfile
import time
import traceback
from email import encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, getaddresses
from pathlib import Path
from typing import Any

from google_workspace_mcp.services.base import BaseGoogleService

logger = logging.getLogger(__name__)


def _normalize_recipients(value: str | list[str] | None) -> list[str]:
    """Coerce a recipient field into a clean list of address strings.

    Agents frequently emit a JSON-encoded array as a STRING (e.g.
    '["a@x.com", "b@y.com"]') for list parameters. Naively ", ".join()-ing that
    string joins it per-character and mangles the header. This accepts a real
    list, a JSON-array string, or a single bare address, and always returns a
    list of trimmed non-empty strings.
    """
    if value is None:
        return []
    if isinstance(value, list):
        items = value
    elif isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            try:
                parsed = json.loads(stripped)
                items = parsed if isinstance(parsed, list) else [stripped]
            except (ValueError, TypeError):
                items = [stripped]
        elif "," in stripped:
            # A comma-separated string of addresses. Use getaddresses so a
            # comma inside a quoted display name ("Doe, John" <j@x.com>) does
            # not split the address into garbage fragments; re-format each so
            # the display name is preserved and correctly quoted.
            items = [
                formataddr((name, addr))
                for name, addr in getaddresses([stripped])
                if addr
            ]
        else:
            items = [stripped]
    else:
        items = [str(value)]
    return [str(item).strip() for item in items if str(item).strip()]


def _build_mime_message(
    body: str,
    html_body: str | None = None,
    attachments: list[str] | None = None,
) -> MIMEText | MIMEMultipart:
    """Build a MIME message, multipart/alternative when HTML is provided.

    A plain-text part is always included (required for accessibility and for
    clients that don't render HTML); when html_body is given the message becomes
    multipart/alternative with the HTML part last so clients prefer it.

    When attachments (absolute file paths) are given, the message becomes
    multipart/mixed: the body part first, then one part per file.
    """
    if html_body:
        body_part = MIMEMultipart("alternative")
        # Explicit utf-8 so non-ASCII content (accents, em-dashes, the ʻokina
        # in "Koʻa Kea", emoji) doesn't raise UnicodeEncodeError on as_bytes().
        body_part.attach(MIMEText(body or "", "plain", "utf-8"))
        body_part.attach(MIMEText(html_body, "html", "utf-8"))
    else:
        body_part = MIMEText(body, "plain", "utf-8")

    if not attachments:
        return body_part

    message = MIMEMultipart("mixed")
    message.attach(body_part)
    for file_path in attachments:
        path = Path(file_path)
        if not path.is_file():
            raise FileNotFoundError(f"Attachment not found: {file_path}")

        content_type, _ = mimetypes.guess_type(str(path))
        if content_type is None:
            content_type = "application/octet-stream"
        maintype, subtype = content_type.split("/", 1)

        file_data = path.read_bytes()
        attachment = MIMEBase(maintype, subtype)
        attachment.set_payload(file_data)
        encoders.encode_base64(attachment)
        attachment.add_header("Content-Disposition", "attachment", filename=path.name)
        message.attach(attachment)
        logger.info(f"Attached file: {path.name} ({len(file_data)} bytes, {content_type})")

    return message


class GmailService(BaseGoogleService):
    """
    Service for interacting with Gmail API.
    """

    def __init__(self):
        """Initialize the Gmail service."""
        super().__init__("gmail", "v1")

    def query_emails(self, query: str | None = None, max_results: int = 100) -> list[dict[str, Any]]:
        """
        Query emails from Gmail based on a search query with pagination support.

        Args:
            query: Gmail search query (e.g., 'is:unread', 'from:example@gmail.com')
            max_results: Maximum number of emails to retrieve (will be paginated if needed)

        Returns:
            List of parsed email message dictionaries
        """
        try:
            # Ensure max_results is within reasonable limits
            absolute_max = 1000  # Set a reasonable upper limit
            max_results = min(max(1, max_results), absolute_max)

            # Initialize result container
            messages = []
            next_page_token = None
            results_fetched = 0

            # Loop until we have enough results or run out of pages
            while results_fetched < max_results:
                # Calculate how many results to request in this page
                page_size = min(100, max_results - results_fetched)  # Gmail API max page size is 100

                # Make the API request
                request_params = {
                    "userId": "me",
                    "maxResults": page_size,
                    "q": query if query else "",
                }

                # Add pageToken if we're not on the first page
                if next_page_token:
                    request_params["pageToken"] = next_page_token

                # Get this page of message IDs
                result = self.service.users().messages().list(**request_params).execute()

                # Extract messages and nextPageToken
                page_messages = result.get("messages", [])
                next_page_token = result.get("nextPageToken")

                # If no messages found or no more pages, exit the loop
                if not page_messages:
                    break

                # Fetch full message details for each message in this page
                for msg in page_messages:
                    try:
                        txt = self.service.users().messages().get(userId="me", id=msg["id"]).execute()
                        parsed_message = self._parse_message(txt=txt, parse_body=False)
                        if parsed_message:
                            messages.append(parsed_message)
                            results_fetched += 1
                    except Exception as e:
                        logger.warning(f"Error fetching message {msg['id']}: {e}")

                # If no more pages or we've reached max_results, exit the loop
                if not next_page_token or results_fetched >= max_results:
                    break

            return messages

        except Exception as e:
            return self.handle_api_error("query_emails", e)

    def get_email_by_id(self, email_id: str, parse_body: bool = True) -> dict[str, Any] | None:
        """
        Get a single email by its ID.

        Args:
            email_id: The ID of the email to retrieve
            parse_body: Whether to parse and include the message body

        Returns:
            Email data dictionary if successful
        """
        try:
            message = self.service.users().messages().get(userId="me", id=email_id).execute()
            return self._parse_message(message, parse_body=parse_body)

        except Exception as e:
            return self.handle_api_error("get_email_by_id", e)

    def get_email(self, email_id: str) -> dict[str, Any] | None:
        """
        Get a single email by its ID (wrapper for compatibility).

        Args:
            email_id: The ID of the email to retrieve

        Returns:
            Email data dictionary if successful
        """
        return self.get_email_by_id(email_id, parse_body=True)

    def get_email_with_attachments(self, email_id: str) -> tuple[dict[str, Any] | None, dict[str, dict[str, Any]]]:
        """
        Get an email with its attachments.

        Args:
            email_id: The ID of the email to retrieve

        Returns:
            Tuple of (email_data, attachments_dict)
        """
        try:
            # Get the email message
            message = self.service.users().messages().get(userId="me", id=email_id).execute()
            email_data = self._parse_message(message, parse_body=True)

            if not email_data:
                return None, {}

            # Extract attachment information
            attachments = {}
            payload = message.get("payload", {})

            def extract_attachments(part, attachments_dict):
                if "parts" in part:
                    for subpart in part["parts"]:
                        extract_attachments(subpart, attachments_dict)
                elif part.get("filename") and part.get("body", {}).get("attachmentId"):
                    attachment_id = part["body"]["attachmentId"]
                    attachments_dict[attachment_id] = {
                        "filename": part["filename"],
                        "mimeType": part.get("mimeType"),
                        "size": part.get("body", {}).get("size", 0),
                    }

            extract_attachments(payload, attachments)

            return email_data, attachments

        except Exception as e:
            error_result = self.handle_api_error("get_email_with_attachments", e)
            return error_result, {}

    def create_draft(
        self,
        to: str,
        subject: str,
        body: str,
        cc: list[str] | None = None,
        bcc: list[str] | None = None,
        html_body: str | None = None,
        attachments: list[str] | None = None,
    ) -> dict[str, Any] | None:
        """
        Create a draft email message.

        Args:
            to: Email address of the recipient
            subject: Subject line of the email
            body: Body content of the email
            cc: List of email addresses to CC
            bcc: List of email addresses to BCC (note: BCC is not visible in drafts)
            html_body: Optional HTML body; when given the draft is sent as
                multipart/alternative (plain + HTML).
            attachments: Optional list of absolute file paths to attach

        Returns:
            Draft message data including the draft ID if successful
        """
        try:
            to_list = _normalize_recipients(to)
            cc_list = _normalize_recipients(cc)

            # Create the message in MIME format
            mime_message = _build_mime_message(body, html_body, attachments)
            mime_message["to"] = ", ".join(to_list)
            mime_message["subject"] = subject

            if cc_list:
                mime_message["cc"] = ", ".join(cc_list)

            # Note: BCC is typically not included in draft headers as it should remain hidden
            # But we accept the parameter for API compatibility
            if bcc:
                # BCC recipients are usually handled at send time, not in draft creation
                # For now, we accept the parameter but don't add it to headers
                pass

            # Encode the message
            raw_message = base64.urlsafe_b64encode(mime_message.as_bytes()).decode("utf-8")

            # Create the draft
            return self.service.users().drafts().create(userId="me", body={"message": {"raw": raw_message}}).execute()

        except Exception as e:
            return self.handle_api_error("create_draft", e)

    def delete_draft(self, draft_id: str) -> bool | dict[str, Any]:
        """
        Delete a draft email by its ID.

        Args:
            draft_id: The ID of the draft to delete

        Returns:
            True on success, or an error dict so the caller can surface Google's
            real message instead of a bare boolean.
        """
        try:
            self.service.users().drafts().delete(userId="me", id=draft_id).execute()
            return True

        except Exception as e:
            logger.error(f"Error deleting draft {draft_id}: {e}")
            return self.handle_api_error("delete_draft", e)

    def send_draft(self, draft_id: str) -> dict[str, Any] | None:
        """
        Sends a draft email message.

        Args:
            draft_id: The ID of the draft to send.

        Returns:
            The sent message object or an error dictionary.
        """
        try:
            logger.info(f"Sending draft with ID: {draft_id}")

            # Send the draft - the Python client library handles this with the id parameter
            message = self.service.users().drafts().send(userId="me", body={"id": draft_id}).execute()

            logger.info(f"Successfully sent draft {draft_id}, new message ID: {message.get('id')}")
            return message  # Returns the sent Message resource
        except Exception as e:
            return self.handle_api_error("send_draft", e)

    def send_email(
        self,
        to: list[str],
        subject: str,
        body: str,
        cc: list[str] | None = None,
        bcc: list[str] | None = None,
        html_body: str | None = None,
        attachments: list[str] | None = None,
    ) -> dict[str, Any] | None:
        """
        Composes and sends an email message directly.

        Args:
            to: List of email addresses of the primary recipients.
            subject: Subject line of the email.
            body: Body content of the email (plain text).
            cc: Optional list of email addresses to CC.
            bcc: Optional list of email addresses to BCC.
            html_body: Optional HTML body; when given the email is sent as
                multipart/alternative (plain + HTML).
            attachments: Optional list of absolute file paths to attach.

        Returns:
            The sent message object or an error dictionary.
        """
        to_list = _normalize_recipients(to)
        cc_list = _normalize_recipients(cc)
        bcc_list = _normalize_recipients(bcc)

        if not to_list:
            logger.error("Recipient list 'to' cannot be empty for send_email.")
            return {
                "error": True,
                "error_type": "validation_error",
                "message": "Recipient list 'to' cannot be empty.",
                "operation": "send_email",
            }

        try:
            logger.info(f"Sending email to: {to_list}, subject: '{subject}'")
            mime_message = _build_mime_message(body, html_body, attachments)
            mime_message["To"] = ", ".join(to_list)
            mime_message["Subject"] = subject
            if cc_list:
                mime_message["Cc"] = ", ".join(cc_list)
            if bcc_list:
                mime_message["Bcc"] = ", ".join(bcc_list)

            # From address is implicitly the authenticated user.
            # Gmail API usually sets the From header automatically based on the authenticated user.

            encoded_message = base64.urlsafe_b64encode(mime_message.as_bytes()).decode()
            message_body = {"raw": encoded_message}

            message = self.service.users().messages().send(userId="me", body=message_body).execute()
            logger.info(f"Successfully sent email, message ID: {message.get('id')}")
            return message
        except Exception as e:
            return self.handle_api_error("send_email", e)

    def create_reply(
        self,
        original_message: dict[str, Any],
        reply_body: str,
        send: bool = False,
        cc: list[str] | None = None,
        attachments: list[str] | None = None,
        to: str | None = None,
        from_address: str | None = None,
        bcc: list[str] | None = None,
    ) -> dict[str, Any] | None:
        """
        Create a reply to an email message and either send it or save as draft.

        Args:
            original_message: The original message data
            reply_body: Body content of the reply
            send: If True, sends the reply immediately. If False, saves as draft.
            cc: List of email addresses to CC
            attachments: Optional list of absolute file paths to attach
            to: Recipient(s) of the reply. Defaults to the original sender.
            from_address: From header (a send-as alias). Defaults to the account's default address.
            bcc: List of email addresses to BCC

        Returns:
            Sent message or draft data if successful
        """
        try:
            to_address = to or original_message.get("from")
            if not to_address:
                raise ValueError("Could not determine original sender's address")

            subject = original_message.get("subject", "")
            if not subject.lower().startswith("re:"):
                subject = f"Re: {subject}"

            # Format the reply with quoted original content
            original_date = original_message.get("date", "")
            original_from = original_message.get("from", "")
            original_body = original_message.get("body", "")

            # full_reply_body = (
            #     f"{reply_body}\n\n"
            #     f"On {original_date}, {original_from} wrote:\n"
            #     f"> {original_body.replace('\n', '\n> ') if original_body else '[No message body]'}"
            # )

            # First, prepare the quoted body text
            quoted_body = original_body.replace("\n", "\n> ") if original_body else "[No message body]"

            # Then use the prepared text in the f-string
            full_reply_body = f"{reply_body}\n\nOn {original_date}, {original_from} wrote:\n> {quoted_body}"

            # Create MIME message
            mime_message = _build_mime_message(full_reply_body, attachments=attachments)
            if from_address:
                mime_message["from"] = from_address
            mime_message["to"] = to_address
            mime_message["subject"] = subject

            cc_list = _normalize_recipients(cc)
            if cc_list:
                mime_message["cc"] = ", ".join(cc_list)
            bcc_list = _normalize_recipients(bcc)
            if bcc_list:
                mime_message["bcc"] = ", ".join(bcc_list)

            # Set reply headers
            if "message_id" in original_message:
                mime_message["In-Reply-To"] = original_message["message_id"]
                # RFC 5322: the parent's References chain plus the parent's own id.
                prior_refs = original_message.get("references", "").strip()
                mime_message["References"] = f"{prior_refs} {original_message['message_id']}".strip()

            # Encode the message
            raw_message = base64.urlsafe_b64encode(mime_message.as_bytes()).decode("utf-8")

            message_body = {"raw": raw_message}

            # Set thread ID if available
            if "threadId" in original_message:
                message_body["threadId"] = original_message["threadId"]

            if send:
                # Send the reply immediately
                result = self.service.users().messages().send(userId="me", body=message_body).execute()
            else:
                # Save as draft
                result = self.service.users().drafts().create(userId="me", body={"message": message_body}).execute()

            return result

        except Exception as e:
            return self.handle_api_error("create_reply", e)

    def reply_to_email(
        self,
        email_id: str,
        reply_body: str,
        send: bool = False,
        reply_all: bool = False,
        attachments: list[str] | None = None,
        cc: list[str] | None = None,
        bcc: list[str] | None = None,
    ) -> dict[str, Any] | None:
        """
        Reply to an email (wrapper for compatibility).

        Args:
            email_id: The ID of the email to reply to
            reply_body: Body content of the reply
            send: If True, sends the reply immediately. If False, saves as draft.
            reply_all: If True, reply to all recipients
            attachments: Optional list of absolute file paths to attach
            cc: Extra addresses to CC, added to reply_all's (skipping ourselves, the To and duplicates)
            bcc: Addresses to BCC

        Returns:
            Reply message data if successful
        """
        try:
            extra_cc = cc  # `cc` is rebuilt below from reply_all; keep the caller's additions
            # Get the original message
            # The body is needed to quote the original in the reply
            original_message = self.get_email_by_id(email_id, parse_body=True)
            if not original_message:
                return {"error": True, "message": "Original email not found"}

            # Every send-as alias counts as us, not just the account's primary address.
            send_as = self.service.users().settings().sendAs().list(userId="me").execute().get("sendAs", [])
            own = {
                s["sendAsEmail"].lower(): formataddr((s.get("displayName", ""), s["sendAsEmail"]))
                for s in send_as
                if s.get("isPrimary") or s.get("verificationStatus") == "accepted"
            }
            if not own:
                raise ValueError("Gmail returned no send-as addresses for this account")

            sender_addrs = [addr for _, addr in getaddresses([original_message.get("from", "")]) if addr]
            reply_to_addrs = getaddresses([original_message.get("reply_to", "")])

            to = None
            from_address = None
            cc_sources = [original_message.get("to", ""), original_message.get("cc", "")]
            excluded = set(own)
            own_sender = next((addr.lower() for addr in sender_addrs if addr.lower() in own), None)
            if own_sender:
                # Replying to our own sent message: a plain reply would be
                # addressed to ourselves. Address it to the original To instead,
                # as Gmail's web UI does, and send from the same alias.
                from_address = own[own_sender]
                to_entries = [
                    formataddr((name, addr))
                    for name, addr in getaddresses([original_message.get("to", "")])
                    if addr and addr.lower() not in own
                ]
                if not to_entries:
                    raise ValueError("Original message was sent by us and has no other To recipients")
                to = ", ".join(to_entries)
                excluded.update(addr.lower() for _, addr in getaddresses([original_message.get("to", "")]))
                cc_sources = [original_message.get("cc", "")]
            else:
                # Honour Reply-To (e.g. mail relayed by a forwarder that rewrites From).
                reply_to_entries = [formataddr((name, addr)) for name, addr in reply_to_addrs if addr]
                if reply_to_entries:
                    to = ", ".join(reply_to_entries)
                    excluded.update(addr.lower() for _, addr in reply_to_addrs if addr)
                excluded.update(addr.lower() for addr in sender_addrs)
                # Send from whichever of our aliases the message was addressed to.
                # getaddresses() returns [('', '')] for the whole list if any entry is empty, so drop empties.
                addressed = [original_message.get(h) for h in ("to", "cc", "delivered_to") if original_message.get(h)]
                for _, addr in getaddresses(addressed):
                    if addr and addr.lower() in own:
                        from_address = own[addr.lower()]
                        break

            cc = None
            if reply_all:
                # CC everyone else on the original, minus ourselves, the reply's
                # To recipients and duplicates.
                cc = []
                for name, addr in getaddresses([s for s in cc_sources if s]):
                    if addr and addr.lower() not in excluded:
                        cc.append(formataddr((name, addr)))
                        excluded.add(addr.lower())
                cc = cc or None

            # Caller-added CCs (e.g. bringing someone new into the thread), on top of reply_all's.
            # Skips ourselves, the reply's To recipients and duplicates, like reply_all does.
            if extra_cc:
                cc = list(cc or [])
                for name, addr in getaddresses(_normalize_recipients(extra_cc)):
                    if addr and addr.lower() not in excluded:
                        cc.append(formataddr((name, addr)))
                        excluded.add(addr.lower())
                cc = cc or None

            return self.create_reply(
                original_message=original_message,
                reply_body=reply_body,
                send=send,
                cc=cc,
                attachments=attachments,
                to=to,
                from_address=from_address,
                bcc=bcc,
            )

        except Exception as e:
            return self.handle_api_error("reply_to_email", e)

    def get_attachment_content(self, message_id: str, attachment_id: str, filename: str | None = None, mime_type: str | None = None) -> dict[str, Any] | None:
        """
        Get the content of an attachment from an email message.

        Args:
            message_id: The ID of the email message
            attachment_id: The ID of the attachment

        Returns:
            Dictionary with attachment metadata and data
        """
        try:
            attachment = (
                self.service.users()
                .messages()
                .attachments()
                .get(userId="me", messageId=message_id, id=attachment_id)
                .execute()
            )

            # Use provided metadata or look it up from the message
            if not filename or not mime_type:
                message = self.service.users().messages().get(userId="me", id=message_id, format="full").execute()
                attachment_info = self._find_attachment_in_payload(message.get("payload", {}), attachment_id)
                filename = filename or attachment_info.get("filename", "unknown")
                mime_type = mime_type or attachment_info.get("mimeType", "application/octet-stream")

            # Decode and save to a temp file instead of returning inline base64
            data = attachment.get("data", "")
            file_bytes = base64.urlsafe_b64decode(data)

            tmp_dir = Path(tempfile.gettempdir()) / "gmail_attachments"
            tmp_dir.mkdir(exist_ok=True)
            file_path = tmp_dir / filename
            # Avoid collisions
            if file_path.exists():
                stem = file_path.stem
                suffix = file_path.suffix
                counter = 1
                while file_path.exists():
                    file_path = tmp_dir / f"{stem}_{counter}{suffix}"
                    counter += 1
            file_path.write_bytes(file_bytes)

            return {
                "file_path": str(file_path),
                "size": len(file_bytes),
                "filename": filename,
                "mimeType": mime_type or "application/octet-stream",
            }

        except Exception as e:
            return self.handle_api_error("get_attachment_content", e)

    def _find_attachment_in_payload(self, payload: dict[str, Any], attachment_id: str) -> dict[str, Any]:
        """
        Find attachment information in the message payload.

        Args:
            payload: The message payload from Gmail API
            attachment_id: The ID of the attachment to find

        Returns:
            Dictionary with attachment metadata (filename, mimeType)
        """

        def search_parts(part):
            if part.get("body", {}).get("attachmentId") == attachment_id:
                return {
                    "filename": part.get("filename", "unknown"),
                    "mimeType": part.get("mimeType", "application/octet-stream"),
                }
            if "parts" in part:
                for subpart in part["parts"]:
                    result = search_parts(subpart)
                    if result:
                        return result
            return None

        result = search_parts(payload)
        return result or {"filename": "unknown", "mimeType": "application/octet-stream"}

    def _parse_message(self, txt: dict[str, Any], parse_body: bool = False) -> dict[str, Any] | None:
        """
        Parse a Gmail message into a structured format.

        Args:
            txt: Raw message from Gmail API
            parse_body: Whether to parse and include the message body

        Returns:
            Parsed message dictionary
        """
        try:
            message_id = txt.get("id")
            thread_id = txt.get("threadId")
            payload = txt.get("payload", {})
            headers = payload.get("headers", [])

            metadata = {
                "id": message_id,
                "threadId": thread_id,
                "historyId": txt.get("historyId"),
                "internalDate": txt.get("internalDate"),
                "sizeEstimate": txt.get("sizeEstimate"),
                "labelIds": txt.get("labelIds", []),
                "snippet": txt.get("snippet"),
            }

            # Extract headers
            for header in headers:
                name = header.get("name", "").lower()
                value = header.get("value", "")

                if name == "subject":
                    metadata["subject"] = value
                elif name == "from":
                    metadata["from"] = value
                elif name == "to":
                    metadata["to"] = value
                elif name == "date":
                    metadata["date"] = value
                elif name == "cc":
                    metadata["cc"] = value
                elif name == "bcc":
                    metadata["bcc"] = value
                elif name == "message-id":
                    metadata["message_id"] = value
                elif name == "in-reply-to":
                    metadata["in_reply_to"] = value
                elif name == "references":
                    metadata["references"] = value
                elif name == "delivered-to":
                    metadata["delivered_to"] = value
                elif name == "reply-to":
                    metadata["reply_to"] = value

            # Parse body if requested
            if parse_body:
                body = self._extract_body(payload)
                if body:
                    metadata["body"] = body

                metadata["mimeType"] = payload.get("mimeType")

            # Always extract attachment metadata
            attachments = self._extract_attachment_metadata(payload)
            if attachments:
                metadata["attachments"] = attachments

            return metadata

        except Exception as e:
            logger.error(f"Error parsing message: {str(e)}")
            logger.error(traceback.format_exc())
            return None

    def _extract_body(self, payload: dict[str, Any]) -> str | None:
        """
        Extract the email body from the payload.

        Args:
            payload: The message payload from Gmail API

        Returns:
            Extracted body text or None if extraction fails
        """
        try:
            # For single part text/plain messages
            if payload.get("mimeType") == "text/plain":
                data = payload.get("body", {}).get("data")
                if data:
                    return base64.urlsafe_b64decode(data).decode("utf-8")

            # For multipart messages
            if payload.get("mimeType", "").startswith("multipart/"):
                parts = payload.get("parts", [])

                # First try to find a direct text/plain part
                for part in parts:
                    if part.get("mimeType") == "text/plain":
                        data = part.get("body", {}).get("data")
                        if data:
                            return base64.urlsafe_b64decode(data).decode("utf-8")

                # If no direct text/plain, recursively check nested multipart structures
                for part in parts:
                    if part.get("mimeType", "").startswith("multipart/"):
                        nested_body = self._extract_body(part)
                        if nested_body:
                            return nested_body

                # If still no body found, try the first part as fallback
                if parts and "body" in parts[0] and "data" in parts[0]["body"]:
                    data = parts[0]["body"]["data"]
                    return base64.urlsafe_b64decode(data).decode("utf-8")

            return None

        except Exception as e:
            logger.error(f"Error extracting body: {str(e)}")
            return None

    def _extract_attachment_metadata(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        """
        Extract attachment metadata (id, filename, mimeType, size) from the message payload.
        """
        attachments = []

        def _walk(part):
            if "parts" in part:
                for subpart in part["parts"]:
                    _walk(subpart)
            elif part.get("filename") and part.get("body", {}).get("attachmentId"):
                attachments.append({
                    "attachmentId": part["body"]["attachmentId"],
                    "filename": part["filename"],
                    "mimeType": part.get("mimeType"),
                    "size": part.get("body", {}).get("size", 0),
                })

        _walk(payload)
        return attachments

    def bulk_delete_messages(self, message_ids: list[str]) -> dict[str, Any]:
        """
        Delete multiple messages by their IDs using batch delete.

        Args:
            message_ids: List of message IDs to delete

        Returns:
            Dictionary with operation result
        """
        if not message_ids:
            return {"success": False, "message": "No message IDs provided"}

        # Validate message IDs
        if not all(isinstance(msg_id, str) and msg_id.strip() for msg_id in message_ids):
            return {
                "success": False,
                "message": "Invalid message IDs - all IDs must be non-empty strings",
            }

        try:
            # The batchDelete endpoint has a limit of how many IDs it can process at once
            max_batch_size = 1000  # Gmail API max batch size
            results = []
            total_count = 0

            # Process in batches with rate limiting
            for i in range(0, len(message_ids), max_batch_size):
                if i > 0:
                    # Add a small delay between batches to avoid rate limiting
                    time.sleep(0.5)

                batch = message_ids[i : i + max_batch_size]

                self.service.users().messages().batchDelete(userId="me", body={"ids": batch}).execute()

                batch_count = len(batch)
                total_count += batch_count
                results.append({"count": batch_count, "success": True})

            return {
                "success": True,
                "message": f"Batch delete request for {total_count} message(s) sent successfully. Deletion may take a moment to reflect.",
                "count_requested": total_count,
            }
        except Exception as e:
            return self.handle_api_error("bulk_delete_messages", e)

    def archive_messages(self, message_ids: list[str]) -> dict[str, Any]:
        """
        Archive multiple messages by removing the INBOX label.

        Args:
            message_ids: List of message IDs to archive

        Returns:
            Dictionary with operation result
        """
        if not message_ids:
            return {"success": False, "message": "No message IDs provided"}

        if not all(isinstance(msg_id, str) and msg_id.strip() for msg_id in message_ids):
            return {
                "success": False,
                "message": "Invalid message IDs - all IDs must be non-empty strings",
            }

        try:
            max_batch_size = 1000
            total_count = 0

            for i in range(0, len(message_ids), max_batch_size):
                if i > 0:
                    time.sleep(0.5)

                batch = message_ids[i : i + max_batch_size]

                self.service.users().messages().batchModify(
                    userId="me",
                    body={"ids": batch, "removeLabelIds": ["INBOX"]},
                ).execute()

                total_count += len(batch)

            return {
                "success": True,
                "message": f"Successfully archived {total_count} message(s). They have been removed from the inbox but are still accessible in All Mail.",
                "count": total_count,
            }
        except Exception as e:
            return self.handle_api_error("archive_messages", e)

    def get_unread_count(self) -> int:
        """
        Get count of unread emails in the inbox.

        Returns:
            The count of unread emails
        """
        try:
            # Query for unread emails in inbox
            query = "is:unread in:inbox"
            results = (
                self.service.users()
                .messages()
                .list(
                    userId="me",
                    q=query,
                    maxResults=1,  # We only need the count, not the actual messages
                )
                .execute()
            )

            # Get the total count
            return results.get("resultSizeEstimate", 0)

        except Exception as e:
            return self.handle_api_error("get_unread_count", e)

    def get_labels(self) -> list[dict[str, Any]]:
        """Get all Gmail labels for the authenticated user."""
        try:
            results = self.service.users().labels().list(userId="me").execute()
            return results.get("labels", [])
        except Exception as e:
            return self.handle_api_error("get_labels", e)

    def create_label(self, name: str) -> dict[str, Any]:
        """
        Create a new Gmail label.

        Args:
            name: The display name of the label. Use '/' for nesting (e.g. 'Receipts/Groceries').

        Returns:
            Dictionary with the created label's id and name, or error dict.
        """
        if not name or not name.strip():
            return {"success": False, "message": "Label name cannot be empty"}

        try:
            label_body = {
                "name": name.strip(),
                "labelListVisibility": "labelShow",
                "messageListVisibility": "show",
            }
            result = self.service.users().labels().create(userId="me", body=label_body).execute()
            return {
                "success": True,
                "id": result.get("id"),
                "name": result.get("name"),
                "message": f"Label '{result.get('name')}' created successfully.",
            }
        except Exception as e:
            return self.handle_api_error("create_label", e)

    def label_messages(
        self,
        message_ids: list[str],
        add_label_ids: list[str] | None = None,
        remove_label_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """
        Add or remove labels from multiple messages.

        Args:
            message_ids: List of message IDs to modify.
            add_label_ids: Label IDs to add to the messages.
            remove_label_ids: Label IDs to remove from the messages.

        Returns:
            Dictionary with operation result.
        """
        if not message_ids:
            return {"success": False, "message": "No message IDs provided"}

        if not all(isinstance(msg_id, str) and msg_id.strip() for msg_id in message_ids):
            return {
                "success": False,
                "message": "Invalid message IDs - all IDs must be non-empty strings",
            }

        if not add_label_ids and not remove_label_ids:
            return {"success": False, "message": "At least one of add_label_ids or remove_label_ids must be provided"}

        try:
            max_batch_size = 1000
            total_count = 0

            body: dict[str, Any] = {"ids": []}
            if add_label_ids:
                body["addLabelIds"] = add_label_ids
            if remove_label_ids:
                body["removeLabelIds"] = remove_label_ids

            for i in range(0, len(message_ids), max_batch_size):
                if i > 0:
                    time.sleep(0.5)

                batch = message_ids[i : i + max_batch_size]
                body["ids"] = batch

                self.service.users().messages().batchModify(
                    userId="me",
                    body=body,
                ).execute()

                total_count += len(batch)

            return {
                "success": True,
                "message": f"Successfully modified labels on {total_count} message(s).",
                "count": total_count,
            }
        except Exception as e:
            return self.handle_api_error("label_messages", e)

    def list_filters(self) -> list[dict[str, Any]]:
        """
        List all Gmail filters for the authenticated user.

        Returns:
            List of filter dictionaries with id, criteria, and action.
        """
        try:
            results = self.service.users().settings().filters().list(userId="me").execute()
            return results.get("filter", [])
        except Exception as e:
            return self.handle_api_error("list_filters", e)

    def create_filter(
        self,
        criteria: dict[str, Any],
        action: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Create a new Gmail filter.

        Args:
            criteria: Filter criteria (from, to, subject, query, negatedQuery,
                      hasAttachment, excludeChats, size, sizeComparison).
            action: Filter action (addLabelIds, removeLabelIds, forward).

        Returns:
            Dictionary with the created filter details, or error dict.
        """
        if not criteria:
            return {"success": False, "message": "Filter criteria cannot be empty"}
        if not action:
            return {"success": False, "message": "Filter action cannot be empty"}

        try:
            body = {
                "criteria": criteria,
                "action": action,
            }
            result = self.service.users().settings().filters().create(
                userId="me", body=body
            ).execute()
            return {
                "success": True,
                "id": result.get("id"),
                "criteria": result.get("criteria"),
                "action": result.get("action"),
                "message": "Filter created successfully.",
            }
        except Exception as e:
            return self.handle_api_error("create_filter", e)

    def delete_filter(self, filter_id: str) -> dict[str, Any]:
        """
        Delete a Gmail filter by its ID.

        Args:
            filter_id: The ID of the filter to delete.

        Returns:
            Dictionary with operation result.
        """
        if not filter_id or not filter_id.strip():
            return {"success": False, "message": "Filter ID cannot be empty"}

        try:
            self.service.users().settings().filters().delete(
                userId="me", id=filter_id
            ).execute()
            return {
                "success": True,
                "message": f"Filter '{filter_id}' deleted successfully.",
            }
        except Exception as e:
            return self.handle_api_error("delete_filter", e)
