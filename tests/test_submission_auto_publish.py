"""Founder submissions publish and email without a staff click."""

import re
from unittest.mock import patch

import pytest
from django.core import mail
from rest_framework.test import APIClient

from api.models import Tool, ToolSubmission
from api.submission_enrichment import enrich_submission
from api.submission_mail import EXTENSION_SUBMITTER
from api.submission_publish import auto_publish_submission, publish_submission


@pytest.fixture
def api_client():
    return APIClient()


def _with_email_code(api_client, payload):
    sent = api_client.post(
        "/submissions/request-email-code/",
        {"email": payload["submitter_email"]},
        format="json",
    )
    assert sent.status_code == 200
    code = re.search(r"\b(\d{6})\b", mail.outbox[-1].body)
    assert code
    return {**payload, "email_code": code.group(1)}


def _payload(**overrides):
    data = {
        "name": "Helper",
        "description": (
            "Helper drafts replies for a support inbox used by a small team."
        ),
        "website": "https://helper.example",
        "submitter_email": "founder@example.com",
        "submitter_name": "A Founder",
    }
    data.update(overrides)
    return data


@pytest.mark.django_db
def test_founder_submission_is_approved_and_emailed(
    api_client, django_capture_on_commit_callbacks
):
    with (
        patch(
            "api.ai_enrichment.enrich_tool_data",
            return_value={"tags": ["support"], "short_description": "Support drafts"},
        ),
        django_capture_on_commit_callbacks(execute=True),
    ):
        response = api_client.post(
            "/submissions/",
            _with_email_code(api_client, _payload()),
            format="json",
        )

    assert response.status_code == 201
    submission = ToolSubmission.objects.get(submitter_email="founder@example.com")
    assert submission.status == "approved"
    assert submission.enrichment_status == "succeeded"
    assert submission.approved_tool_id
    assert submission.listed_email_sent_at
    tool = Tool.objects.get(pk=submission.approved_tool_id)
    assert tool.name == "Helper"
    assert tool.tags == ["support"]
    listed = [
        message
        for message in mail.outbox
        if "You're live on One9Founders" in message.subject
    ]
    assert len(listed) == 1
    assert listed[0].to == ["founder@example.com"]
    assert f"/tool/{tool.slug}" in listed[0].body


@pytest.mark.django_db
def test_failed_enrichment_still_publishes_and_emails(
    api_client, django_capture_on_commit_callbacks
):
    with (
        patch(
            "api.ai_enrichment.enrich_tool_data",
            side_effect=RuntimeError("provider down"),
        ),
        django_capture_on_commit_callbacks(execute=True),
    ):
        response = api_client.post(
            "/submissions/",
            _with_email_code(api_client, _payload()),
            format="json",
        )

    assert response.status_code == 201
    submission = ToolSubmission.objects.get()
    assert submission.enrichment_status == "failed"
    assert submission.status == "approved"
    assert submission.listed_email_sent_at
    assert Tool.objects.filter(name="Helper").exists()


@pytest.mark.django_db
def test_listing_email_failure_keeps_the_approval():
    submission = ToolSubmission.objects.create(
        name="Mail Down",
        description="A tool whose listing email should not undo approval.",
        website="https://mail-down.example",
        submitter_email="founder@example.com",
        submitter_name="Founder",
    )
    with patch(
        "api.submission_publish.send_listed_email",
        side_effect=OSError("ses down"),
    ):
        assert auto_publish_submission(submission.pk) is True

    submission.refresh_from_db()
    assert submission.status == "approved"
    assert submission.approved_tool_id
    assert submission.listed_email_sent_at is None


@pytest.mark.django_db
def test_auto_publish_does_not_resend_a_listed_email():
    submission = ToolSubmission.objects.create(
        name="Once",
        description="A tool that should only email the founder one time.",
        website="https://once.example",
        submitter_email="founder@example.com",
        submitter_name="Founder",
    )
    with patch("api.submission_mail.send_mail", return_value=1) as send_mail:
        assert auto_publish_submission(submission.pk) is True
        assert auto_publish_submission(submission.pk) is False

    send_mail.assert_called_once()
    submission.refresh_from_db()
    assert submission.listed_email_sent_at is not None


@pytest.mark.django_db
def test_extension_suggestion_stays_pending():
    submission = ToolSubmission.objects.create(
        name="Suggested",
        description="Tool suggested via Chrome extension from domain: example.com",
        website="https://example.com",
        submitter_email=EXTENSION_SUBMITTER,
        submitter_name="extension",
    )
    with patch("api.submission_mail.send_mail") as send_mail:
        assert auto_publish_submission(submission.pk) is False

    send_mail.assert_not_called()
    submission.refresh_from_db()
    assert submission.status == "pending"
    assert submission.approved_tool_id is None


@pytest.mark.django_db
def test_non_english_submission_stays_pending():
    submission = ToolSubmission.objects.create(
        name="Voix",
        description="Transformez des textes avec une voix naturelle pour les equipes.",
        website="https://voix.example",
        submitter_email="founder@example.com",
        submitter_name="Founder",
    )
    assert "non-English" in submission.admin_notes
    with patch("api.submission_mail.send_mail") as send_mail:
        assert auto_publish_submission(submission.pk) is False

    send_mail.assert_not_called()
    submission.refresh_from_db()
    assert submission.status == "pending"


@pytest.mark.django_db
def test_rejected_submission_is_not_auto_published():
    submission = ToolSubmission.objects.create(
        name="Nope",
        description="A rejected tool should stay off the directory.",
        website="https://nope.example",
        submitter_email="founder@example.com",
        submitter_name="Founder",
        status="rejected",
    )
    assert auto_publish_submission(submission.pk) is False
    submission.refresh_from_db()
    assert submission.status == "rejected"
    assert Tool.objects.filter(name="Nope").count() == 0


@pytest.mark.django_db
def test_staff_publish_also_sends_the_listed_email():
    submission = ToolSubmission.objects.create(
        name="Staff Listed",
        description="A staff-approved tool should email the founder immediately.",
        website="https://staff-listed.example",
        submitter_email="founder@example.com",
        submitter_name="Founder",
    )
    with patch("api.submission_mail.send_mail", return_value=1) as send_mail:
        publish_submission(submission)

    send_mail.assert_called_once()
    submission.refresh_from_db()
    assert submission.status == "approved"
    assert submission.listed_email_sent_at is not None


@pytest.mark.django_db
def test_reenrich_command_publishes_a_pending_submission():
    from django.core.management import call_command

    submission = ToolSubmission.objects.create(
        name="Retry Listed",
        description="A failed enrichment can still be listed after a retry.",
        website="https://retry-listed.example",
        submitter_email="founder@example.com",
        submitter_name="Founder",
        enrichment_status="failed",
    )
    with (
        patch(
            "api.ai_enrichment.enrich_tool_data",
            return_value={"tags": ["retry"]},
        ),
        patch("api.submission_mail.send_mail", return_value=1),
    ):
        call_command("reenrich_failed_submissions", f"--id={submission.pk}")

    submission.refresh_from_db()
    assert submission.enrichment_status == "succeeded"
    assert submission.status == "approved"
    assert submission.listed_email_sent_at is not None


@pytest.mark.django_db
def test_direct_enrich_helper_does_not_publish_by_itself():
    submission = ToolSubmission.objects.create(
        name="Enrich Only",
        description="Calling enrichment alone should not approve the submission.",
        website="https://enrich-only.example",
        submitter_email="founder@example.com",
        submitter_name="Founder",
    )
    with patch(
        "api.ai_enrichment.enrich_tool_data",
        return_value={"tags": ["only"]},
    ):
        enrich_submission(submission.pk)

    submission.refresh_from_db()
    assert submission.enrichment_status == "succeeded"
    assert submission.status == "pending"
