"""Browser playback: start and stop streams, and serve their video."""

import asyncio
import contextlib
import logging
import os
import shutil
import signal
import subprocess
from urllib.parse import urljoin, urlparse

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

from ..state import state
from ..streaming import (
    QUALITIES,
    RECORDING_PATH,
    TRANSCODE_DIR,
    TabloUnavailable,
    Viewer,
    describe_error,
)

router = APIRouter(tags=["stream"])

log = logging.getLogger(__name__)

TRANSCODE_DIR.mkdir(exist_ok=True)

# Kill any FFmpeg processes left over from a previous run and wipe stale dirs.
# After a container restart no sessions exist but old FFmpeg processes
# may still be alive (or their directories still on disk), which exhaust CPU
# and cause new sessions to time out waiting for their first playlist segment.
def _startup_cleanup():
    try:
        result = subprocess.run(
            ["pgrep", "-f", "tablo_transcode"], capture_output=True, text=True, check=False
        )
    except OSError:
        log.warning("Could not look for leftover FFmpeg processes")
    else:
        for pid in result.stdout.split():
            # It may have exited by itself in the meantime
            with contextlib.suppress(OSError):
                os.kill(int(pid), signal.SIGKILL)
    for d in TRANSCODE_DIR.iterdir():
        shutil.rmtree(d, ignore_errors=True)

_startup_cleanup()


NO_CACHE = {"Access-Control-Allow-Origin": "*", "Cache-Control": "no-cache, no-store"}


def _require_auth() -> None:
    if not state.is_authenticated:
        raise HTTPException(status_code=401, detail="Not authenticated")


def _check_quality(quality: str) -> None:
    if quality not in QUALITIES:
        raise HTTPException(status_code=422, detail=f"Quality must be one of: {', '.join(QUALITIES)}")


def _viewer(session_id: str) -> Viewer:
    viewer = state.streams.get(session_id)
    if viewer is None:
        raise HTTPException(status_code=404, detail="Stream session not found")
    viewer.touch()
    return viewer


# ---------------------------------------------------------------------------
# Transcoded video
# ---------------------------------------------------------------------------

@router.get("/transcoded/{session_id}/playlist.m3u8")
async def transcoded_playlist(session_id: str):
    transcode = _viewer(session_id).transcode
    playlist = await transcode.playlist() if transcode else None
    if playlist is None:
        raise HTTPException(status_code=404, detail="FFmpeg has not produced any video")
    return Response(playlist, media_type="application/vnd.apple.mpegurl", headers=NO_CACHE)


@router.get("/transcoded/{session_id}/{number}.ts")
async def transcoded_segment(session_id: str, number: str):
    # Digits only, so this can't be used to reach other files
    if not (number.isascii() and number.isdigit()):
        raise HTTPException(status_code=400, detail="Invalid path")
    transcode = _viewer(session_id).transcode
    path = await transcode.segment(number) if transcode else None
    if path is None:
        raise HTTPException(status_code=404, detail="Video segment not available")
    return FileResponse(path, media_type="video/mp2t", headers={"Access-Control-Allow-Origin": "*"})


# ---------------------------------------------------------------------------
# Start and stop
# ---------------------------------------------------------------------------

def _started(session_id: str, transcoded: bool) -> dict:
    # Root-relative paths, so they work through the frontend's proxy
    proxy_url = f"/api/hls/{session_id}/playlist.m3u8"
    return {
        "session_id": session_id,
        "proxy_url": proxy_url,
        "stream_url": f"/api/transcoded/{session_id}/playlist.m3u8" if transcoded else proxy_url,
        "transcoded": transcoded,
    }


@router.post("/recordings/stream")
async def start_recording(path: str = Query(...), quality: str = Query(default="standard")):
    _require_auth()
    _check_quality(quality)
    if not RECORDING_PATH.fullmatch(path):
        raise HTTPException(status_code=400, detail="Not a recording")
    try:
        session_id, _ = await state.open_recording(path, quality)
    except Exception as e:
        raise HTTPException(
            status_code=502, detail=f"Could not open the recording ({describe_error(e)})"
        ) from e
    return _started(session_id, transcoded=True)


@router.post("/stream/{identifier}")
async def start_stream(
    request: Request,
    identifier: str,
    transcode: bool = Query(default=False),
    quality: str = Query(default="standard"),
):
    _require_auth()
    _check_quality(quality)
    try:
        session_id, viewer = await state.streams.open_channel(state.require_device(), identifier)
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except TabloUnavailable as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Stream error: {describe_error(e)}") from e

    if transcode:
        try:
            await state.streams.transcode_live(viewer, quality)
        except OSError as e:
            state.streams.close(session_id)
            raise HTTPException(
                status_code=500, detail=f"Could not start FFmpeg: {type(e).__name__}"
            ) from e
        # iPhones never start if their first playlist takes more than a few
        # seconds, so have it ready before the player is told where it is
        await viewer.transcode.playlist()

    # Someone who left while it was starting never learns the session's ID, so
    # they can't stop it. Without this it would hold its tuner for 10 minutes.
    if await request.is_disconnected():
        state.streams.close(session_id)
    return _started(session_id, transcode)


@router.post("/stream/{session_id}/keepalive")
async def keep_stream(session_id: str):
    """Sent by open players, which make no other requests while paused."""
    _require_auth()
    _viewer(session_id)
    return {"ok": True}


@router.delete("/stream/{session_id}")
async def stop_stream(session_id: str):
    _require_auth()
    if closing := state.streams.close(session_id):
        # Shielded so the tuner is still released if this request is dropped
        await asyncio.shield(closing)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Raw HLS proxy
# ---------------------------------------------------------------------------

@router.get("/hls/{session_id}/{path:path}")
async def hls_proxy(session_id: str, path: str, request: Request):
    source = _viewer(session_id).source

    if path == "playlist.m3u8":
        target_url = source.stream.playlist_url
    else:
        # Preserve tokens if passed as query params
        query = str(request.url.query)
        target_url = source.base_url + "/" + path.lstrip("/")
        if query:
            target_url += "?" + query

    # Forward relevant headers (like Range)
    headers = {}
    if range_header := request.headers.get("range"):
        headers["Range"] = range_header

    try:
        # Use a generator to keep the httpx response context alive while streaming
        async def stream_generator():
            async with state.http.stream("GET", target_url, headers=headers, follow_redirects=True) as resp:
                content_type = resp.headers.get("content-type", "application/octet-stream")
                
                # Special handling for manifests
                if "mpegurl" in content_type.lower() or path.endswith(".m3u8"):
                    body = await resp.aread()
                    rewritten = _rewrite_manifest(body.decode("utf-8", errors="ignore"), session_id, target_url)
                    yield rewritten.encode("utf-8")
                    return

                # Stream segments
                async for chunk in resp.aiter_bytes():
                    yield chunk

        # We need a first pass to get the headers/status without closing the stream
        # This is tricky with StreamingResponse. Let's do a simple request for headers first
        # OR just use a more robust streaming pattern.
        
        # Optimized: Start the stream, grab headers, then return the StreamingResponse
        # utilizing the same context.
        resp = await state.http.send(
            state.http.build_request("GET", target_url, headers=headers),
            stream=True,
            follow_redirects=True
        )

        content_type = resp.headers.get("content-type", "application/octet-stream")
        hls_type = "application/vnd.apple.mpegurl"

        if "mpegurl" in content_type.lower() or path.endswith(".m3u8"):
            try:
                body = await resp.aread()
                rewritten = _rewrite_manifest(body.decode("utf-8", errors="ignore"), session_id, target_url)
                return Response(
                    content=rewritten, 
                    media_type=hls_type,
                    headers={
                        "Cache-Control": "no-cache", 
                        "Access-Control-Allow-Origin": "*",
                        "Content-Disposition": "inline"
                    }
                )
            finally:
                await resp.aclose()

        response_headers = {
            "Cache-Control": resp.headers.get("cache-control", "max-age=30"),
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "GET, OPTIONS",
            "Access-Control-Allow-Headers": "Range, If-Range",
            "Access-Control-Expose-Headers": "Content-Range, Content-Length, Accept-Ranges",
            "Accept-Ranges": "bytes",
        }

        # Force correct MIME type for HLS segments on iOS
        if path.endswith(".ts"):
            response_headers["Content-Type"] = "video/mp2t"
        else:
            response_headers["Content-Type"] = content_type

        if "content-range" in resp.headers:
            response_headers["Content-Range"] = resp.headers["content-range"]
        if "content-length" in resp.headers:
            response_headers["Content-Length"] = resp.headers["content-length"]

        return StreamingResponse(
            resp.aiter_bytes(),
            status_code=resp.status_code,
            headers=response_headers,
            background=BackgroundTask(resp.aclose)
        )

    except Exception as e:
        log.warning("Could not fetch video from the Tablo (%s)", describe_error(e))
        raise HTTPException(status_code=502, detail=f"Proxy error: {describe_error(e)}") from e


def _rewrite_manifest(manifest: str, session_id: str, playlist_url: str) -> str:
    # Use the playlist URL's directory as the base for relative paths
    playlist_base = playlist_url.rsplit("/", 1)[0] + "/"
    
    lines = []
    for line in manifest.splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or stripped == "":
            lines.append(line)
            continue

        # Preserve the entire path AND query string (for tokens)
        if stripped.startswith(("http://", "https://")):
            parsed = urlparse(stripped)
            # path including query
            rel = parsed.path.lstrip("/")
            if parsed.query:
                rel += "?" + parsed.query
        else:
            # It's a relative path on the Tablo, resolve against playlist_base
            full_url = urljoin(playlist_base, stripped)
            parsed = urlparse(full_url)
            rel = parsed.path.lstrip("/")
            if parsed.query:
                rel += "?" + parsed.query

        lines.append(f"/api/hls/{session_id}/{rel}")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Status check
# ---------------------------------------------------------------------------

@router.get("/transcode/status/{session_id}")
async def transcode_status(session_id: str):
    _require_auth()
    viewer = state.streams.get(session_id)
    transcode = viewer.transcode if viewer else None
    if not transcode or not transcode.runner:
        return {"status": "inactive", "log": ""}

    try:
        lines = transcode.log_file.read_text(errors="replace").splitlines()
    except OSError as e:
        lines = [f"Log not readable: {type(e).__name__}"]
    return {
        "status": "active" if transcode.runner.alive else "stopped",
        "return_code": transcode.runner.proc.returncode,
        "files": [f.name for f in transcode.dir.glob("*") if f.is_file()],
        "log": "\n".join(lines[-20:]),
    }
