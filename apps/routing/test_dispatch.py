from unittest.mock import Mock, patch

import pytest

from . import fiery_api as api
from . import services


@pytest.mark.parametrize("transport", ["cups", "api"])
def test_master_dispatch(settings, transport):
    settings.FIERY_TRANSPORT = transport
    opts = {
        "print_user": "desk",
        "extra_attributes": {"EFUseMaster": "formC1"},
        "sheet_size_pt": (612, 792),
    }
    with (
        patch.object(services, "send_to_fiery_api") as rest,
        patch.object(services, "send_to_fiery_lpr") as lpr,
    ):
        services.send_to_fiery("test.pdf", Mock(), via="lpr", **opts)
        target = rest if transport == "api" else lpr
        assert target.call_args.kwargs.items() >= opts.items()


def test_hold_update():
    client = Mock()
    for key in ["EF Raster", "job-action", "q_u eue"]:
        with pytest.raises(api.FieryValidationError, match="Hold"):
            api.FieryClient.update_job_attributes(client, "123", {key: "release"})
    client._request.assert_not_called()
    pairs = api._parse_extra_lpr_options("InputSlot=Tray5 queue=print")
    assert any(api._is_hold_override(k, v) for k, v, _ in pairs)


def test_failed_login_closes():
    client = Mock()
    client.login.side_effect = RuntimeError
    with pytest.raises(RuntimeError):
        api.FieryClient.__enter__(client)
    client.close.assert_called_once()
