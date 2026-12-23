"""Publish a founder submission and email the submitter that it is live."""

from __future__ import annotations

import logging

from django.db import transaction

from .models import ToolSubmission
from .submission_mail import EXTENSION_SUBMITTER, send_listed_email

logger = logging.getLogger(__name__)

NON_ENGLISH_REVIEW_NOTE = "Flagged: non-English description pending review."


def _is_extension_submission(submission: ToolSubmission) -> bool:
    email = (submission.submitter_email or "").strip().lower()
    return email == EXTENSION_SUBMITTER


def email_listed_submission(submission: ToolSubmission) -> bool:
    """Email the submitter once. Failures leave listed_email_sent_at unset."""
    if submission.listed_email_sent_at:
        return False
    if submission.status != "approved" or not submission.approved_tool_id:
        return False
    if (
        _is_extension_submission(submission)
        or not (submission.submitter_email or "").strip()
    ):
        return False
    try:
        return send_listed_email(submission)
    except Exception:
        logger.exception(
            "Listed email failed for submission %s (%s)",
            submission.pk,
            submission.submitter_email,
        )
        return False


def publish_submission(submission: ToolSubmission) -> ToolSubmission:
    """Approve a pending submission, then send the listing email."""
    if submission.status == "pending":
        submission.approve_and_create_tool()
        submission.refresh_from_db()
    email_listed_submission(submission)
    submission.refresh_from_db()
    return submission


def auto_publish_submission(submission_id: int) -> bool:
    """Auto-approve an eligible founder submission after enrichment.

    Extension suggestions and non-English descriptions stay in the review
    queue. Returns True when this call approved the row.
    """
    with transaction.atomic():
        submission = (
            ToolSubmission.objects.select_for_update().filter(pk=submission_id).first()
        )
        if submission is None or submission.status != "pending":
            return False
        if _is_extension_submission(submission):
            return False
        if NON_ENGLISH_REVIEW_NOTE in (submission.admin_notes or ""):
            return False
        submission.approve_and_create_tool()

    submission = ToolSubmission.objects.filter(pk=submission_id).first()
    if submission is None:
        return False
    email_listed_submission(submission)
    return submission.status == "approved"
