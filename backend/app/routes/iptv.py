"""IPTV-compatible M3U playlist and XMLTV EPG for Plex / Jellyfin."""

import asyncio
import subprocess
import time
from datetime import datetime, timedelta
from urllib.parse import quote, urlparse
from xml.etree.ElementTree import Element, SubElement, tostring

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response, StreamingResponse

from ..state import BAD_DATA, REQUEST_ERRORS, TABLO_IMAGE_PORT, state

router = APIRouter(prefix="/api/iptv", tags=["iptv"])

# EPG cache — generated once, refreshed in background every 15 minutes
_epg_cache: bytes = b""
_epg_expires: float = 0.0
_epg_cache_key: tuple[str, str | None] | None = None
_epg_lock = asyncio.Lock()
_EPG_RETRY = 300  # seconds — how soon to rebuild after an incomplete guide
_EPG_TTL = 14400  # seconds — 4 hours (EPG build fetches ~15k airings, worth keeping longer)

# Program-artwork resolver cache: parent object path -> (image_id | None, monotonic ts).
# image_ids live on the series/movie object, not the airing, so the EPG embeds a
# lazy /art?p=<parent_path> URL per programme and resolves it only when Jellyfin
# actually fetches that program's image.
_art_cache: dict[str, tuple[int | None, float]] = {}
_ART_TTL = 86400  # seconds — 24h; series/movie artwork is effectively static


def _add_episode_ids(prog: Element, air: dict, start: datetime) -> None:
    """Identify an episode so DVRs can record a series and skip repeats.

    ``dd_progid`` is the guide's own ID: the same for every showing of one
    episode. News and similar shows only have an ID for the whole show, ending
    in 0000, so the air time is added to keep their airings apart.

    Jellyfin only offers series recording for programmes with an episode number,
    so those without one are numbered by date: season 2026, episode 1228.
    """
    program_id = air.get("program_id") or ""
    names_episode = bool(program_id) and not program_id.endswith("0000")
    if program_id:
        suffix = "" if names_episode else f".{start:%Y%m%d%H%M}"
        SubElement(prog, "episode-num", system="dd_progid").text = program_id + suffix

    season, episode = air.get("season") or 0, air.get("episode") or 0
    if season <= 0 or episode <= 0:
        if names_episode and air.get("first_aired"):
            first = datetime.fromisoformat(air["first_aired"])
            season, episode = first.year, int(f"{first:%m%d}")
        else:
            season, episode = start.year, int(f"{start:%m%d%H%M}")
    # xmltv_ns counts from zero
    SubElement(prog, "episode-num", system="xmltv_ns").text = f"{season - 1}.{episode - 1}."


async def _build_epg(base: str) -> tuple[bytes, bool]:
    """Build the XMLTV guide. Returns (xml, complete)."""
    grid, complete = await state.get_epg_guide()

    tv = Element("tv", attrib={
        "source-info-name": "Tablo",
        "generator-info-name": "tablo-web",
    })

    def _ch_id(ch: dict) -> str:
        major, minor = ch.get("major", 0), ch.get("minor", 0)
        return f"{major}.{minor}" if major > 0 else ch.get("call_sign", ch["identifier"])

    for ch in grid:
        ch_id = _ch_id(ch)
        ch_el = SubElement(tv, "channel", id=ch_id)
        # Primary name is the network/diginet (NBC, ANTENNA, …); the raw call-sign
        # name ("4.1 KFORDT1") is kept as a later alias so guide matching still works.
        clean_name = ch.get("network") or ch.get("call_sign") or ch["display_name"]
        SubElement(ch_el, "display-name").text = clean_name
        SubElement(ch_el, "display-name").text = ch_id
        SubElement(ch_el, "display-name").text = ch["display_name"]
        if ch.get("logo_url"):
            SubElement(ch_el, "icon", src=ch["logo_url"])

    for ch in grid:
        ch_id = _ch_id(ch)
        for air in ch.get("airings", []):
            start_str = air.get("start")
            if not start_str:
                continue
            try:
                start_dt = datetime.fromisoformat(start_str)
                stop_dt = start_dt + timedelta(seconds=air.get("duration") or 3600)
                fmt = "%Y%m%d%H%M%S %z"
                prog = SubElement(
                    tv, "programme",
                    start=start_dt.strftime(fmt),
                    stop=stop_dt.strftime(fmt),
                    channel=ch_id,
                )
                is_movie = air.get("kind") == "movieAiring"
                is_sport = air.get("kind") == "sportEvent"

                # Element order follows the XMLTV DTD
                SubElement(prog, "title").text = air.get("title") or "Unknown"
                if air.get("subtitle"):
                    SubElement(prog, "sub-title").text = air["subtitle"]
                if air.get("description"):
                    SubElement(prog, "desc").text = air["description"]
                if is_movie and air.get("release_year"):
                    SubElement(prog, "date").text = str(air["release_year"])
                genres = list(air.get("genres") or [])
                extra = "Movie" if is_movie else "Sports" if is_sport else None
                if extra and extra not in genres:
                    genres.insert(0, extra)
                for genre in genres:
                    SubElement(prog, "category").text = genre
                # Lazy artwork: Jellyfin resolves this only for programmes it
                # displays, so the 15k-airing build stays cheap.
                art_path = air.get("art_path")
                if art_path:
                    SubElement(
                        prog, "icon",
                        src=f"{base}/api/iptv/art?p={quote(art_path, safe='')}",
                    )
                if not is_movie:
                    _add_episode_ids(prog, air, start_dt)
            except BAD_DATA:
                continue

    xml = (
        b'<?xml version="1.0" encoding="UTF-8"?>\n'
        b'<!DOCTYPE tv SYSTEM "xmltv.dtd">\n'
        + tostring(tv, encoding="unicode").encode("utf-8")
    )
    return xml, complete


async def _get_epg_cached(base: str) -> bytes:
    global _epg_cache, _epg_expires, _epg_cache_key
    key = (base, state.active_device.sid if state.active_device else None)

    def usable() -> bool:
        return bool(_epg_cache) and _epg_cache_key == key and time.monotonic() < _epg_expires

    if usable():
        return _epg_cache

    async with _epg_lock:
        # Re-check after acquiring lock
        if usable():
            return _epg_cache
        xml, complete = await _build_epg(base)
        # An older full guide is more use than a new one with holes in it
        if complete or not _epg_cache or _epg_cache_key != key:
            _epg_cache, _epg_cache_key = xml, key
        _epg_expires = time.monotonic() + (_EPG_TTL if complete else _EPG_RETRY)
        return _epg_cache


def _base_url(request: Request) -> str:
    return str(request.base_url).rstrip("/")


@router.get("/playlist.m3u")
async def m3u_playlist(request: Request):
    """M3U8 channel list for Plex / Jellyfin Live TV tuner configuration.

    Stream URLs use /api/iptv/live/{identifier} which starts a session and
    redirects to the HLS proxy — no session management needed on the client.
    """
    if not state.is_authenticated:
        raise HTTPException(status_code=401, detail="Not authenticated")

    channels = await state.channels()
    base = str(request.base_url).rstrip("/")

    lines = [f'#EXTM3U x-tvg-url="{base}/api/iptv/epg.xml"']
    for ch in channels:
        name = ch.display_name
        major, minor = ch.major, ch.minor
        ch_num = f"{major}.{minor}" if major > 0 else ""
        group = "Broadcast" if ch.kind == "ota" else "Streaming"
        identifier = ch.identifier
        # tvg-id must match the XMLTV <channel id> so Jellyfin can correlate EPG data
        tvg_id = ch_num if ch_num else (ch.call_sign or identifier)

        extinf = (
            f'#EXTINF:-1 tvg-id="{tvg_id}" tvg-name="{name}"'
            f' group-title="{group}"'
        )
        if ch_num:
            extinf += f' tvg-chno="{ch_num}"'
        extinf += f",{name}"
        if ch_num:
            extinf += f" ({ch_num})"

        lines.append(extinf)
        lines.append(f"{base}/api/iptv/live/{identifier}")

    return Response(
        "\n".join(lines),
        media_type="application/x-mpegURL",
        headers={"Content-Disposition": 'attachment; filename="tablo.m3u"'},
    )


@router.get("/epg.xml")
async def epg_xml(request: Request):
    """XMLTV EPG for Plex / Jellyfin — cached, refreshes every 15 minutes."""
    if not state.is_authenticated:
        raise HTTPException(status_code=401, detail="Not authenticated")
    xml_body = await _get_epg_cached(_base_url(request))
    return Response(content=xml_body, media_type="application/xml")


@router.get("/art")
async def program_art(p: str = Query(...)):
    """Resolve a program's artwork lazily.

    ``p`` is a Tablo series/movie object path (e.g. ``/guide/series/123``).
    The image_id lives on that object; we fetch it (cached 24h) and 302 to the
    Tablo's unauthenticated image port, which Jellyfin can reach on the LAN.
    """
    if not state.is_authenticated:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if not p.startswith("/guide/") or "://" in p:
        raise HTTPException(status_code=400, detail="Invalid path")

    now = time.monotonic()
    cached = _art_cache.get(p)
    if cached and now - cached[1] < _ART_TTL:
        image_id = cached[0]
    else:
        image_id = None
        try:
            obj = await state.request_device("GET", p)
            node = obj.get("movie") or obj.get("series") or {}
            for key in ("cover_image", "thumbnail_image", "background_image"):
                img = node.get(key) or {}
                if img.get("image_id"):
                    image_id = img["image_id"]
                    break
        except (*REQUEST_ERRORS, *BAD_DATA):
            image_id = None
        _art_cache[p] = (image_id, now)

    if not image_id or state.active_device is None:
        raise HTTPException(status_code=404, detail="No artwork")

    host = urlparse(state.active_device.local_url).hostname
    return RedirectResponse(
        f"http://{host}:{TABLO_IMAGE_PORT}/images/{image_id}",
        status_code=302,
    )


async def _tuner_count() -> int:
    try:
        info = await state.request_device("GET", "/server/info")
        return int(info.get("model", {}).get("tuners", 4))
    except (*REQUEST_ERRORS, *BAD_DATA):
        return 4


@router.get("")
@router.get("/")
async def iptv_root(request: Request):
    """HDHomeRun root probe — some clients hit the base URL before discover.json."""
    return await hdhr_discover(request)


@router.get("/discover.json")
async def hdhr_discover(request: Request):
    """HDHomeRun device discovery — Plex probes this to identify the tuner."""
    if not state.is_authenticated:
        raise HTTPException(status_code=401, detail="Not authenticated")
    base = str(request.base_url).rstrip("/")
    # Start EPG pre-warm early so it's ready by the time Plex asks for it
    if not _epg_cache:
        asyncio.create_task(_get_epg_cached(base))
    return {
        "FriendlyName": "Tablo",
        "Manufacturer": "Tablo Network",
        "ModelNumber": "HDTC-2US",
        "FirmwareName": "hdhomerun3_atsc",
        "FirmwareVersion": "20190621",
        "DeviceID": "12345678",
        "DeviceAuth": "tablo",
        "TunerCount": await _tuner_count(),
        "BaseURL": f"{base}/api/iptv",
        "LineupURL": f"{base}/api/iptv/lineup.json",
    }


@router.get("/lineup_status.json")
async def hdhr_lineup_status():
    """HDHomeRun lineup status — tells Plex the lineup is ready, no scan needed."""
    if not state.is_authenticated:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return {
        "ScanInProgress": 0,
        "ScanPossible": 0,
        "Source": "Antenna",
        "SourceList": ["Antenna"],
    }


@router.post("/lineup.json")
async def hdhr_lineup_scan():
    """HDHomeRun scan trigger — acknowledge immediately so Plex doesn't wait."""
    return {}


@router.post("/playlist.m3u/lineup.json")
async def hdhr_lineup_scan_alias():
    return {}


@router.get("/lineup.json")
async def hdhr_lineup(request: Request):
    """HDHomeRun channel lineup — Plex uses this to build its channel list."""
    if not state.is_authenticated:
        raise HTTPException(status_code=401, detail="Not authenticated")
    base = str(request.base_url).rstrip("/")
    # Pre-warm the EPG cache in the background so it's ready when Plex asks next
    asyncio.create_task(_get_epg_cached(base))
    channels = await state.channels()
    return [
        {
            "GuideNumber": f"{ch.major}.{ch.minor}" if ch.major > 0 else ch.call_sign,
            "GuideName": ch.network or ch.call_sign or ch.display_name,
            "URL": f"{base}/api/iptv/live/{ch.identifier}",
        }
        for ch in channels
    ]


@router.get("/playlist.m3u/discover.json")
async def hdhr_discover_alias(request: Request):
    if not state.is_authenticated:
        raise HTTPException(status_code=401, detail="Not authenticated")
    base = str(request.base_url).rstrip("/")
    return {
        "FriendlyName": "Tablo",
        "Manufacturer": "Tablo Network",
        "ModelNumber": "HDTC-2US",
        "FirmwareName": "hdhomerun3_atsc",
        "FirmwareVersion": "20190621",
        "DeviceID": "12345678",
        "DeviceAuth": "tablo",
        "TunerCount": await _tuner_count(),
        "BaseURL": f"{base}/api/iptv/playlist.m3u",
        "LineupURL": f"{base}/api/iptv/playlist.m3u/lineup.json",
    }

@router.get("/playlist.m3u/lineup_status.json")
async def hdhr_lineup_status_alias():
    return await hdhr_lineup_status()

@router.get("/playlist.m3u/lineup.json")
async def hdhr_lineup_alias(request: Request):
    return await hdhr_lineup(request)


@router.get("/live/{identifier}")
async def live_stream(identifier: str, request: Request):
    """Stream a channel as raw MPEG-TS.

    Plex treats HDHomeRun URLs as MPEG-TS streams and passes MPEG-TS-specific
    FFmpeg options (-scan_all_pmts) when opening them. Returning HLS causes a
    format mismatch. We remux the Tablo's HLS into a continuous MPEG-TS pipe so
    Plex (and Jellyfin) can transcode it for their clients.
    """
    if not state.is_authenticated:
        raise HTTPException(status_code=401, detail="Not authenticated")

    try:
        session_id, sess = await state.start_stream(identifier)
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Stream error: {e}") from e

    cmd = [
        "ffmpeg", "-y",
        "-protocol_whitelist", "file,http,https,tcp,tls,crypto",
        "-i", sess.stream.playlist_url,
        "-c", "copy",
        "-f", "mpegts",
        "pipe:1",
    ]
    pipes = {"stdout": subprocess.PIPE, "stderr": subprocess.DEVNULL}
    try:
        sess.launch(cmd, **pipes)
    except OSError as e:
        state.stop_session(session_id)
        raise HTTPException(status_code=500, detail=f"Could not start FFmpeg: {type(e).__name__}")

    async def generate():
        loop = asyncio.get_event_loop()
        try:
            while True:
                chunk = await loop.run_in_executor(None, sess.proc.stdout.read, 65536)
                if not chunk:
                    if not await state.wait_to_restart(session_id, sess):
                        break
                    sess.launch(cmd, **pipes)
                    continue
                sess.touch()
                yield chunk
        finally:
            state.stop_session(session_id)

    return StreamingResponse(
        generate(),
        media_type="video/mp2t",
        headers={"Cache-Control": "no-cache"},
    )
