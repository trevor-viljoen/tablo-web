"""Errors must never show the addresses they came from, which contain account tokens."""

import logging
import traceback

import httpx
import pytest
import requests
from fastapi.testclient import TestClient
from tablo_api import TabloClient
from tablo_api.models import TabloDevice

from app.log_buffer import recent_logs
from app.main import app
from app.state import AppState, state
from app.streaming import TabloUnavailable, describe_error

SECRET = "private-token"
URL = f"https://tablo.example/account/{SECRET}/guide/channels/"


@pytest.fixture
def refused(monkeypatch):
    """Every request to the Tablo or its cloud is refused, naming a private address."""
    def refuse(*args, **kwargs):
        response = requests.Response()
        response.status_code, response.url = 401, URL
        response.raise_for_status()

    device = TabloDevice.model_construct(
        sid="S1", name="T", local_url="http://192.0.2.10", client_id="c",
        lighthouse_token=SECRET, account_token=SECRET,
    )
    monkeypatch.setattr(TabloClient, "channels", refuse)
    monkeypatch.setattr(TabloClient, "watch", refuse)
    monkeypatch.setattr(AppState, "is_authenticated", property(lambda self: True))
    monkeypatch.setattr(state, "active_device", device)
    monkeypatch.setattr(state, "_channels", None)
    monkeypatch.setattr(state, "_grid_cache", None)
    recent_logs.clear()


@pytest.mark.parametrize(("method", "path"), [
    ("GET", "/api/channels"),
    ("GET", "/api/channels/guide"),
    ("GET", "/api/channels/guide-grid"),
    ("POST", "/api/stream/c1"),
    ("GET", "/api/iptv/live/c1"),
])
def test_replies_and_logs_give_the_status_but_not_the_address(refused, capfd, method, path):
    reply = TestClient(app).request(method, path)
    assert reply.status_code == 502
    assert "HTTP 401" in reply.text
    output = capfd.readouterr()
    assert SECRET not in reply.text + output.out + output.err + "".join(recent_logs)


@pytest.mark.parametrize("path", ["/api/channels/guide/stream", "/api/iptv/playlist.m3u"])
def test_crash_reports_leave_out_the_address(refused, path):
    with pytest.raises(TabloUnavailable) as crash:
        TestClient(app).get(path)
    assert SECRET not in "".join(traceback.format_exception(crash.value))


def test_describe_error_handles_both_http_libraries():
    request = httpx.Request("GET", URL)
    refused = httpx.HTTPStatusError(URL, request=request, response=httpx.Response(503, request=request))
    assert describe_error(refused) == "HTTP 503"
    assert describe_error(requests.ConnectionError(URL)) == "ConnectionError"
    assert describe_error(httpx.InvalidURL(URL)) == "InvalidURL"


@pytest.mark.anyio
async def test_a_failed_stream_check_is_logged_without_details(monkeypatch, caplog):
    from app import streaming

    manager = streaming.StreamManager(None)

    async def fail():
        monkeypatch.setattr(manager, "check", stop)
        raise KeyError(URL)

    async def stop():
        raise SystemExit

    monkeypatch.setattr(streaming, "CHECK_INTERVAL", 0)
    monkeypatch.setattr(manager, "check", fail)
    with caplog.at_level(logging.ERROR), pytest.raises(SystemExit):
        await manager.run()
    assert "Stream check failed (KeyError)" in caplog.text
    assert SECRET not in caplog.text
