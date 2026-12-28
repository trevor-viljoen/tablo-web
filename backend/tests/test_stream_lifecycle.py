"""Tests for renewing, releasing and cleaning up streams, against a fake Tablo."""

import subprocess
import sys

import httpx
import pytest
from tablo_api.models import TabloDevice, TabloStream

from app import state as state_module
from app.routes import stream as stream_routes
from app.state import STREAM_CHECK_INTERVAL, STREAM_IDLE_TIMEOUT, AppState


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def tablo(monkeypatch):
    """An AppState signed in to a fake Tablo that records what it is asked."""
    app_state = AppState()
    app_state.calls = []
    app_state.fail = False

    def handler(request: httpx.Request) -> httpx.Response:
        app_state.calls.append((request.method, request.url.path))
        return httpx.Response(500 if app_state.fail else 204)

    app_state._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    app_state.active_device = TabloDevice.model_construct(
        sid="S1", name="Test", local_url="http://192.0.2.10:8887"
    )
    opened = iter(range(1, 100))
    monkeypatch.setattr(
        state_module.TabloClient,
        "watch",
        lambda self, identifier: TabloStream(
            channel_identifier=identifier,
            playlist_url="http://192.0.2.10:80/stream/pl.m3u8",
            token=f"tok{next(opened)}",
            keepalive=165,
        ),
    )
    return app_state


def _sleeper() -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])


@pytest.mark.anyio
async def test_stopping_kills_ffmpeg_removes_files_and_releases_tuner(tablo, tmp_path):
    session_id, sess = await tablo.start_stream("c1")
    sess.proc = _sleeper()
    sess.work_dir = tmp_path / "work"
    sess.work_dir.mkdir()
    (sess.work_dir / "000.ts").touch()

    await tablo.stop_session(session_id)

    assert sess.proc.poll() is not None
    assert not sess.work_dir.exists()
    assert tablo.calls == [("DELETE", "/player/sessions/tok1")]
    assert tablo.get_session(session_id) is None
    assert tablo.stop_session(session_id) is None


@pytest.mark.anyio
async def test_watched_stream_is_renewed_only_when_due(tablo):
    _, sess = await tablo.start_stream("c1")

    await tablo.check_streams()
    assert tablo.calls == []

    sess.renewed_at -= 90
    await tablo.check_streams()
    await tablo.check_streams()
    assert tablo.calls == [("POST", "/player/sessions/tok1/keepalive")]


@pytest.mark.anyio
async def test_failed_renewal_is_retried_and_never_logs_the_token(tablo, caplog):
    _, sess = await tablo.start_stream("c1")
    sess.renewed_at -= 90
    tablo.fail = True

    await tablo.check_streams()
    assert "HTTP 500" in caplog.text
    await tablo.check_streams()
    assert len(tablo.calls) == 1

    for _ in range(360):  # an hour of checks, ten seconds apart
        sess.renewed_at -= STREAM_CHECK_INTERVAL
        await tablo.check_streams()
    assert 20 < len(tablo.calls) < 40
    assert caplog.text.count("Could not renew") == 1

    tablo.fail = False
    sess.renewed_at -= 3600
    await tablo.check_streams()
    assert sess.failed_renewals == 0
    assert "tok1" not in "".join(r.getMessage() for r in caplog.records if r.name == "app.state")


@pytest.mark.anyio
async def test_ffmpeg_restarts_are_limited_and_stop_with_the_stream(tablo, monkeypatch):
    monkeypatch.setattr(state_module, "FFMPEG_RESTART_DELAYS", (0, 0))
    session_id, sess = await tablo.start_stream("c1")
    sess.launch([sys.executable, "-c", ""])

    assert await tablo.wait_to_restart(session_id, sess)
    assert await tablo.wait_to_restart(session_id, sess)
    assert not await tablo.wait_to_restart(session_id, sess)

    # A long healthy run earns a fresh set of attempts
    sess._launched_at -= state_module.FFMPEG_HEALTHY_AFTER + 1
    assert await tablo.wait_to_restart(session_id, sess)

    await tablo.stop_session(session_id)
    assert not await tablo.wait_to_restart(session_id, sess)


@pytest.mark.anyio
async def test_abandoned_stream_is_stopped_and_watched_one_is_kept(tablo):
    _, sess = await tablo.start_stream("c1")
    await tablo.start_stream("c2")
    sess.last_used -= STREAM_IDLE_TIMEOUT + 1
    sess.renewed_at -= STREAM_IDLE_TIMEOUT + 1

    await tablo.check_streams()
    await tablo.shutdown()

    assert tablo.calls[0] == ("DELETE", "/player/sessions/tok1")
    assert ("POST", "/player/sessions/tok1/keepalive") not in tablo.calls
    # The watched one is only released by the shutdown
    assert tablo.calls[1:] == [("DELETE", "/player/sessions/tok2")]


@pytest.mark.anyio
async def test_transcode_limit_stops_the_least_recently_watched(tablo, monkeypatch, tmp_path):
    monkeypatch.setattr(stream_routes, "state", tablo)
    monkeypatch.setattr(stream_routes, "TRANSCODE_DIR", tmp_path)
    real_popen = subprocess.Popen
    monkeypatch.setattr(
        state_module.subprocess,
        "Popen",
        lambda cmd, **kw: real_popen([sys.executable, "-c", "import time; time.sleep(60)"]),
    )
    ids = []
    for n in range(stream_routes.MAX_TRANSCODE_SESSIONS + 1):
        session_id, sess = await tablo.start_stream(f"c{n}")
        ids.append(session_id)
        if n == stream_routes.MAX_TRANSCODE_SESSIONS:
            # The oldest is still being watched; the second has gone quiet
            tablo.streams[ids[1]].last_used -= 60
        await stream_routes.start_transcoder(session_id, sess)

    assert ids[1] not in tablo.streams
    assert ids[0] in tablo.streams
    assert len(tablo.streams) == stream_routes.MAX_TRANSCODE_SESSIONS
    await tablo.shutdown()
