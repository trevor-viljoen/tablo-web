"""Streams: which viewers watch what, and the FFmpeg processes that serve them.

A viewer (one player, or one Plex/Jellyfin connection) reads from a source (one
stream opened on the Tablo). Viewers of the same channel share a source, so they
use one tuner, and share a transcode if they also want the same quality.
"""

import asyncio
import logging
import math
import re
import shutil
import subprocess
import time
import uuid
from collections import defaultdict
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import urlparse

import httpx
from tablo_api import TabloClient
from tablo_api.models import TabloDevice, TabloStream

log = logging.getLogger(__name__)

TRANSCODE_DIR = Path("/tmp/tablo_transcode")
MAX_TRANSCODES = 4

# A viewer that hasn't been heard from for this long is dropped. Players check in
# every minute while open, even when paused.
VIEWER_IDLE_TIMEOUT = 600
CHECK_INTERVAL = 10

# FFmpeg exits when it loses the Tablo for more than a moment. These are the
# waits before each restart; running this long starts the count again.
FFMPEG_RESTART_DELAYS = (1, 2, 4, 8, 16)
FFMPEG_HEALTHY_AFTER = 30

SEGMENT_SECONDS = 6
# Recordings: how far FFmpeg may work ahead of the viewer, and how much is kept
# behind them, in segments. Together they bound CPU and disk use.
MAX_AHEAD = 100
KEEP_BEHIND = 20
# Wait for FFmpeg to reach a segment this close; for anything further, jump there
JUMP_BEYOND = 5
SEGMENT_TIMEOUT = 18

RECORDING_PATH = re.compile(r"/recordings/[a-z]+/[a-z]+/\d+")

# Tallest picture (None keeps the original), quality factor (lower is better), peak kbit/s
QUALITIES: dict[str, tuple[int | None, int, int]] = {
    "low": (480, 28, 1000),
    "standard": (None, 28, 2000),
    "high": (None, 21, 8000),
}

FFMPEG_LOG = "ffmpeg.log"
FFMPEG_INPUT = ["ffmpeg", "-y", "-protocol_whitelist", "file,http,https,tcp,tls,crypto"]

SendToDevice = Callable[[TabloDevice, str, str], Awaitable[httpx.Response]]


class TabloUnavailable(Exception):
    """The Tablo or its online service failed. The message is safe to show."""


def describe_error(e: Exception) -> str:
    """Summarize an error without its URL, which can contain a private token."""
    if isinstance(e, TabloUnavailable):
        return str(e)
    # Both httpx and requests keep the reply here
    status = getattr(getattr(e, "response", None), "status_code", None)
    if not status:
        return type(e).__name__
    reason = tablo_reason(e)
    return f"HTTP {status}, {reason}" if reason else f"HTTP {status}"


def tablo_reason(e: Exception) -> str | None:
    """The code a Tablo gives for refusing a request, such as no_signal_lock."""
    try:
        reason = e.response.json()["error"]["details"]
    except (AttributeError, KeyError, TypeError, ValueError, httpx.StreamError):
        return None
    # Only a plain code: other text could hold something private
    return reason if isinstance(reason, str) and re.fullmatch(r"[a-z_]{1,40}", reason) else None


def channel_number(identifier: str) -> str:
    """"channel 4.1" for S12345_004_01. Logs end up in public bug reports, and
    the rest of the identifier says which station it is."""
    found = re.fullmatch(r"\w+_(\d{1,4})_(\d{1,4})", identifier, re.ASCII)
    return f"channel {int(found[1])}.{int(found[2])}" if found else "a streaming channel"


def encode_args(quality: str) -> list[str]:
    height, crf, kbps = QUALITIES[quality]
    # Broadcasts are often 1080i, which browsers can't show without deinterlacing
    filters = "yadif"
    if height:
        filters += f",scale=-2:'min({height},ih)'"
    return [
        "-vf", filters,
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", str(crf),
        "-maxrate", f"{kbps}k", "-bufsize", f"{kbps * 2}k",
        "-pix_fmt", "yuv420p",
        "-force_key_frames", f"expr:gte(t,n_forced*{SEGMENT_SECONDS})",
        "-c:a", "aac", "-b:a", "128k", "-ac", "2",
    ]


class Runner:
    """An FFmpeg process that can be restarted, a limited number of times.

    Its output goes to files in ``directory``, or to a pipe if there is none.
    """

    def __init__(self, cmd: list[str], directory: Path | None = None) -> None:
        self.cmd = cmd
        self.directory = directory
        self.proc: subprocess.Popen | None = None
        self.stopped = False
        self._launched_at = 0.0
        self._restarts = 0

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def launch(self) -> None:
        if self.directory:
            # Opened for every launch, as a restart needs a handle of its own
            with open(self.directory / FFMPEG_LOG, "a") as log_file:
                self.proc = subprocess.Popen(
                    self.cmd, cwd=self.directory, stdout=log_file, stderr=subprocess.STDOUT
                )
        else:
            self.proc = subprocess.Popen(
                self.cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            )
        self._launched_at = time.monotonic()

    async def restart(self) -> bool:
        """Relaunch after an exit. Returns False if it should stay stopped."""
        if self.stopped:
            return False
        if time.monotonic() - self._launched_at > FFMPEG_HEALTHY_AFTER:
            self._restarts = 0
        if self._restarts >= len(FFMPEG_RESTART_DELAYS):
            log.error("FFmpeg keeps exiting; giving up on this stream")
            return False
        delay = FFMPEG_RESTART_DELAYS[self._restarts]
        self._restarts += 1
        log.warning("FFmpeg exited (code %s); restarting in %ss", self.proc.poll(), delay)
        await asyncio.sleep(delay)
        # The viewer may have left in the meantime
        if self.stopped:
            return False
        self.launch()
        return True

    async def stop(self) -> None:
        self.stopped = True
        if self.proc:
            await asyncio.to_thread(self._kill, self.proc)

    @staticmethod
    def _kill(proc: subprocess.Popen) -> None:
        proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            log.warning("FFmpeg process %s did not exit after being killed", proc.pid)


class Source:
    """One stream opened on the Tablo. A live one occupies a tuner."""

    def __init__(self, stream: TabloStream, device: TabloDevice, channel: str | None = None):
        self.stream = stream
        # Kept here so the stream can still be released after switching Tablos
        self.device = device
        # Set for live channels, which viewers can share
        self.channel = channel
        # Taken from the playlist, because segments may use a different port
        parsed = urlparse(stream.playlist_url)
        self.base_url = f"{parsed.scheme}://{parsed.netloc}"
        self.renewed_at = time.monotonic()
        self.failed_renewals = 0

    @property
    def renewal_due(self) -> bool:
        interval = self.stream.keepalive or 0
        if not self.stream.token or interval <= 0:
            return False
        # Halfway through leaves time to retry before the Tablo gives up on it.
        # Retries wait longer each time, as some Tablos may never accept this.
        wait = interval / 2
        for attempt in range(self.failed_renewals):
            wait += min(CHECK_INTERVAL * 2**attempt, interval)
        return time.monotonic() - self.renewed_at >= wait


class Transcode:
    """A source converted to video that browsers can play."""

    def __init__(self, source: Source, quality: str) -> None:
        self.source = source
        self.quality = quality
        self.dir = TRANSCODE_DIR / uuid.uuid4().hex
        self.dir.mkdir(parents=True)
        self.log_file = self.dir / FFMPEG_LOG
        self.runner: Runner | None = None

    def _launch(self, cmd: list[str]) -> None:
        self.runner = Runner(cmd, self.dir)
        self.runner.launch()

    async def playlist(self) -> str | None:
        raise NotImplementedError

    async def segment(self, number: str) -> Path | None:
        raise NotImplementedError

    async def stop(self) -> None:
        if self.runner:
            await self.runner.stop()
        await asyncio.to_thread(shutil.rmtree, self.dir, ignore_errors=True)


class LiveTranscode(Transcode):
    """Follows a live channel, keeping only the last few segments."""

    def __init__(self, source: Source, quality: str) -> None:
        super().__init__(source, quality)
        self.supervisor: asyncio.Task | None = None

    def start(self, on_failure: Callable[[], None]) -> None:
        self._launch([
            *FFMPEG_INPUT, "-i", self.source.stream.playlist_url,
            *encode_args(self.quality),
            "-f", "hls",
            "-hls_time", str(SEGMENT_SECONDS),
            "-hls_list_size", "6",
            "-hls_segment_filename", "%03d.ts",
            # Keep one continuous playlist if FFmpeg has to be restarted
            "-hls_flags", "delete_segments+independent_segments+append_list+omit_endlist",
            "playlist.m3u8",
        ])
        self.supervisor = asyncio.create_task(self._supervise(on_failure))

    async def _supervise(self, on_failure: Callable[[], None]) -> None:
        try:
            while self.runner.alive or await self.runner.restart():
                await asyncio.sleep(1)
        except OSError as e:
            log.error("Could not restart FFmpeg (%s)", type(e).__name__)
        if not self.runner.stopped:
            on_failure()

    async def playlist(self) -> str | None:
        path = self.dir / "playlist.m3u8"
        # FFmpeg needs a few seconds to produce the first segment
        for _ in range(20):
            if path.exists():
                return self._without_leading_break(path.read_text())
            await asyncio.sleep(0.5)
        return None

    @staticmethod
    def _without_leading_break(playlist: str) -> str:
        """Drop a discontinuity marker that comes before the first segment.

        FFmpeg's append_list writes one even for a new stream, and iPhones and
        iPads then stop after that segment. Markers further down are real: they
        show where FFmpeg was restarted.
        """
        head, segment, rest = playlist.partition("#EXTINF")
        return head.replace("#EXT-X-DISCONTINUITY\n", "") + segment + rest

    async def segment(self, number: str) -> Path | None:
        path = self.dir / f"{number}.ts"
        return path if path.exists() else None


class RecordingTranscode(Transcode):
    """A recording, converted around wherever the viewer is.

    The playlist lists the whole recording from the start, so players show its
    full length and can seek anywhere. Segments are made when they are asked for.
    """

    def __init__(self, source: Source, quality: str, duration: float) -> None:
        super().__init__(source, quality)
        self.duration = duration
        self.count = math.ceil(duration / SEGMENT_SECONDS)
        self._first = 0  # where the current FFmpeg run began
        self._wanted = 0  # the segment asked for last
        self._lock = asyncio.Lock()

    async def playlist(self) -> str | None:
        lines = [
            "#EXTM3U",
            "#EXT-X-VERSION:6",
            f"#EXT-X-TARGETDURATION:{SEGMENT_SECONDS + 1}",
            "#EXT-X-PLAYLIST-TYPE:VOD",
            "#EXT-X-INDEPENDENT-SEGMENTS",
        ]
        for n in range(self.count):
            length = min(SEGMENT_SECONDS, self.duration - n * SEGMENT_SECONDS)
            lines += [f"#EXTINF:{length:.3f},", f"{n}.ts"]
        return "\n".join([*lines, "#EXT-X-ENDLIST", ""])

    def _path(self, n: int) -> Path:
        return self.dir / f"{n}.ts"

    def _newest(self) -> int:
        """The last segment finished by the current FFmpeg run."""
        done = [int(p.stem) for p in self.dir.glob("*.ts")]
        return max((n for n in done if n >= self._first), default=self._first - 1)

    async def segment(self, number: str) -> Path | None:
        n = int(number)
        if n >= self.count:
            return None
        self._wanted = n
        async with self._lock:
            if not self._path(n).exists() and not self._coming_up(n):
                await self._start_at(n)
        self._prune(n)

        runner = self.runner
        deadline = time.monotonic() + SEGMENT_TIMEOUT
        while not self._path(n).exists():
            # A newer request may have moved FFmpeg elsewhere
            moved = runner is not self.runner
            if moved or not runner.alive or time.monotonic() > deadline:
                break
            await asyncio.sleep(0.1)
        return self._path(n) if self._path(n).exists() else None

    def _coming_up(self, n: int) -> bool:
        running = self.runner is not None and self.runner.alive
        return running and self._first <= n <= self._newest() + JUMP_BEYOND

    async def _start_at(self, n: int) -> None:
        if self.runner:
            await self.runner.stop()
        self._first = n
        offset = str(n * SEGMENT_SECONDS)
        self._launch([
            *FFMPEG_INPUT, "-ss", offset, "-i", self.source.stream.playlist_url,
            *encode_args(self.quality),
            # Give segments their place in the recording, whichever run made them
            "-output_ts_offset", offset, "-muxdelay", "0", "-muxpreload", "0",
            "-f", "hls",
            "-hls_time", str(SEGMENT_SECONDS),
            "-hls_list_size", "2",
            "-start_number", str(n),
            "-hls_segment_filename", "%d.ts",
            # A segment only gets its final name once it is complete
            "-hls_flags", "independent_segments+temp_file",
            "ffmpeg.m3u8",
        ])

    def _prune(self, n: int) -> None:
        for path in self.dir.glob("*.ts"):
            if int(path.stem) < n - KEEP_BEHIND:
                path.unlink(missing_ok=True)

    async def pause_if_far_ahead(self) -> None:
        """Stop FFmpeg when it has done enough; asking for more starts it again."""
        async with self._lock:
            if self.runner and self.runner.alive and self._newest() > self._wanted + MAX_AHEAD:
                await self.runner.stop()


class Viewer:
    def __init__(self, source: Source) -> None:
        self.source = source
        self.transcode: Transcode | None = None
        # The FFmpeg process behind a Plex/Jellyfin connection
        self.runner: Runner | None = None
        self.last_seen = time.monotonic()

    def touch(self) -> None:
        self.last_seen = time.monotonic()


class StreamManager:
    def __init__(self, send: SendToDevice) -> None:
        self._send = send
        self.viewers: dict[str, Viewer] = {}
        self._opening: defaultdict[tuple[str, str], asyncio.Lock] = defaultdict(asyncio.Lock)
        self._closing: set[asyncio.Task] = set()

    # -- opening -----------------------------------------------------------

    async def open_channel(self, device: TabloDevice, identifier: str) -> tuple[str, Viewer]:
        # Plex asks for the same channel several times at once; the lock makes
        # the later requests wait and then share the first one's tuner
        async with self._opening[device.sid, identifier]:
            source = next(
                (
                    v.source for v in self.viewers.values()
                    if v.source.channel == identifier and v.source.device.sid == device.sid
                ),
                None,
            )
            if source is None:
                try:
                    stream = await asyncio.to_thread(TabloClient(device).watch, identifier)
                except Exception as e:
                    log.warning("Could not open %s (%s)", channel_number(identifier), describe_error(e))
                    if tablo_reason(e) == "no_signal_lock":
                        raise TabloUnavailable("No signal on this channel") from None
                    raise
                source = Source(stream, device, channel=identifier)
            return self._add_viewer(source)

    async def open_recording(
        self, device: TabloDevice, path: str, duration: float, quality: str
    ) -> tuple[str, Viewer]:
        if not RECORDING_PATH.fullmatch(path):
            raise ValueError("Not a recording")
        data = (await self._send(device, "POST", f"{path}/watch")).json()
        stream = TabloStream(
            channel_identifier=path,
            playlist_url=data["playlist_url"],
            token=data.get("token"),
            keepalive=data.get("keepalive"),
        )
        viewer_id, viewer = self._add_viewer(Source(stream, device))
        await self._make_room()
        viewer.transcode = RecordingTranscode(viewer.source, quality, duration)
        return viewer_id, viewer

    def _add_viewer(self, source: Source) -> tuple[str, Viewer]:
        viewer_id, viewer = uuid.uuid4().hex, Viewer(source)
        self.viewers[viewer_id] = viewer
        return viewer_id, viewer

    async def transcode_live(self, viewer: Viewer, quality: str) -> None:
        def shared() -> Transcode | None:
            return next(
                (
                    t for t in self._transcodes()
                    if t.source is viewer.source and t.quality == quality
                ),
                None,
            )

        if not shared():
            await self._make_room()
        # Looked up again, as another viewer may have started one meanwhile
        transcode = shared()
        if transcode is None:
            transcode = LiveTranscode(viewer.source, quality)
            viewer.transcode = transcode
            # Without its viewers, players get an error instead of a frozen picture
            transcode.start(on_failure=lambda: self._drop_transcode(transcode))
        viewer.transcode = transcode

    def _transcodes(self) -> list[Transcode]:
        return list({id(v.transcode): v.transcode for v in self.viewers.values() if v.transcode}.values())

    async def _make_room(self) -> None:
        """At the limit, stop whichever transcode has gone longest without a viewer."""
        transcodes = self._transcodes()
        if len(transcodes) < MAX_TRANSCODES:
            return
        stalest = min(
            transcodes,
            key=lambda t: max(v.last_seen for v in self.viewers.values() if v.transcode is t),
        )
        await asyncio.shield(asyncio.gather(*self._drop_transcode(stalest)))

    def _drop_transcode(self, transcode: Transcode) -> list[asyncio.Task]:
        ids = [k for k, v in self.viewers.items() if v.transcode is transcode]
        return [task for k in ids if (task := self.close(k))]

    # -- closing -----------------------------------------------------------

    def get(self, viewer_id: str) -> Viewer | None:
        return self.viewers.get(viewer_id)

    def close(self, viewer_id: str) -> asyncio.Task | None:
        """Remove a viewer. Await the returned task to know its tuner is free.

        The work runs in its own task so it still finishes when the caller is a
        request that is being cancelled because the viewer disconnected.
        """
        viewer = self.viewers.pop(viewer_id, None)
        if viewer is None:
            return None
        others = list(self.viewers.values())
        task = asyncio.get_running_loop().create_task(self._clean_up(
            viewer,
            stop_transcode=not any(v.transcode is viewer.transcode for v in others),
            release=not any(v.source is viewer.source for v in others),
        ))
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)
        return task

    def close_all(self) -> None:
        for viewer_id in list(self.viewers):
            self.close(viewer_id)

    async def _clean_up(self, viewer: Viewer, stop_transcode: bool, release: bool) -> None:
        if viewer.runner:
            await viewer.runner.stop()
        if viewer.transcode and stop_transcode:
            await viewer.transcode.stop()
        source = viewer.source
        if release and source.stream.token:
            try:
                await self._send(source.device, "DELETE", f"/player/sessions/{source.stream.token}")
            except (httpx.HTTPError, httpx.InvalidURL) as e:
                log.warning("Could not release a stream on the Tablo (%s)", describe_error(e))

    # -- upkeep ------------------------------------------------------------

    async def _renew(self, source: Source) -> None:
        try:
            await self._send(source.device, "POST", f"/player/sessions/{source.stream.token}/keepalive")
            source.renewed_at = time.monotonic()
            source.failed_renewals = 0
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            source.failed_renewals += 1
            # Once is enough: repeats would push everything else out of the log
            if source.failed_renewals == 1:
                log.warning("Could not renew a stream on the Tablo (%s)", describe_error(e))

    async def check(self) -> None:
        """Drop viewers who left, renew what is being watched, pause idle work."""
        for viewer_id, viewer in list(self.viewers.items()):
            if time.monotonic() - viewer.last_seen > VIEWER_IDLE_TIMEOUT:
                log.info("Stopping a stream nobody is watching")
                self.close(viewer_id)
        sources = {id(v.source): v.source for v in self.viewers.values()}.values()
        recordings = [t for t in self._transcodes() if isinstance(t, RecordingTranscode)]
        await asyncio.gather(
            *(self._renew(s) for s in sources if s.renewal_due),
            *(t.pause_if_far_ahead() for t in recordings),
        )

    async def run(self) -> None:
        while True:
            await asyncio.sleep(CHECK_INTERVAL)
            try:
                await self.check()
            except Exception as e:  # noqa: BLE001 - one failure must not end the cleanup
                # No traceback, because its last line can contain a private token
                log.error("Stream check failed (%s)", describe_error(e))

    async def shutdown(self) -> None:
        """Hand every tuner back before the process exits."""
        self.close_all()
        if self._closing:
            await asyncio.wait(self._closing, timeout=5)
