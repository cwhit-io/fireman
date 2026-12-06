import json
from unittest.mock import patch

import pytest
from django.urls import reverse
from django.utils import timezone

from .models import AskEmberConversation

MAILBOX = "term_fireman"


@pytest.fixture(autouse=True)
def configure_ember(settings, monkeypatch, tmp_path):
    settings.ASK_EMBER_ORCA_BOT_ID = "ember"
    settings.ASK_EMBER_ORCA_CLI = "/opt/orca/bin/orca"
    settings.ASK_EMBER_ORCA_MAILBOX = MAILBOX
    settings.ASK_EMBER_ORCA_BOT_DIR = tmp_path
    monkeypatch.setattr("core.ask_ember.ensure_mailbox", lambda: MAILBOX)


def test_requires_login(client):
    assert client.get(reverse("core:ask_ember")).status_code == 401


@pytest.mark.django_db
def test_reuses_the_signed_in_users_chat(client, user, django_user_model):
    url = reverse("core:ask_ember")
    client.force_login(user)
    with patch("core.ask_ember.orca") as orca:
        orca.return_value = {
            "message": {
                "id": "msg_first",
                "to_handle": "orca_session_id:staff-chat",
                "from_handle": MAILBOX,
            }
        }
        response = client.post(
            url, {"question": "How do I print duplex?", "chat_id": "forged"}
        )
        assert response.json()["pending"] is True
        arguments = orca.call_args.args
        assert arguments[arguments.index("--chat") + 1] == "new"

        reply = {
            "thread_id": "msg_first",
            "to_handle": MAILBOX,
            "type": "status",
            "body": "Print on both sides.",
        }
        orca.return_value = {
            "messages": [{**reply, "from_handle": "orca_session_id:other"}]
        }
        assert client.get(url).json()["pending"] is True
        orca.return_value = {
            "messages": [{**reply, "from_handle": "orca_session_id:staff-chat"}]
        }
        assert client.get(url).json()["messages"][-1] == {
            "role": "ember",
            "text": "Print on both sides.",
        }

        AskEmberConversation.objects.filter(user=user).update(pending_since=None)
        orca.return_value = {
            "message": {
                "id": "msg_second",
                "to_handle": "orca_session_id:staff-chat",
                "from_handle": MAILBOX,
            }
        }
        assert (
            client.post(url, {"question": "What is long-edge binding?"}).status_code
            == 200
        )
        arguments = orca.call_args.args
        assert arguments[arguments.index("--chat") + 1] == "staff-chat"

        other = django_user_model.objects.create_user(username="another-staff-member")
        client.force_login(other)
        orca.reset_mock()
        assert client.get(url).json() == {"messages": [], "pending": False}
        orca.assert_not_called()
        orca.return_value["message"]["to_handle"] = "orca_session_id:another-chat"
        assert (
            client.post(url, {"question": "Can I print envelopes?"}).status_code == 200
        )
        arguments = orca.call_args.args
        assert arguments[arguments.index("--chat") + 1] == "new"


@pytest.mark.django_db
def test_orca_no_answer_notice_is_not_shown_as_ember(client, user):
    url = reverse("core:ask_ember")
    client.force_login(user)
    AskEmberConversation.objects.create(
        user=user,
        chat_id="staff-chat",
        pending_id="msg_first",
        pending_since=timezone.now(),
    )
    with patch("core.ask_ember.orca") as orca:
        orca.return_value = {
            "messages": [
                {
                    "thread_id": "msg_first",
                    "from_handle": "orca_session_id:staff-chat",
                    "to_handle": MAILBOX,
                    "type": "status",
                    "body": "Ember ended its turn without answering your question, so do "
                    "it yourself or tell your owner that Ember couldn't take it.",
                }
            ]
        }
        data = client.get(url).json()
    assert data["pending"] is False
    assert data["messages"][-1]["role"] == "notice"


def test_page_note_uses_server_route_names():
    from .ask_ember import page_note

    note = page_note("/jobs/", '  Print   jobs "list"\n')
    assert "Fireman section: Print Jobs" in note
    assert "route: jobs:" in note
    assert 'page heading: "Print jobs \\"list\\""' in note
    assert page_note("https://evil.example/", "x") == ""
    assert page_note("//evil.example/", "x") == ""
    assert page_note("/no-such-page/", "x") == ""
    assert len(page_note("/jobs/", "h" * 5000)) < 300


@pytest.mark.django_db
def test_question_includes_the_page(client, user):
    client.force_login(user)
    with patch("core.ask_ember.orca") as orca:
        orca.return_value = {
            "message": {
                "id": "msg_first",
                "to_handle": "orca_session_id:staff-chat",
                "from_handle": MAILBOX,
            }
        }
        client.post(
            reverse("core:ask_ember"),
            {
                "question": "Why is this blurry?",
                "page_path": "/jobs/",
                "page_heading": "Jobs",
            },
        )
    body = orca.call_args.kwargs["body"]
    assert "Fireman section: Print Jobs" in body
    assert "reimpose" in body
    assert "[[job:" in body
    assert "fireman_upload" in body
    assert body.endswith("Why is this blurry?")


@pytest.mark.django_db
def test_open_job_is_described_and_hidden_from_other_staff(
    client, user, django_user_model
):
    from apps.jobs.models import PrintJob

    job = PrintJob.objects.create(name="Bulletin.pdf", owner=user, page_count=4)
    other = django_user_model.objects.create_user(username="someone-else")
    hidden = PrintJob.objects.create(name="Secret.pdf", owner=other)
    client.force_login(user)
    with patch("core.ask_ember.orca") as orca:
        orca.return_value = {
            "message": {
                "id": "msg_first",
                "to_handle": "orca_session_id:staff-chat",
                "from_handle": MAILBOX,
            }
        }
        client.post(
            reverse("core:ask_ember"),
            {
                "question": "Reimpose this as a postcard.",
                "page_path": reverse("jobs:detail", args=[job.pk]),
                "page_heading": "Bulletin.pdf",
            },
        )
        body = orca.call_args.kwargs["body"]
        assert f"job_id: {job.pk}" in body
        assert "Bulletin.pdf" in body
        assert "pages: 4" in body
        AskEmberConversation.objects.filter(user=user).update(
            pending_id="", pending_since=None
        )
        client.post(
            reverse("core:ask_ember"),
            {
                "question": "What is this?",
                "page_path": reverse("jobs:detail", args=[hidden.pk]),
            },
        )
        assert "Secret.pdf" not in orca.call_args.kwargs["body"]


@pytest.mark.django_db
def test_reload_mark_reloads_the_page_and_is_not_shown(client, user):
    url = reverse("core:ask_ember")
    client.force_login(user)
    AskEmberConversation.objects.create(
        user=user,
        chat_id="staff-chat",
        pending_id="msg_first",
        pending_since=timezone.now(),
    )
    with patch("core.ask_ember.orca") as orca:
        orca.return_value = {
            "messages": [
                {
                    "thread_id": "msg_first",
                    "from_handle": "orca_session_id:staff-chat",
                    "to_handle": MAILBOX,
                    "type": "status",
                    "body": "Reimposed the bulletin.\n[[reload]]",
                }
            ]
        }
        data = client.get(url).json()
    assert data["reload"] is True
    assert data["messages"][-1] == {
        "role": "ember",
        "text": "Reimposed the bulletin.",
    }


@pytest.mark.django_db
@pytest.mark.parametrize(
    "body",
    [
        "Reimposed the bulletin.\\n[[reload]]",
        "Reimposed the bulletin. [[reload]]",
    ],
)
def test_reload_mark_is_hidden_when_it_is_not_its_own_line(client, user, body):
    url = reverse("core:ask_ember")
    client.force_login(user)
    AskEmberConversation.objects.create(
        user=user,
        chat_id="staff-chat",
        pending_id="msg_first",
        pending_since=timezone.now(),
    )
    with patch("core.ask_ember.orca") as orca:
        orca.return_value = {
            "messages": [
                {
                    "thread_id": "msg_first",
                    "from_handle": "orca_session_id:staff-chat",
                    "to_handle": MAILBOX,
                    "type": "status",
                    "body": body,
                }
            ]
        }
        data = client.get(url).json()
    assert data["reload"] is True
    assert "[[reload]]" not in data["messages"][-1]["text"]
    assert data["messages"][-1]["text"] == "Reimposed the bulletin."


@pytest.mark.django_db
@pytest.mark.parametrize(
    "body_template",
    [
        "Uploaded the fixed poster.\n[[job:{job_id}]]",
        "Uploaded the fixed poster.\\n[[job:{job_id}]]",
        "Uploaded the fixed poster. [[job:{job_id}]]\n[[reload]]",
    ],
)
def test_new_job_marker_opens_that_job(client, user, body_template):
    from apps.jobs.models import PrintJob

    job = PrintJob.objects.create(name="Fixed poster.pdf", owner=user)
    url = reverse("core:ask_ember")
    client.force_login(user)
    AskEmberConversation.objects.create(
        user=user,
        chat_id="staff-chat",
        pending_id="msg_first",
        pending_since=timezone.now(),
    )
    with patch("core.ask_ember.orca") as orca:
        orca.return_value = {
            "messages": [
                {
                    "thread_id": "msg_first",
                    "from_handle": "orca_session_id:staff-chat",
                    "to_handle": MAILBOX,
                    "type": "status",
                    "body": body_template.format(job_id=job.pk),
                }
            ]
        }
        data = client.get(url).json()
    assert data["open"] == reverse("jobs:detail", args=[job.pk])
    assert "reload" not in data
    assert "[[job:" not in data["messages"][-1]["text"]
    assert data["messages"][-1]["text"] == "Uploaded the fixed poster."


@pytest.mark.django_db
def test_new_job_marker_does_not_open_someone_elses_job(
    client, user, django_user_model
):
    from apps.jobs.models import PrintJob

    other = django_user_model.objects.create_user(username="someone-else")
    hidden = PrintJob.objects.create(name="Secret.pdf", owner=other)
    url = reverse("core:ask_ember")
    client.force_login(user)
    AskEmberConversation.objects.create(
        user=user,
        chat_id="staff-chat",
        pending_id="msg_first",
        pending_since=timezone.now(),
    )
    with patch("core.ask_ember.orca") as orca:
        orca.return_value = {
            "messages": [
                {
                    "thread_id": "msg_first",
                    "from_handle": "orca_session_id:staff-chat",
                    "to_handle": MAILBOX,
                    "type": "status",
                    "body": f"Uploaded it.\n[[job:{hidden.pk}]]",
                }
            ]
        }
        data = client.get(url).json()
    assert "open" not in data
    assert "reload" not in data
    assert "Secret" not in data["messages"][-1]["text"]
    assert data["messages"][-1]["text"] == "Uploaded it."


@pytest.mark.django_db
def test_section_suggestions_follow_the_page(client, user):
    client.force_login(user)
    response = client.get(reverse("jobs:list"))
    assert response.context["ask_ember_section"] == "Print Jobs"
    assert b"data-ask-ember-open" in response.content
    assert b"ember-avatar.webp" in response.content
    assert b'id="ask-ember-new"' in response.content


@pytest.mark.django_db
def test_uploaded_avatar_follows_orca_revision(client, user, tmp_path):
    image_url = reverse("core:ask_ember_avatar")
    assert client.get(image_url).status_code == 404
    client.force_login(user)
    page_url = reverse("jobs:list")
    bot_json = tmp_path / "bot.json"
    image_file = tmp_path / "avatar.png"

    for revision, image in [(5, b"first upload"), (6, b"second upload")]:
        bot_json.write_text(
            json.dumps({"avatar": "upload:abc", "avatarRevision": revision}),
            encoding="utf-8",
        )
        image_file.write_bytes(image)
        versioned_url = f"{image_url}?v={revision}"
        assert client.get(page_url).content.count(versioned_url.encode()) == 5
        response = client.get(versioned_url)
        assert response.headers["Content-Type"] == "image/png"
        assert b"".join(response.streaming_content) == image

    image_file.unlink()
    assert b"ember-avatar.webp" in client.get(page_url).content
    assert client.get(versioned_url).status_code == 302


@pytest.mark.django_db
def test_new_chat_clears_the_transcript_and_the_orca_thread(client, user):
    url = reverse("core:ask_ember")
    client.force_login(user)
    AskEmberConversation.objects.create(
        user=user,
        chat_id="staff-chat",
        messages=[
            {"role": "staff", "text": "Old question"},
            {"role": "ember", "text": "Old answer"},
        ],
        pending_id="msg_first",
        pending_since=timezone.now(),
    )

    with patch("core.ask_ember.orca") as orca:
        cleared = client.post(url, {"new_chat": "1"})
        orca.assert_not_called()
    assert cleared.status_code == 200
    assert cleared.json() == {"messages": [], "pending": False}
    chat = AskEmberConversation.objects.get(user=user)
    assert chat.chat_id == ""
    assert chat.messages == []
    assert chat.pending_id == ""
    assert chat.pending_since is None

    # A reply that belonged to the old thread must not reappear.
    with patch("core.ask_ember.orca") as orca:
        orca.return_value = {
            "messages": [
                {
                    "thread_id": "msg_first",
                    "from_handle": "orca_session_id:staff-chat",
                    "to_handle": MAILBOX,
                    "type": "status",
                    "body": "This answer is for the old chat.",
                }
            ]
        }
        assert client.get(url).json() == {"messages": [], "pending": False}
        orca.assert_not_called()

        orca.return_value = {
            "message": {
                "id": "msg_second",
                "to_handle": "orca_session_id:fresh-chat",
                "from_handle": MAILBOX,
            }
        }
        assert (
            client.post(url, {"question": "What paper for posters?"}).status_code == 200
        )
        arguments = orca.call_args.args
        assert arguments[arguments.index("--chat") + 1] == "new"


def test_new_chat_requires_login(client):
    assert client.post(reverse("core:ask_ember"), {"new_chat": "1"}).status_code == 401
