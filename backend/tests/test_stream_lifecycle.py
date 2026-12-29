"""Tests for sharing, renewing, releasing and converting streams, with a fake Tablo."""

import asyncio
import subprocess
import sys

import httpx
import pytest
from tablo_api.models import TabloDevice, TabloStream

from app import streaming
from app.routes import stream as stream_routes
from app.streaming import (
    CHECK_INTERVAL,
    KEEP_BEHIND,
    MAX_AHEAD,
    MAX_TRANSCODES,
    VIEWER_IDLE_TIMEOUT,
    LiveTranscode,
    RecordingTranscode,
    Runner,
    Source,
    StreamManager,
)

DEVICE = TabloDevice.model_construct(sid="S1", name="Test", local_url="http://192.0.2.10:8887")
RECORDING = "/recordings/series/episodes/7"
SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def streams(monkeypatch, tmp_path):
    """A StreamManager whose Tablo and FFmpeg are fake, recording device requests."""
    calls = []

    async def send(device, method, path):
        calls.append((method, path))
        await asyncio.sleep(0)
        request = httpx.Request(method, "http://192.0.2.10" + path)
        if manager.fail:
            return httpx.Response(500, request=request).raise_for_status()
        return httpx.Response(200, request=request, json=_stream("rec"))

    def _stream(token):
        return {"playlist_url": "http://192.0.2.10:80/pl.m3u8", "token": token, "keepalive": 165}

    opened = iter(range(1, 100))
    monkeypatch.setattr(
        streaming.TabloClient, "watch",
        lambda self, identifier: TabloStream(
            channel_identifier=identifier, **_stream(f"tok{next(opened)}")
        ),
    )
    real_popen = subprocess.Popen
    monkeypatch.setattr(streaming.subprocess, "Popen", lambda cmd, **kw: real_popen(SLEEP))
    monkeypatch.setattr(streaming, "TRANSCODE_DIR", tmp_path)
    manager = StreamManager(send)
    manager.calls = calls
    manager.fail = False
    return manager


@pytest.mark.anyio
async def test_viewers_of_one_channel_share_a_tuner_until_the_last_leaves(streams):
    (a, _), (b, _) = await asyncio.gather(
        streams.open_channel(DEVICE, "c1"), streams.open_channel(DEVICE, "c1")
    )
    other, _ = await streams.open_channel(DEVICE, "c2")
    assert streams.get(a).source is streams.get(b).source
    assert streams.get(other).source is not streams.get(a).source

    await streams.close(a)
    assert streams.calls == []
    await streams.close(b)
    assert streams.calls == [("DELETE", "/player/sessions/tok1")]
    assert streams.close(b) is None
    await streams.shutdown()


@pytest.mark.anyio
async def test_transcodes_are_shared_per_quality(streams):
    viewers = [(await streams.open_channel(DEVICE, "c1")) for _ in range(3)]
    for (_, viewer), quality in zip(viewers, ("standard", "standard", "low"), strict=True):
        await streams.transcode_live(viewer, quality)
    first, second, low = (viewer.transcode for _, viewer in viewers)
    assert first is second and first is not low

    await streams.close(viewers[0][0])
    assert first.runner.alive
    await streams.close(viewers[1][0])
    assert not first.runner.alive and not first.dir.exists()
    assert low.runner.alive and streams.calls == []
    await streams.shutdown()
    assert not low.runner.alive


@pytest.mark.anyio
async def test_watched_stream_is_renewed_only_when_due(streams):
    _, viewer = await streams.open_channel(DEVICE, "c1")
    await streams.check()
    assert streams.calls == []

    viewer.source.renewed_at -= 90
    await streams.check()
    await streams.check()
    assert streams.calls == [("POST", "/player/sessions/tok1/keepalive")]


@pytest.mark.anyio
async def test_failed_renewal_is_retried_and_never_logs_the_token(streams, caplog):
    _, viewer = await streams.open_channel(DEVICE, "c1")
    viewer.source.renewed_at -= 90
    streams.fail = True
    await streams.check()
    await streams.check()
    assert "HTTP 500" in caplog.text
    assert len(streams.calls) == 1

    for _ in range(360):  # an hour of checks, ten seconds apart
        viewer.source.renewed_at -= CHECK_INTERVAL
        await streams.check()
    assert 20 < len(streams.calls) < 40
    assert caplog.text.count("Could not renew") == 1

    streams.fail = False
    viewer.source.renewed_at -= 3600
    await streams.check()
    assert viewer.source.failed_renewals == 0
    assert "tok1" not in caplog.text


@pytest.mark.anyio
async def test_only_the_viewer_who_left_is_dropped(streams):
    left, viewer = await streams.open_channel(DEVICE, "c1")
    stayed, _ = await streams.open_channel(DEVICE, "c1")
    alone, abandoned = await streams.open_channel(DEVICE, "c2")
    for v in (viewer, abandoned):
        v.last_seen -= VIEWER_IDLE_TIMEOUT + 1

    await streams.check()
    await streams.shutdown()
    assert streams.get(left) is None and streams.get(alone) is None
    # c2 had no one else; c1 is only released by the shutdown
    assert streams.calls == [("DELETE", "/player/sessions/tok2"), ("DELETE", "/player/sessions/tok1")]
    assert stayed not in streams.viewers


@pytest.mark.anyio
async def test_transcode_limit_stops_the_least_recently_watched(streams):
    ids = []
    for n in range(MAX_TRANSCODES + 1):
        viewer_id, viewer = await streams.open_channel(DEVICE, f"c{n}")
        ids.append(viewer_id)
        if n == MAX_TRANSCODES:
            # The oldest is still being watched; the second has gone quiet
            streams.get(ids[1]).last_seen -= 60
        await streams.transcode_live(viewer, "standard")
    assert ids[1] not in streams.viewers
    assert ids[0] in streams.viewers
    assert len(streams.viewers) == MAX_TRANSCODES
    await streams.shutdown()


@pytest.mark.anyio
async def test_ffmpeg_restarts_are_limited_and_end_with_the_stream(streams, monkeypatch):
    monkeypatch.setattr(streaming, "FFMPEG_RESTART_DELAYS", (0, 0))
    runner = Runner([])
    runner.launch()
    assert await runner.restart()
    assert await runner.restart()
    assert not await runner.restart()

    # A long healthy run earns a fresh set of attempts
    runner._launched_at -= streaming.FFMPEG_HEALTHY_AFTER + 1
    assert await runner.restart()
    await runner.stop()
    assert not await runner.restart()


@pytest.mark.anyio
async def test_live_transcode_keeps_going_when_ffmpeg_exits(monkeypatch, tmp_path):
    """Uses real processes: each launch must be able to write its own output."""
    monkeypatch.setattr(streaming, "TRANSCODE_DIR", tmp_path)
    monkeypatch.setattr(streaming, "FFMPEG_RESTART_DELAYS", (0, 0))
    monkeypatch.setattr(streaming, "FFMPEG_INPUT", [sys.executable, "-c", "print('ran')"])
    stream = TabloStream(channel_identifier="c1", playlist_url="http://192.0.2.10/pl.m3u8")
    transcode = LiveTranscode(Source(stream, DEVICE), "standard")
    failed = asyncio.Event()
    transcode.start(on_failure=failed.set)
    await asyncio.wait_for(failed.wait(), 10)
    assert transcode.log_file.read_text().count("ran") == 3
    await transcode.stop()


class Browser:
    """Stands in for the request, which knows whether its browser is still there."""

    def __init__(self, left: bool) -> None:
        self.left = left

    async def is_disconnected(self) -> bool:
        return self.left


@pytest.mark.anyio
@pytest.mark.parametrize("left", [False, True])
async def test_a_channel_is_stopped_if_its_viewer_left_while_it_started(streams, monkeypatch, left):
    monkeypatch.setattr(stream_routes, "_require_auth", lambda: None)
    monkeypatch.setattr(stream_routes.state, "streams", streams)
    monkeypatch.setattr(stream_routes.state, "require_device", lambda: DEVICE)
    await stream_routes.start_stream(Browser(left), "c1", False, "standard")
    assert len(streams.viewers) == (0 if left else 1)
    await streams.shutdown()
    assert streams.calls == [("DELETE", "/player/sessions/tok1")]


@pytest.mark.anyio
async def test_starting_a_channel_waits_until_its_video_is_ready(streams, monkeypatch):
    """iPhones never start if they have to wait long for the first playlist."""
    monkeypatch.setattr(stream_routes, "_require_auth", lambda: None)
    monkeypatch.setattr(stream_routes.state, "streams", streams)
    monkeypatch.setattr(stream_routes.state, "require_device", lambda: DEVICE)
    starting = asyncio.create_task(stream_routes.start_stream(Browser(False), "c1", True, "standard"))
    await asyncio.sleep(0.3)
    assert not starting.done()

    (viewer,) = streams.viewers.values()
    (viewer.transcode.dir / "playlist.m3u8").write_text("#EXTM3U\n")
    assert (await asyncio.wait_for(starting, 5))["transcoded"]
    await streams.shutdown()


@pytest.mark.anyio
async def test_live_playlist_never_starts_with_a_discontinuity(monkeypatch, tmp_path):
    """iPhones stop after a first segment marked as a discontinuity."""
    monkeypatch.setattr(streaming, "TRANSCODE_DIR", tmp_path)
    stream = TabloStream(channel_identifier="c1", playlist_url="http://192.0.2.10/pl.m3u8")
    transcode = LiveTranscode(Source(stream, DEVICE), "standard")
    marker = "#EXT-X-DISCONTINUITY\n"
    head, first = "#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:0\n", "#EXTINF:6.006000,\n000.ts\n"
    # FFmpeg was restarted before this one, so its marker has to stay
    restarted = marker + "#EXTINF:6.006000,\n001.ts\n"
    (transcode.dir / "playlist.m3u8").write_text(head + marker + first + restarted)
    assert await transcode.playlist() == head + first + restarted
    await transcode.stop()


async def _recording(streams, duration=6000) -> RecordingTranscode:
    _, viewer = await streams.open_recording(DEVICE, RECORDING, duration, "standard")
    return viewer.transcode


@pytest.mark.anyio
async def test_recording_playlist_covers_the_whole_length(streams):
    playlist = await (await _recording(streams, duration=20)).playlist()
    assert playlist.count("#EXTINF:6.000") == 3
    assert "#EXTINF:2.000,\n3.ts\n#EXT-X-ENDLIST" in playlist
    assert streams.calls == [("POST", f"{RECORDING}/watch")]
    await streams.shutdown()


@pytest.mark.anyio
async def test_recording_jumps_when_seeking_and_waits_when_close(streams, monkeypatch):
    monkeypatch.setattr(streaming, "SEGMENT_TIMEOUT", 0)
    transcode = await _recording(streams)

    await transcode.segment("0")
    first_run = transcode.runner
    (transcode.dir / "0.ts").touch()
    await transcode.segment("3")
    assert transcode.runner is first_run

    await transcode.segment("500")
    assert transcode.runner is not first_run and not first_run.alive
    assert transcode.runner.cmd[transcode.runner.cmd.index("-ss") + 1] == "3000"

    # Seeking back to something still on disk needs no new run
    second_run = transcode.runner
    (transcode.dir / "490.ts").touch()
    assert await transcode.segment("490")
    assert transcode.runner is second_run
    assert await transcode.segment("1000") is None
    await streams.shutdown()


@pytest.mark.anyio
async def test_recording_work_ahead_and_behind_is_bounded(streams):
    transcode = await _recording(streams)
    (transcode.dir / "0.ts").touch()
    await transcode.segment("0")
    transcode._launch([])
    for n in range(MAX_AHEAD + 2):
        (transcode.dir / f"{n}.ts").touch()
    await streams.check()
    assert not transcode.runner.alive

    await transcode.segment("50")
    assert min(int(p.stem) for p in transcode.dir.glob("*.ts")) == 50 - KEEP_BEHIND
    await streams.shutdown()


@pytest.mark.anyio
async def test_only_recordings_can_be_opened_as_recordings(streams):
    for path in ("/server/info", "/recordings/series/episodes/7/../../x", "/recordings/a/b/1\n"):
        with pytest.raises(ValueError, match="Not a recording"):
            await streams.open_recording(DEVICE, path, 60, "standard")
    assert streams.calls == []
