from unittest.mock import patch

import pytest
from django.urls import reverse

from .models import AskEmberConversation

MAILBOX = "term_fireman"


@pytest.fixture(autouse=True)
def configure_ember(settings):
    settings.ASK_EMBER_ORCA_BOT_ID = "ember"
    settings.ASK_EMBER_ORCA_CLI = "/opt/orca/bin/orca"
    settings.ASK_EMBER_ORCA_MAILBOX = MAILBOX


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
