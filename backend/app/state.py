"""Global in-process state — auth, active device, live stream sessions."""

import asyncio
import json
import logging
import re
import shutil
import subprocess
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

import httpx
import requests
from tablo_api import TabloAuth, TabloClient
from tablo_api.auth import TabloAuthError
from tablo_api.models import TabloChannel, TabloDevice, TabloStream

CONFIG_PATH = Path("/data/config.json")

log = logging.getLogger(__name__)

# Reading something from data that isn't shaped as expected
BAD_DATA = (AttributeError, KeyError, TypeError, ValueError)
# A request to the Tablo or its cloud failing: network, HTTP status, an answer
# that isn't JSON (ValueError), or no Tablo selected (RuntimeError)
REQUEST_ERRORS = (httpx.HTTPError, httpx.InvalidURL, ValueError, RuntimeError)

# A stream nobody has read from for this long is stopped. It is generous because
# a paused player may stop asking for video without having gone away.
STREAM_IDLE_TIMEOUT = 600
STREAM_CHECK_INTERVAL = 10

# FFmpeg exits when it loses the Tablo for more than a moment. These are the
# waits before each restart; running this long starts the count again.
FFMPEG_RESTART_DELAYS = (1, 2, 4, 8, 16)
FFMPEG_HEALTHY_AFTER = 30

# Tablo serves images over an unauthenticated port that 302-redirects to the
# backing JPEG; the signed API lives on a different port (local_url).
TABLO_IMAGE_PORT = 8887

# More failed lookups than this and a guide is shown but not kept.
MAX_GUIDE_LOSS = 0.1


class StreamSession:
    """A live stream opened on the Tablo, plus the FFmpeg process reading it."""

    def __init__(self, stream: TabloStream, base_url: str, device: TabloDevice) -> None:
        self.stream = stream
        # base URL of the Tablo device (e.g. http://10.0.0.5:8885)
        self.base_url = base_url
        # Kept here so the stream can still be released after switching Tablos
        self.device = device
        self.proc: subprocess.Popen | None = None
        self.supervisor: asyncio.Task | None = None
        self._launched_at = 0.0
        self._restarts = 0
        self.work_dir: Path | None = None
        self.last_used = self.renewed_at = time.monotonic()
        self.failed_renewals = 0

    def touch(self) -> None:
        """Record that a viewer is still reading this stream."""
        self.last_used = time.monotonic()

    def launch(self, cmd: list[str], **popen_args) -> None:
        """Start FFmpeg for this stream, replacing one that has exited."""
        self.proc = subprocess.Popen(cmd, **popen_args)
        self._launched_at = time.monotonic()

    def next_restart_delay(self) -> float | None:
        """How long to wait before restarting FFmpeg, or None to give up."""
        if time.monotonic() - self._launched_at > FFMPEG_HEALTHY_AFTER:
            self._restarts = 0
        if self._restarts >= len(FFMPEG_RESTART_DELAYS):
            return None
        self._restarts += 1
        return FFMPEG_RESTART_DELAYS[self._restarts - 1]

    @property
    def renewal_due(self) -> bool:
        interval = self.stream.keepalive or 0
        if not self.stream.token or interval <= 0:
            return False
        # Halfway through leaves time to retry before the Tablo gives up on it.
        # Retries wait longer each time, as some Tablos may never accept this.
        wait = interval / 2
        for attempt in range(self.failed_renewals):
            wait += min(STREAM_CHECK_INTERVAL * 2**attempt, interval)
        return time.monotonic() - self.renewed_at >= wait


def _stop_process(proc: subprocess.Popen) -> None:
    proc.kill()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        log.warning("FFmpeg process %s did not exit after being killed", proc.pid)


def describe_error(e: Exception) -> str:
    """Summarise an error without its URL, which can contain a stream token."""
    if isinstance(e, httpx.HTTPStatusError):
        return f"HTTP {e.response.status_code}"
    return type(e).__name__


def _is_on_now(start: str | None, duration: int | None, now: datetime) -> bool:
    if not start:
        return False
    try:
        begins = datetime.fromisoformat(start)
        return begins <= now < begins + timedelta(seconds=duration or 0)
    except (TypeError, ValueError):
        return False


def _login_status(e: Exception) -> int | None:
    """The HTTP status behind a failed sign-in, if there was one."""
    if isinstance(e, TabloAuthError):
        # tablo-api only gives it in the message: "Login failed (401): ..."
        found = re.match(r"Login failed \((\d{3})\)", str(e))
        return int(found[1]) if found else None
    return getattr(getattr(e, "response", None), "status_code", None)


def _local_airing(a: dict) -> dict:
    """Convert an airing from the Tablo into the shape the guide and EPG use."""
    ad = a["airing_details"]
    episode = a.get("episode") or {}
    event = a.get("event") or {}
    movie = a.get("movie_airing") or {}

    # The Tablo doesn't label over-the-air programmes, but the parent object
    # says what they are. These names match the ones the cloud guide uses.
    if a.get("movie_path"):
        kind = "movieAiring"
    elif a.get("sport_path"):
        kind = "sportEvent"
    else:
        kind = ad.get("event_type")

    return {
        "title": ad.get("show_title"),
        "description": (
            episode.get("description")
            or event.get("description")
            or movie.get("description")
            or (a.get("series") or {}).get("description")
        ),
        "start": ad.get("datetime"),
        "duration": ad.get("duration"),
        "genres": ad.get("genres") or [],
        "kind": kind,
        "subtitle": episode.get("title") or event.get("title"),
        "season": episode.get("season_number"),
        "episode": episode.get("number"),
        "program_id": (episode or event or movie).get("tms_id"),
        "first_aired": episode.get("orig_air_date"),
        "release_year": movie.get("release_year"),
        # Parent series/movie object path; the EPG resolves artwork from
        # it lazily (image_ids live on that object, not on the airing).
        "art_path": a.get("series_path") or a.get("movie_path"),
    }


class AppState:
    def __init__(self) -> None:
        self.auth: TabloAuth | None = None
        self.email: str | None = None
        self.devices: list[TabloDevice] = []
        self.active_device: TabloDevice | None = None
        self._channels: list[TabloChannel] | None = None
        self.streams: dict[str, StreamSession] = {}  # session_id → session
        self._teardowns: set[asyncio.Task] = set()
        self._http = httpx.AsyncClient(timeout=30)
        # Grid enrichment cache — avoids re-fetching 800 airing details on every guide load
        self._grid_cache: tuple | None = None
        self._grid_cache_time: float = 0.0
        self._grid_cache_lock = asyncio.Lock()

    _GRID_CACHE_TTL = 600  # seconds — 10 minutes

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def _read_config(self) -> dict:
        try:
            cfg = json.loads(CONFIG_PATH.read_text())
        except (OSError, ValueError):
            return {}
        return cfg if isinstance(cfg, dict) else {}

    def save_config(self, email: str, password: str) -> None:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        cfg = {"email": email, "password": password}
        if self.active_device:
            cfg["sid"] = self.active_device.sid
        CONFIG_PATH.touch(mode=0o600, exist_ok=True)
        CONFIG_PATH.chmod(0o600)
        CONFIG_PATH.write_text(json.dumps(cfg))

    def clear_config(self) -> None:
        self.stop_all_sessions()
        if CONFIG_PATH.exists():
            CONFIG_PATH.unlink()
        self.auth = None
        self.email = None
        self.devices = []
        self.active_device = None
        self._channels = None

    # ------------------------------------------------------------------
    # Auth / discovery
    # ------------------------------------------------------------------

    async def login(self, email: str, password: str) -> list[TabloDevice]:
        auth = TabloAuth(email, password)
        devices = await _run_sync(auth.discover)
        self.auth = auth
        self.email = email
        self.devices = devices
        # Reopen the Tablo used last time, or the first one found
        saved_sid = self._read_config().get("sid")
        self.active_device = next(
            (d for d in devices if d.sid == saved_sid), devices[0] if devices else None
        )
        self._channels = None
        self._grid_cache = None
        self.save_config(email, password)
        return devices

    async def restore_login(self) -> bool:
        """Sign in with the saved account. Returns False if it is worth retrying."""
        cfg = self._read_config()
        email, password = cfg.get("email"), cfg.get("password")
        if not email or not password:
            return True
        try:
            await self.login(email, password)
        except (requests.RequestException, TabloAuthError, OSError, *BAD_DATA) as e:
            status = _login_status(e)
            rejected = status is not None and 400 <= status < 500 and status != 429
            log.error(
                "Could not sign in with the saved account (%s)%s",
                f"HTTP {status}" if status else type(e).__name__,
                "; sign in again from the web page" if rejected else "",
            )
            return rejected
        log.info("Signed in with the saved account; %d Tablo(s) found", len(self.devices))
        return True

    async def select_device(self, sid: str) -> TabloDevice:
        dev = next((d for d in self.devices if d.sid == sid), None)
        if dev is None:
            raise ValueError(f"Device {sid} not found")
        self.active_device = dev
        self._channels = None
        self._grid_cache = None
        cfg = self._read_config()
        if cfg.get("email") and cfg.get("password"):
            self.save_config(cfg["email"], cfg["password"])
        return dev

    # ------------------------------------------------------------------
    # Channels
    # ------------------------------------------------------------------

    async def channels(self, refresh: bool = False, include_ott: bool = True) -> list[TabloChannel]:
        """Get channels from Tablo (OTA + OTT)."""
        if self.active_device is None:
            raise RuntimeError("No active device")

        if self._channels is None or refresh:
            client = TabloClient(self.active_device)

            # Ultra-safe wrapper
            def fetch_channels():
                try:
                    return client.channels(include_ott=include_ott)
                except Exception as e:
                    print(f"Error calling client.channels: {e}")
                    raise

            self._channels = await _run_sync(fetch_channels)

        return self._channels


    # ------------------------------------------------------------------
    # Streaming
    # ------------------------------------------------------------------

    async def start_stream(self, identifier: str) -> tuple[str, StreamSession]:
        if self.active_device is None:
            raise RuntimeError("No active device")
        device = self.active_device
        stream = await _run_sync(TabloClient(device).watch, identifier)
        session_id = uuid.uuid4().hex

        # Deriving base_url from the playlist_url ensures we use the correct port
        # for segments and nested playlists (e.g. port 80 vs 8887).
        parsed = urlparse(stream.playlist_url)
        sess = StreamSession(stream, f"{parsed.scheme}://{parsed.netloc}", device)
        self.streams[session_id] = sess
        return session_id, sess

    def get_session(self, session_id: str) -> StreamSession | None:
        return self.streams.get(session_id)

    def stop_session(self, session_id: str) -> asyncio.Task | None:
        """Stop a stream. Await the returned task to know its tuner is free.

        The work runs in its own task so it still finishes when the caller is a
        request that is being cancelled because the viewer disconnected.
        """
        sess = self.streams.pop(session_id, None)
        if sess is None:
            return None
        task = asyncio.get_running_loop().create_task(self._teardown(sess))
        self._teardowns.add(task)
        task.add_done_callback(self._teardowns.discard)
        return task

    def stop_all_sessions(self) -> None:
        for session_id in list(self.streams):
            self.stop_session(session_id)

    async def wait_to_restart(self, session_id: str, sess: StreamSession) -> bool:
        """Wait after FFmpeg exited. Returns False if it should stay stopped."""
        if self.streams.get(session_id) is not sess:
            return False
        delay = sess.next_restart_delay()
        if delay is None:
            log.error("FFmpeg keeps exiting; giving up on this stream")
            return False
        log.warning("FFmpeg exited (code %s); restarting in %ss", sess.proc.poll(), delay)
        await asyncio.sleep(delay)
        # The viewer may have left in the meantime
        return self.streams.get(session_id) is sess

    async def _teardown(self, sess: StreamSession) -> None:
        if sess.proc:
            await asyncio.to_thread(_stop_process, sess.proc)
        if sess.work_dir:
            await asyncio.to_thread(shutil.rmtree, sess.work_dir, ignore_errors=True)
        if sess.stream.token:
            try:
                await self._send_to_device(
                    sess.device, "DELETE", f"/player/sessions/{sess.stream.token}"
                )
            except REQUEST_ERRORS as e:
                log.warning("Could not release a stream on the Tablo (%s)", describe_error(e))

    async def _renew(self, sess: StreamSession) -> None:
        try:
            await self._send_to_device(
                sess.device, "POST", f"/player/sessions/{sess.stream.token}/keepalive"
            )
            sess.renewed_at = time.monotonic()
            sess.failed_renewals = 0
        except REQUEST_ERRORS as e:
            sess.failed_renewals += 1
            # Once is enough: repeats would push everything else out of the log
            if sess.failed_renewals == 1:
                log.warning("Could not renew a stream on the Tablo (%s)", describe_error(e))

    async def check_streams(self) -> None:
        """Renew the streams being watched and stop the abandoned ones."""
        due = []
        for session_id, sess in list(self.streams.items()):
            if time.monotonic() - sess.last_used > STREAM_IDLE_TIMEOUT:
                log.info("Stopping a stream nobody is watching")
                self.stop_session(session_id)
            elif sess.renewal_due:
                due.append(self._renew(sess))
        await asyncio.gather(*due)

    async def watch_streams(self) -> None:
        while True:
            await asyncio.sleep(STREAM_CHECK_INTERVAL)
            try:
                await self.check_streams()
            except Exception:
                log.exception("Stream check failed")

    async def shutdown(self) -> None:
        """Hand every tuner back before the process exits."""
        self.stop_all_sessions()
        if self._teardowns:
            await asyncio.wait(self._teardowns, timeout=5)
        await self._http.aclose()

    async def request_device(self, method: str, path: str, body: str = "") -> dict:
        """Make an authenticated request to the active local Tablo device."""
        if self.active_device is None:
            raise RuntimeError("No active device")
        resp = await self._send_to_device(self.active_device, method, path, body)
        return resp.json()

    async def _send_to_device(
        self, device: TabloDevice, method: str, path: str, body: str = ""
    ) -> httpx.Response:
        auth_header, date_header = TabloAuth.make_device_auth(method, path, body)
        resp = await self._http.request(
            method,
            device.local_url.rstrip("/") + path,
            content=body.encode() if body else None,
            headers={
                "Authorization": auth_header,
                "Date": date_header,
                "User-Agent": "Tablo-FAST/1.7.0 (Mobile; iPhone; iOS 18.4)",
            },
        )
        resp.raise_for_status()
        return resp

    async def fetch_image(self, image_id: int) -> tuple[bytes, str]:
        """Fetch an image from the active Tablo. Returns (content, media type)."""
        if self.active_device is None:
            raise RuntimeError("No active device")
        host = urlparse(self.active_device.local_url).hostname
        resp = await self._http.get(
            f"http://{host}:{TABLO_IMAGE_PORT}/images/{image_id}", follow_redirects=True
        )
        resp.raise_for_status()
        media_type = resp.headers.get("content-type", "")
        if not media_type.startswith("image/"):
            raise ValueError("Not an image")
        return resp.content, media_type

    async def _get_or_none(self, sem: asyncio.Semaphore, path: str) -> dict | None:
        """Look up one of many objects, where missing a few is acceptable."""
        async with sem:
            try:
                return await self.request_device("GET", path)
            except REQUEST_ERRORS:
                return None

    def _cloud_headers(self) -> tuple[str, dict]:
        """Return (cloud_base_url, auth_headers) for the active device."""
        dev = self.active_device
        return "https://lighthousetv.ewscloud.com", {
            "Authorization": f"Bearer {dev.account_token}",
            "Lighthouse": dev.lighthouse_token,
            "User-Agent": "Tablo-FAST/2.0.0 (Mobile; iPhone; iOS 16.6)",
        }

    async def _fetch_cloud_channels(self) -> tuple[dict, list[str]]:
        """Fetch OTT channel list from the cloud API (single request, fast).

        Returns (logo_map, identifiers). Raises one of REQUEST_ERRORS on failure.
        """
        if self.active_device is None:
            return {}, []
        host, headers = self._cloud_headers()
        try:
            resp = await self._http.get(
                f"{host}/api/v2/account/{self.active_device.lighthouse_token}/guide/channels/",
                headers=headers,
                timeout=15,
            )
            resp.raise_for_status()
            channels = resp.json()
        except REQUEST_ERRORS as e:
            log.warning("Could not load streaming channels (%s)", describe_error(e))
            raise

        logo_map: dict = {}
        identifiers: list[str] = []
        for ch in channels:
            identifier = ch.get("identifier")
            if not identifier:
                continue
            identifiers.append(identifier)
            logos = ch.get("logos") or []
            logo = next((lg["url"] for lg in logos if lg.get("kind") == "originalLarge"), None)
            if not logo:
                logo = next((lg["url"] for lg in logos if lg.get("kind") == "lightLarge"), None)
            if not logo:
                logo = next((lg.get("url") for lg in logos if lg.get("url")), None)
            if logo:
                logo_map[identifier] = logo

        return logo_map, identifiers

    async def _fetch_cloud_airings(self, identifiers: list[str]) -> tuple[dict, bool]:
        """Fetch current airing for each OTT channel identifier (parallel, semaphore-limited).

        Returns (airing_map keyed by identifier, complete).
        """
        if self.active_device is None or not identifiers:
            return {}, True
        host, headers = self._cloud_headers()
        token = self.active_device.lighthouse_token
        sem = asyncio.Semaphore(20)

        lost = 0

        async def fetch_one(ident: str):
            nonlocal lost
            async with sem:
                try:
                    r = await self._http.get(
                        f"{host}/api/v2/account/{token}/guide/channels/{ident}/airings/",
                        headers=headers,
                        timeout=10,
                    )
                    if r.status_code == 429 or r.status_code >= 500:
                        lost += 1
                    elif r.status_code == 200:
                        items = r.json()
                        if isinstance(items, list) and items:
                            a = items[0]
                            return ident, {
                                "title": a.get("title") or a.get("show", {}).get("title"),
                                "description": a.get("description"),
                                "start": a.get("datetime"),
                                "duration": a.get("duration"),
                                "genres": a.get("genres") or [],
                                "kind": a.get("kind"),
                            }
                except (*REQUEST_ERRORS, *BAD_DATA) as e:
                    lost += 1
                    log.debug("Skipped a streaming channel (%s)", describe_error(e))
                return ident, None

        results = await asyncio.gather(*[fetch_one(i) for i in identifiers])
        airing_map = {ident: data for ident, data in results if data is not None}
        return airing_map, lost <= len(identifiers) * MAX_GUIDE_LOSS

    async def _fetch_cloud_data(self) -> tuple[dict, dict, bool]:
        """Fetch OTT channel logos and current airings from the Tablo cloud API.

        Returns (logo_map, airing_map, complete), the maps keyed by channel identifier.
        """
        logo_map, identifiers = await self._fetch_cloud_channels()
        airing_map, complete = await self._fetch_cloud_airings(identifiers)
        return logo_map, airing_map, complete

    async def _fetch_guide_enrichment(self) -> tuple[dict, dict, dict, dict]:
        """Fetch logo and airing data from local device and cloud in parallel.

        Returns (logo_map, path_to_ident, channel_airing_map, cloud_airing_map).
        channel_airing_map is keyed by local channel path (OTA only).
        cloud_airing_map is keyed by channel identifier (OTT).
        """
        path_results = await asyncio.gather(
            self.request_device("GET", "/guide/channels"),
            self.request_device("GET", "/guide/airings"),
            self._fetch_cloud_data(),
            return_exceptions=True,
        )
        detail_paths = path_results[0] if not isinstance(path_results[0], Exception) else []
        airing_paths = path_results[1] if not isinstance(path_results[1], Exception) else []
        cloud_logos: dict
        cloud_airing_map: dict
        if isinstance(path_results[2], Exception):
            cloud_logos, cloud_airing_map = {}, {}
        else:
            cloud_logos, cloud_airing_map, _ = path_results[2]

        sem = asyncio.Semaphore(30)

        detail_results, airing_results = await asyncio.gather(
            asyncio.gather(*[self._get_or_none(sem, p) for p in detail_paths[:300]]),
            asyncio.gather(*[self._get_or_none(sem, p) for p in airing_paths[:800]]),
        )

        logo_map: dict = {}
        path_to_ident: dict = {}
        for path, d in zip(detail_paths, detail_results, strict=False):
            if d and "channel" in d:
                c_info = d["channel"]
                ident = c_info.get("channel_identifier")
                path_to_ident[d.get("path", path)] = ident
                logos = c_info.get("logos", [])
                logo = next(( logo["url"] for logo in logos if logo["kind"] == "originalLarge"), None)
                if not logo:
                    logo = next(( logo["url"] for logo in logos if logo["kind"] == "lightLarge"), None)
                if ident and logo:
                    logo_map[ident] = logo

        now = datetime.now(UTC)
        channel_airing_map: dict = {}
        for a in airing_results:
            if not a or "airing_details" not in a:
                continue
            ad = a["airing_details"]
            c_path = ad.get("channel_path")
            if c_path and _is_on_now(ad.get("datetime"), ad.get("duration"), now):
                channel_airing_map[c_path] = _local_airing(a)

        # Merge cloud logos as fallback (local logos take priority)
        for ident, url in cloud_logos.items():
            if ident not in logo_map:
                logo_map[ident] = url

        return logo_map, path_to_ident, channel_airing_map, cloud_airing_map

    async def get_guide_data(self) -> list[dict]:
        """Aggregate channels with logos and current airing info."""
        if self.active_device is None:
            raise RuntimeError("No active device")

        channels = await self.channels()
        logo_map, path_to_ident, channel_airing_map, cloud_airing_map = await self._fetch_guide_enrichment()

        guide = []
        for c in channels:
            c_path = next((p for p, ident in path_to_ident.items() if ident == c.identifier), None)
            current_program = (channel_airing_map.get(c_path) if c_path else None) or cloud_airing_map.get(c.identifier)
            guide.append({
                "identifier": c.identifier,
                "call_sign": c.call_sign,
                "major": c.major,
                "minor": c.minor,
                "network": c.network,
                "kind": c.kind,
                "display_name": c.display_name,
                "logo_url": logo_map.get(c.identifier),
                "current_program": current_program,
            })

        return guide

    async def stream_guide_data(self):
        """Async generator for NDJSON guide streaming.

        Yields basic channel records immediately, then enriched records once
        logo/airing data is available. The frontend merges by identifier.
        """
        if self.active_device is None:
            raise RuntimeError("No active device")

        channels = await self.channels()

        def _stub(c, logo_url=None, current_program=None):
            return json.dumps({
                "identifier": c.identifier,
                "call_sign": c.call_sign,
                "major": c.major,
                "minor": c.minor,
                "network": c.network,
                "kind": c.kind,
                "display_name": c.display_name,
                "logo_url": logo_url,
                "current_program": current_program,
            }) + "\n"

        # Phase 1: bare stubs so the UI renders immediately on cold start.
        # Skip when cache is warm — Phase 3 will be instant and stubs would
        # briefly clobber existing logo/program data already held by the frontend.
        cache_warm = bool(
            self._grid_cache and time.monotonic() - self._grid_cache_time < self._GRID_CACHE_TTL
        )
        if not cache_warm:
            for c in channels:
                yield _stub(c)

        # Phase 2: cloud logos fast path — only when enrichment cache is cold
        if not cache_warm:
            try:
                cloud_logo_map, _ = await self._fetch_cloud_channels()
            except REQUEST_ERRORS:
                cloud_logo_map = {}
            for c in channels:
                if c.identifier in cloud_logo_map:
                    yield _stub(c, logo_url=cloud_logo_map[c.identifier])

        # Phase 3: full enrichment via shared grid cache (instant on hit, ~90s on cold start)
        try:
            logo_map, path_to_ident, channel_to_airings, cloud_airing_map, _ = await asyncio.wait_for(
                self._build_grid_enrichment(), timeout=90
            )
        except (*REQUEST_ERRORS, *BAD_DATA, TimeoutError) as e:
            log.error("Live TV details failed to load (%s)", describe_error(e))
            return

        now = datetime.now(UTC)

        for c in channels:
            c_path = next((p for p, ident in path_to_ident.items() if ident == c.identifier), None)
            airings = channel_to_airings.get(c_path, []) if c_path else []
            current_program = next(
                (a for a in airings if _is_on_now(a["start"], a["duration"], now)), None
            ) or cloud_airing_map.get(c.identifier)
            yield _stub(c, logo_url=logo_map.get(c.identifier), current_program=current_program)

    async def get_recordings(self) -> list[dict]:
        """Fetch every recording on the device, newest first."""
        paths = await self.request_device("GET", "/recordings/airings")
        sem = asyncio.Semaphore(10)

        async def fetch_recording(path):
            async with sem:
                try:
                    data = await self.request_device("GET", path)
                    airing = _local_airing(data)
                except (*REQUEST_ERRORS, *BAD_DATA) as e:
                    log.warning("Skipped a recording (%s)", describe_error(e))
                    return None
            image_id = (data.get("snapshot_image") or {}).get("image_id")
            return {
                "identifier": data.get("object_id"),
                "path": path,
                "title": airing["title"],
                "description": airing["description"],
                "start": airing["start"],
                # The recorded length; the scheduled slot is only a fallback
                "duration": (data.get("video_details") or {}).get("duration") or airing["duration"],
                "thumbnail": f"/api/channels/recording-image/{image_id}" if image_id else None,
            }

        recordings = [r for r in await asyncio.gather(*map(fetch_recording, paths)) if r]
        return sorted(recordings, key=lambda r: r["start"] or "", reverse=True)

    async def _build_grid_enrichment(self, max_airings: int = 1000) -> tuple[dict, dict, dict, dict, bool]:
        """Fetch logos and airings for the grid guide.

        Returns (logo_map, path_to_ident, channel_to_airings, cloud_airing_map,
        complete). ``complete`` is False when the Tablo failed to answer for a
        noticeable part of the guide; callers can show that but must not keep it.
        Complete results are cached for _GRID_CACHE_TTL seconds so repeated guide loads
        don't re-fetch hundreds of airing detail records from the device.
        The EPG endpoint passes max_airings=15000 and bypasses the cache.
        """
        # Cache only applies to the standard guide load (max_airings == 1000)
        use_cache = max_airings == 1000
        if use_cache:
            async with self._grid_cache_lock:
                if self._grid_cache and time.monotonic() - self._grid_cache_time < self._GRID_CACHE_TTL:
                    return self._grid_cache

        path_results = await asyncio.gather(
            self.request_device("GET", "/guide/channels"),
            self.request_device("GET", "/guide/airings"),
            self._fetch_cloud_data(),
            return_exceptions=True,
        )
        local_paths = path_results[0] if not isinstance(path_results[0], Exception) else []
        airing_paths = path_results[1] if not isinstance(path_results[1], Exception) else []
        cloud_logos: dict
        cloud_airing_map: dict
        if isinstance(path_results[2], Exception):
            cloud_logos, cloud_airing_map, cloud_complete = {}, {}, False
        else:
            cloud_logos, cloud_airing_map, cloud_complete = path_results[2]

        sem = asyncio.Semaphore(30)

        details, airing_details = await asyncio.gather(
            asyncio.gather(*[self._get_or_none(sem, p) for p in local_paths[:300]]),
            asyncio.gather(*[self._get_or_none(sem, p) for p in airing_paths[:max_airings]]),
        )

        lookups = [*details, *airing_details]
        lost = sum(r is None for r in lookups)
        complete = (
            cloud_complete
            and not isinstance(path_results[0], Exception)
            and not isinstance(path_results[1], Exception)
            and lost <= len(lookups) * MAX_GUIDE_LOSS
        )
        if not complete:
            log.warning(
                "Guide is incomplete: %d of %d Tablo lookups failed; streaming channels %s",
                lost, len(lookups), "loaded" if cloud_complete else "missing",
            )

        path_to_ident: dict = {}
        logo_map: dict = {}
        for d in details:
            if d and "channel" in d:
                c_info = d["channel"]
                ident = c_info.get("channel_identifier")
                path_to_ident[d["path"]] = ident
                logos = c_info.get("logos", [])
                logo = next(( logo["url"] for logo in logos if logo["kind"] == "originalLarge"), None)
                if not logo:
                    logo = next(( logo["url"] for logo in logos if logo["kind"] == "lightLarge"), None)
                if ident and logo:
                    logo_map[ident] = logo

        for ident, url in cloud_logos.items():
            if ident not in logo_map:
                logo_map[ident] = url

        cloud_airing_map_local = cloud_airing_map  # rename for closure clarity
        channel_to_airings: dict = {}
        for a in airing_details:
            if not a or "airing_details" not in a:
                continue
            ad = a["airing_details"]
            c_path = ad.get("channel_path")
            if not c_path:
                continue
            channel_to_airings.setdefault(c_path, []).append(_local_airing(a))

        result = logo_map, path_to_ident, channel_to_airings, cloud_airing_map_local, complete
        if use_cache and complete:
            async with self._grid_cache_lock:
                self._grid_cache = result
                self._grid_cache_time = time.monotonic()
        return result

    def _assemble_grid_row(self, c, logo_map: dict, path_to_ident: dict, channel_to_airings: dict, cloud_airing_map: dict) -> dict:
        c_path = next((p for p, ident in path_to_ident.items() if ident == c.identifier), None)
        airings = channel_to_airings.get(c_path, []) if c_path else []
        # For OTT channels with no local airings, inject cloud current program
        if not airings and c.identifier in cloud_airing_map:
            airings = [cloud_airing_map[c.identifier]]
        airings.sort(key=lambda x: x.get("start") or "")
        return {
            "identifier": c.identifier,
            "call_sign": c.call_sign,
            "major": c.major,
            "minor": c.minor,
            "network": c.network,
            "kind": c.kind,
            "display_name": c.display_name,
            "logo_url": logo_map.get(c.identifier),
            "airings": airings,
        }

    async def get_grid_guide(self) -> list[dict]:
        """Fetch a traditional grid guide (channels + multiple upcoming airings)."""
        if self.active_device is None:
            raise RuntimeError("No active device")
        channels = await self.channels()
        logo_map, path_to_ident, channel_to_airings, cloud_airing_map, _ = await self._build_grid_enrichment()
        return [self._assemble_grid_row(c, logo_map, path_to_ident, channel_to_airings, cloud_airing_map) for c in channels]

    async def get_epg_guide(self) -> tuple[list[dict], bool]:
        """Full multi-day guide for XMLTV EPG — fetches up to 15000 airings.

        Returns (rows, complete).
        """
        if self.active_device is None:
            raise RuntimeError("No active device")
        channels = await self.channels()
        logo_map, path_to_ident, channel_to_airings, cloud_airing_map, complete = await self._build_grid_enrichment(max_airings=15000)
        rows = [self._assemble_grid_row(c, logo_map, path_to_ident, channel_to_airings, cloud_airing_map) for c in channels]
        return rows, complete

    async def stream_grid_guide_data(self):
        """Async generator for NDJSON grid guide streaming.

        Phase 1: emits channel stubs immediately so the grid renders at once.
        Phase 2: emits fully-enriched rows (logos + airings) once fetching is done.
        """
        if self.active_device is None:
            raise RuntimeError("No active device")

        channels = await self.channels()

        # Phase 1: channel stubs — grid rows appear immediately
        for c in channels:
            yield json.dumps({
                "identifier": c.identifier,
                "call_sign": c.call_sign,
                "major": c.major,
                "minor": c.minor,
                "network": c.network,
                "kind": c.kind,
                "display_name": c.display_name,
                "logo_url": None,
                "airings": [],
            }) + "\n"

        # Phase 2: enriched rows with logos and timelines (90s hard timeout)
        try:
            logo_map, path_to_ident, channel_to_airings, cloud_airing_map, _ = await asyncio.wait_for(
                self._build_grid_enrichment(), timeout=90
            )
        except (*REQUEST_ERRORS, *BAD_DATA, TimeoutError) as e:
            log.error("Guide details failed to load (%s)", describe_error(e))
            return
        for c in channels:
            yield json.dumps(self._assemble_grid_row(c, logo_map, path_to_ident, channel_to_airings, cloud_airing_map)) + "\n"

    @property
    def is_authenticated(self) -> bool:
        return self.auth is not None

    @property
    def http(self) -> httpx.AsyncClient:
        return self._http


# Module-level singleton
state = AppState()


async def _run_sync(fn, *args):
    """Run a blocking function in the default thread pool."""
    import asyncio
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, fn, *args)
