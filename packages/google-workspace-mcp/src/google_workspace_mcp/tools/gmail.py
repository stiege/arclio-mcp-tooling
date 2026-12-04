"""
Gmail tools for Google Workspace MCP operations.
"""

import logging
from typing import Any

from google_workspace_mcp.app import mcp
from google_workspace_mcp.services.gmail import GmailService
from google_workspace_mcp.services.gmail_export import save_message

logger = logging.getLogger(__name__)


# --- Gmail Tool Functions --- #


@mcp.tool(
    name="query_gmail_emails",
    description="Query Gmail emails based on a search query.",
)
async def query_gmail_emails(query: str, max_results: int = 100) -> dict[str, Any]:
    """
    Searches for Gmail emails using Gmail query syntax.

    Args:
        query: Gmail search query (e.g., "is:unread from:example.com").
        max_results: Maximum number of emails to return.

    Returns:
        A dictionary containing the list of matching emails or an error message.
    """
    logger.info(f"Executing query_gmail_emails tool with query: '{query}'")

    gmail_service = GmailService()
    emails = gmail_service.query_emails(query=query, max_results=max_results)

    # Check if there's an error
    if isinstance(emails, dict) and emails.get("error"):
        raise ValueError(emails.get("message", "Error querying emails"))

    # Return appropriate message if no results
    if not emails:
        return {"message": "No emails found for the query."}

    return {"count": len(emails), "emails": emails}


@mcp.tool(
    name="gmail_get_message_details",
    description="Retrieves a complete Gmail email message by its ID.",
)
async def gmail_get_message_details(email_id: str) -> dict[str, Any]:
    """
    Retrieves a complete Gmail email message by its ID.

    Args:
        email_id: The ID of the Gmail message to retrieve.

    Returns:
        A dictionary containing the email details and attachments.
    """
    logger.info(f"Executing gmail_get_message_details tool with email_id: '{email_id}'")
    if not email_id or not email_id.strip():
        raise ValueError("Email ID cannot be empty")

    gmail_service = GmailService()
    result = gmail_service.get_email(email_id=email_id)

    # Check for explicit error from service first
    if isinstance(result, dict) and result.get("error"):
        raise ValueError(result.get("message", "Error getting email"))

    # Then check if email is missing (e.g., service returned None)
    if not result:
        raise ValueError(f"Failed to retrieve email with ID: {email_id}")

    return result


@mcp.tool(
    name="gmail_get_attachment_content",
    description="Retrieves a specific attachment from a Gmail message.",
)
async def gmail_get_attachment_content(message_id: str, attachment_id: str, filename: str = "", mime_type: str = "") -> dict[str, Any]:
    """
    Retrieves a specific attachment from a Gmail message and saves it to a temp file.

    Args:
        message_id: The ID of the email message.
        attachment_id: The ID of the attachment to retrieve.
        filename: Optional filename (avoids extra API call if provided).
        mime_type: Optional MIME type (avoids extra API call if provided).

    Returns:
        A dictionary containing filename, mimeType, size, and file_path on disk.
    """
    logger.info(f"Executing gmail_get_attachment_content tool - Msg: {message_id}, Attach: {attachment_id}")
    if not message_id or not attachment_id:
        raise ValueError("Message ID and attachment ID are required")

    gmail_service = GmailService()
    result = gmail_service.get_attachment_content(
        message_id=message_id,
        attachment_id=attachment_id,
        filename=filename or None,
        mime_type=mime_type or None,
    )

    if not result or (isinstance(result, dict) and result.get("error")):
        error_msg = "Error getting attachment"
        if isinstance(result, dict):
            error_msg = result.get("message", error_msg)
        raise ValueError(error_msg)

    return result


@mcp.tool(
    name="gmail_save_message",
    description=(
        "Saves a Gmail message to disk as the original .eml (headers included) and a rendered PDF "
        "(header block of From/To/Date/Subject, then the email body), e.g. to file a receipt or order "
        "confirmation. Writes <basename>.eml and <basename>.pdf into output_dir, which must exist; "
        "refuses to overwrite existing files."
    ),
)
async def gmail_save_message(message_id: str, output_dir: str, basename: str) -> dict[str, Any]:
    """
    Saves a Gmail message as .eml plus PDF.

    Args:
        message_id: The ID of the email message.
        output_dir: Existing directory to write into.
        basename: File name without extension, e.g. "2026-10-30 Trade Systems order TS73665 £64.73".

    Returns:
        A dictionary with eml_path, pdf_path, subject, from and date.
    """
    logger.info(f"Executing gmail_save_message tool - Msg: {message_id}, dir: {output_dir}, basename: {basename}")
    if not message_id or not message_id.strip():
        raise ValueError("Message ID cannot be empty")

    gmail_service = GmailService()
    return save_message(gmail_service.service, message_id=message_id, output_dir=output_dir, basename=basename)


@mcp.tool(
    name="create_gmail_draft",
    description=(
        "Creates a Gmail draft, optionally with file attachments. "
        "To REPLY to an existing email, pass reply_to_message_id (the ID of the message being answered) "
        "and omit to/subject: the draft is threaded with In-Reply-To/References set, addressed to the "
        "sender (or to the original recipients if the message was our own), and reply_all keeps everyone "
        "else on CC; cc and bcc add people to the reply (e.g. bringing someone new into the thread). "
        "Without reply_to_message_id it starts a new conversation and needs to and subject."
    ),
)
async def create_gmail_draft(
    body: str,
    to: str | None = None,
    subject: str | None = None,
    cc: list[str] | None = None,
    bcc: list[str] | None = None,
    attachments: list[str] | None = None,
    reply_to_message_id: str | None = None,
    reply_all: bool = False,
) -> dict[str, Any]:
    """
    Creates a draft email message in Gmail, either a new conversation or a threaded reply.

    Args:
        body: Body content of the email.
        to: Recipient address. New conversations only; replies derive it from the original.
        subject: Subject line. New conversations only; replies use "Re: <original subject>".
        cc: Optional list of email addresses to CC. On a reply, added to reply_all's CCs.
        bcc: Optional list of email addresses to BCC.
        attachments: Optional list of absolute file paths to attach.
        reply_to_message_id: ID of the message being replied to. Makes the draft a threaded reply.
        reply_all: With reply_to_message_id, CC everyone else on the original.

    Returns:
        A dictionary containing the created draft details.
    """
    logger.info(f"Executing create_gmail_draft (reply_to_message_id={reply_to_message_id!r})")
    if not body:
        raise ValueError("Body is required")

    if reply_to_message_id:
        if to or subject:
            raise ValueError(
                "With reply_to_message_id, omit to/subject: they come from the original message so the "
                "reply stays threaded (use reply_all=True to keep its CCs, cc/bcc to add people)"
            )
        result = GmailService().reply_to_email(
            email_id=reply_to_message_id,
            reply_body=body,
            send=False,
            reply_all=reply_all,
            attachments=attachments,
            cc=cc,
            bcc=bcc,
        )
        if not result or (isinstance(result, dict) and result.get("error")):
            error_msg = "Error creating reply draft"
            if isinstance(result, dict):
                error_msg = result.get("message", error_msg)
            raise ValueError(error_msg)
        return result

    if reply_all:
        raise ValueError("reply_all needs reply_to_message_id")
    if not to or not subject:
        raise ValueError("To and subject are required for a new conversation")
    if subject.strip().lower().startswith("re:"):
        raise ValueError(
            "Subject looks like a reply. Pass reply_to_message_id (and omit to/subject) so the draft is "
            "threaded, instead of a new conversation with a 'Re:' subject"
        )

    result = GmailService().create_draft(to=to, subject=subject, body=body, cc=cc, bcc=bcc, attachments=attachments)

    if not result or (isinstance(result, dict) and result.get("error")):
        error_msg = "Error creating draft"
        if isinstance(result, dict):
            error_msg = result.get("message", error_msg)
        raise ValueError(error_msg)

    return result


@mcp.tool(
    name="delete_gmail_draft",
    description="Deletes a Gmail draft email by its draft ID.",
)
async def delete_gmail_draft(
    draft_id: str,
) -> dict[str, Any]:
    """
    Deletes a specific draft email from Gmail.

    Args:
        draft_id: The ID of the draft to delete.

    Returns:
        A dictionary confirming the deletion.
    """
    logger.info(f"Executing delete_gmail_draft with draft_id: '{draft_id}'")
    if not draft_id or not draft_id.strip():
        raise ValueError("Draft ID is required")

    gmail_service = GmailService()
    result = gmail_service.delete_draft(draft_id=draft_id)

    if isinstance(result, dict) and result.get("error"):
        raise ValueError(result.get("message", "Failed to delete draft"))
    if not result:
        raise ValueError("Failed to delete draft")

    return {
        "message": f"Draft with ID '{draft_id}' deleted successfully.",
        "success": True,
    }


@mcp.tool(
    name="gmail_send_draft",
    description="Sends an existing draft email from Gmail.",
)
async def gmail_send_draft(draft_id: str) -> dict[str, Any]:
    """
    Sends a specific draft email.

    Args:
        draft_id: The ID of the draft to send.

    Returns:
        A dictionary containing the details of the sent message or an error.
    """
    logger.info(f"Executing gmail_send_draft tool for draft_id: '{draft_id}'")
    if not draft_id or not draft_id.strip():
        raise ValueError("Draft ID cannot be empty.")

    gmail_service = GmailService()
    result = gmail_service.send_draft(draft_id=draft_id)

    if isinstance(result, dict) and result.get("error"):
        raise ValueError(result.get("message", "Error sending draft"))

    if not result:  # Should be caught by error dict check
        raise ValueError(f"Failed to send draft '{draft_id}'")

    return result


@mcp.tool(
    name="gmail_bulk_delete_messages",
    description="Delete multiple emails at once by providing a list of message IDs.",
)
async def gmail_bulk_delete_messages(
    message_ids: list[str],
) -> dict[str, Any]:
    """
    Deletes multiple Gmail emails using a list of message IDs.

    Args:
        message_ids: A list of email message IDs to delete.

    Returns:
        A dictionary summarizing the deletion result.
    """
    # Validation first - check if it's a list
    if not isinstance(message_ids, list):
        raise ValueError("Message IDs must be provided as a list")

    # Then check if the list is empty
    if not message_ids:
        raise ValueError("Message IDs list cannot be empty")

    logger.info(f"Executing gmail_bulk_delete_messages with {len(message_ids)} IDs")

    gmail_service = GmailService()
    result = gmail_service.bulk_delete_messages(message_ids=message_ids)

    if not result or (isinstance(result, dict) and result.get("error")):
        error_msg = "Error during bulk deletion"
        if isinstance(result, dict):
            error_msg = result.get("message", error_msg)
        raise ValueError(error_msg)

    return result


@mcp.tool(
    name="gmail_archive_messages",
    description="Archive multiple emails at once, removing them from the inbox. They remain accessible in All Mail.",
)
async def gmail_archive_messages(
    message_ids: list[str],
) -> dict[str, Any]:
    """
    Archives multiple Gmail emails by removing the INBOX label.

    Args:
        message_ids: A list of email message IDs to archive.

    Returns:
        A dictionary summarizing the archive result.
    """
    if not isinstance(message_ids, list):
        raise ValueError("Message IDs must be provided as a list")

    if not message_ids:
        raise ValueError("Message IDs list cannot be empty")

    logger.info(f"Executing gmail_archive_messages with {len(message_ids)} IDs")

    gmail_service = GmailService()
    result = gmail_service.archive_messages(message_ids=message_ids)

    if not result or (isinstance(result, dict) and result.get("error")):
        error_msg = "Error during archiving"
        if isinstance(result, dict):
            error_msg = result.get("message", error_msg)
        raise ValueError(error_msg)

    return result


@mcp.tool(
    name="gmail_list_labels",
    description="List all Gmail labels for the authenticated user.",
)
async def gmail_list_labels() -> dict[str, Any]:
    """
    Lists all Gmail labels (both system and user-created).

    Returns:
        A dictionary containing the list of labels.
    """
    logger.info("Executing gmail_list_labels tool")

    gmail_service = GmailService()
    result = gmail_service.get_labels()

    if isinstance(result, dict) and result.get("error"):
        raise ValueError(result.get("message", "Error listing labels"))

    return {"count": len(result), "labels": result}


@mcp.tool(
    name="gmail_create_label",
    description="Create a new Gmail label. Supports nested labels using '/' separator (e.g. 'Receipts/Groceries').",
)
async def gmail_create_label(name: str) -> dict[str, Any]:
    """
    Creates a new Gmail label.

    Args:
        name: The display name for the label. Use '/' for nesting.

    Returns:
        A dictionary containing the created label's id and name.
    """
    logger.info(f"Executing gmail_create_label tool with name: '{name}'")
    if not name or not name.strip():
        raise ValueError("Label name cannot be empty")

    gmail_service = GmailService()
    result = gmail_service.create_label(name=name)

    if not result or (isinstance(result, dict) and result.get("error")):
        error_msg = "Error creating label"
        if isinstance(result, dict):
            error_msg = result.get("message", error_msg)
        raise ValueError(error_msg)

    return result


@mcp.tool(
    name="gmail_label_messages",
    description="Add or remove labels from multiple Gmail messages. Use label IDs (not names) from gmail_list_labels or gmail_create_label.",
)
async def gmail_label_messages(
    message_ids: list[str],
    add_label_ids: list[str] | None = None,
    remove_label_ids: list[str] | None = None,
) -> dict[str, Any]:
    """
    Adds or removes labels from Gmail messages.

    Args:
        message_ids: A list of email message IDs to modify.
        add_label_ids: Label IDs to add to the messages.
        remove_label_ids: Label IDs to remove from the messages.

    Returns:
        A dictionary summarizing the label modification result.
    """
    if not isinstance(message_ids, list):
        raise ValueError("Message IDs must be provided as a list")
    if not message_ids:
        raise ValueError("Message IDs list cannot be empty")
    if not add_label_ids and not remove_label_ids:
        raise ValueError("At least one of add_label_ids or remove_label_ids must be provided")

    logger.info(f"Executing gmail_label_messages with {len(message_ids)} IDs")

    gmail_service = GmailService()
    result = gmail_service.label_messages(
        message_ids=message_ids,
        add_label_ids=add_label_ids,
        remove_label_ids=remove_label_ids,
    )

    if not result or (isinstance(result, dict) and result.get("error")):
        error_msg = "Error modifying labels"
        if isinstance(result, dict):
            error_msg = result.get("message", error_msg)
        raise ValueError(error_msg)

    return result


@mcp.tool(
    name="gmail_list_filters",
    description="List all Gmail filters for the authenticated user.",
)
async def gmail_list_filters() -> dict[str, Any]:
    """
    Lists all Gmail filters.

    Returns:
        A dictionary containing the list of filters with their criteria and actions.
    """
    logger.info("Executing gmail_list_filters tool")

    gmail_service = GmailService()
    result = gmail_service.list_filters()

    if isinstance(result, dict) and result.get("error"):
        raise ValueError(result.get("message", "Error listing filters"))

    return {"count": len(result), "filters": result}


@mcp.tool(
    name="gmail_create_filter",
    description="Create a Gmail filter to automatically process incoming emails. Requires at least one criteria and one action. Use label IDs (not names) for add_label_ids/remove_label_ids.",
)
async def gmail_create_filter(
    from_address: str | None = None,
    to_address: str | None = None,
    subject: str | None = None,
    query: str | None = None,
    negated_query: str | None = None,
    has_attachment: bool | None = None,
    add_label_ids: list[str] | None = None,
    remove_label_ids: list[str] | None = None,
    forward_to: str | None = None,
) -> dict[str, Any]:
    """
    Creates a Gmail filter for automatic email processing.

    Args:
        from_address: Match emails from this sender.
        to_address: Match emails to this recipient.
        subject: Match emails with this subject.
        query: Match emails using Gmail search query syntax.
        negated_query: Exclude emails matching this query.
        has_attachment: If True, match only emails with attachments.
        add_label_ids: Label IDs to apply to matching emails.
        remove_label_ids: Label IDs to remove from matching emails.
        forward_to: Email address to forward matching emails to.

    Returns:
        A dictionary containing the created filter details.
    """
    # Build criteria dict from provided parameters
    criteria: dict[str, Any] = {}
    if from_address:
        criteria["from"] = from_address
    if to_address:
        criteria["to"] = to_address
    if subject:
        criteria["subject"] = subject
    if query:
        criteria["query"] = query
    if negated_query:
        criteria["negatedQuery"] = negated_query
    if has_attachment is not None:
        criteria["hasAttachment"] = has_attachment

    if not criteria:
        raise ValueError("At least one filter criteria must be provided (from_address, to_address, subject, query, etc.)")

    # Build action dict from provided parameters
    action: dict[str, Any] = {}
    if add_label_ids:
        action["addLabelIds"] = add_label_ids
    if remove_label_ids:
        action["removeLabelIds"] = remove_label_ids
    if forward_to:
        action["forward"] = forward_to

    if not action:
        raise ValueError("At least one filter action must be provided (add_label_ids, remove_label_ids, or forward_to)")

    logger.info(f"Executing gmail_create_filter tool with criteria: {criteria}")

    gmail_service = GmailService()
    result = gmail_service.create_filter(criteria=criteria, action=action)

    if not result or (isinstance(result, dict) and result.get("error")):
        error_msg = "Error creating filter"
        if isinstance(result, dict):
            error_msg = result.get("message", error_msg)
        raise ValueError(error_msg)

    return result


@mcp.tool(
    name="gmail_delete_filter",
    description="Delete a Gmail filter by its ID. Use gmail_list_filters to find filter IDs.",
)
async def gmail_delete_filter(filter_id: str) -> dict[str, Any]:
    """
    Deletes a Gmail filter.

    Args:
        filter_id: The ID of the filter to delete.

    Returns:
        A dictionary confirming the deletion.
    """
    logger.info(f"Executing gmail_delete_filter tool with filter_id: '{filter_id}'")
    if not filter_id or not filter_id.strip():
        raise ValueError("Filter ID cannot be empty")

    gmail_service = GmailService()
    result = gmail_service.delete_filter(filter_id=filter_id)

    if not result or (isinstance(result, dict) and result.get("error")):
        error_msg = "Error deleting filter"
        if isinstance(result, dict):
            error_msg = result.get("message", error_msg)
        raise ValueError(error_msg)

    return result


@mcp.tool(
    name="gmail_send_email",
    description="Composes and sends an email directly, optionally with file attachments.",
)
async def gmail_send_email(
    to: list[str] | str,
    subject: str,
    body: str,
    cc: list[str] | str | None = None,
    bcc: list[str] | str | None = None,
    html_body: str | None = None,
    attachments: list[str] | None = None,
) -> dict[str, Any]:
    """
    Composes and sends an email message.

    Args:
        to: Primary recipient(s). A list of addresses, or a single address; a
            JSON-array string is also accepted and normalized.
        subject: The subject line of the email.
        body: The plain text body content of the email.
        cc: Optional. CC recipient(s), same accepted forms as ``to``.
        bcc: Optional. BCC recipient(s), same accepted forms as ``to``.
        html_body: Optional. HTML body; when provided the email is sent as
            multipart/alternative (plain ``body`` + HTML).
        attachments: Optional. A list of absolute file paths to attach.

    Returns:
        A dictionary containing the details of the sent message or an error.
    """
    logger.info(f"Executing gmail_send_email tool to: {to}, subject: '{subject}'")
    # The service normalizes str / JSON-array-string / list into a clean list and
    # rejects an empty 'to', so accept any of those forms here.
    if not to:
        raise ValueError("Recipients 'to' cannot be empty.")
    if not subject or not subject.strip():
        raise ValueError("Subject cannot be empty.")
    if body is None:
        raise ValueError("Body cannot be None (can be an empty string).")

    gmail_service = GmailService()
    result = gmail_service.send_email(
        to=to, subject=subject, body=body, cc=cc, bcc=bcc, html_body=html_body, attachments=attachments
    )

    if isinstance(result, dict) and result.get("error"):
        raise ValueError(result.get("message", "Error sending email"))

    if not result:
        raise ValueError("Failed to send email")

    return result
