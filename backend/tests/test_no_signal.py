"""A channel the Tablo can't tune says so on the page, to Jellyfin and in the log."""

import pytest
import requests
from fastapi.testclient import TestClient
from tablo_api.models import TabloDevice

from app import streaming
from app.main import app
from app.state import state
from app.streaming import channel_number, describe_error

DEVICE = TabloDevice.model_construct(sid="S1", name="Test", local_url="http://192.0.2.10:8887")


def refusal(body: bytes) -> requests.HTTPError:
    response = requests.Response()
    response.status_code = 503
    response._content = body
    return requests.HTTPError("http://192.0.2.10/private-token", response=response)


def tablo_error(details: str) -> requests.HTTPError:
    return refusal(
        b'{"error": {"code": "playback_failed", "details": "%s"}}' % details.encode()
    )


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(type(state), "is_authenticated", property(lambda self: True))
    monkeypatch.setattr(state, "require_device", lambda: DEVICE)
    return TestClient(app)


def refuse_with(monkeypatch, error):
    def watch(self, identifier):
        raise error
    monkeypatch.setattr(streaming.TabloClient, "watch", watch)


@pytest.mark.parametrize(("method", "path"), [
    ("POST", "/api/stream/S12345_004_04"),
    ("GET", "/api/iptv/live/S12345_004_04"),
])
def test_no_signal_is_shown_and_logged(client, monkeypatch, caplog, method, path):
    refuse_with(monkeypatch, tablo_error("no_signal_lock"))
    response = client.request(method, path)
    assert response.status_code == 502
    assert response.json() == {"detail": "No signal on this channel"}
    assert "Could not open channel 4.4 (HTTP 503, no_signal_lock)" in caplog.text
    assert "12345" not in caplog.text
    assert "private-token" not in caplog.text


def test_other_refusals_keep_their_reason(client, monkeypatch, caplog):
    refuse_with(monkeypatch, tablo_error("no_available_tuners"))
    response = client.post("/api/stream/S12345_004_04")
    assert response.json() == {"detail": "Stream error: HTTP 503, no_available_tuners"}
    assert "Could not open channel 4.4 (HTTP 503, no_available_tuners)" in caplog.text


@pytest.mark.parametrize("body", [
    b"", b"<html>", b"[]", b"null", b'{"error": "x"}', b'{"error": {"details": null}}',
    b'{"error": {"details": "see http://192.0.2.10/?token=abc"}}',
])
def test_unexpected_replies_show_only_the_status(body):
    assert describe_error(refusal(body)) == "HTTP 503"


def test_channel_number_leaves_out_everything_else():
    assert channel_number("S12345_004_04") == "channel 4.4"
    assert channel_number("some-app\nforged line") == "a streaming channel"
