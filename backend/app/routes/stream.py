"""Minimal working version."""

import asyncio
import contextlib
import logging
import os
import shutil
import signal
import subprocess
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urljoin, urlparse

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

from ..state import StreamSession, describe_error, state

router = APIRouter(tags=["stream"])

log = logging.getLogger(__name__)

TRANSCODE_DIR = Path("/tmp/tablo_transcode")
TRANSCODE_DIR.mkdir(exist_ok=True)

MAX_TRANSCODE_SESSIONS = 4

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


# ─────────────────────────────────────────────────────────────────────────────
# TRANSCODED
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/transcoded/{session_id}/{path:path}")
async def transcoded_stream(session_id: str, path: str, request: Request):
    # Security: Ensure session_id is a valid hex string to prevent path traversal
    if not all(c in "0123456789abcdefABCDEF" for c in session_id):
        raise HTTPException(400, "Invalid session ID")

    sess = state.get_session(session_id)
    if sess:
        sess.touch()

    session_dir = TRANSCODE_DIR / session_id
    # Security: Normalize path and prevent traversing out of session_dir
    try:
        file_path = (session_dir / path).resolve()
        if not file_path.is_relative_to(session_dir.resolve()):
            raise ValueError("Traversal attempt")
    except (OSError, ValueError) as e:
        raise HTTPException(400, "Invalid path") from e

    # Wait up to 10 seconds (async) for the manifest to appear if it's the playlist
    if path == "playlist.m3u8" and not file_path.exists():
        for _ in range(20):
            if file_path.exists():
                break
            await asyncio.sleep(0.5)

    if not file_path.exists() or not file_path.is_file():
        # Check if FFmpeg is still alive to provide a better error
        proc = sess.proc if sess else None
        status = "unknown"
        if proc:
            status = "alive" if proc.poll() is None else f"exited with {proc.returncode}"
        raise HTTPException(404, f"File not found: {path} (Transcoder: {status})")

    # Official HLS media type
    hls_type = "application/vnd.apple.mpegurl"

    if path.endswith(".m3u8"):
        # Return 200 (not 206) — HLS players expect 200 for playlists
        return Response(
            content=file_path.read_bytes(),
            media_type=hls_type,
            headers={
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "no-cache, no-store",
                "Content-Disposition": "inline",
            },
        )
    elif path.endswith(".ts"):
        return FileResponse(
            file_path,
            media_type="video/mp2t",
            headers={"Access-Control-Allow-Origin": "*"}
        )

    return FileResponse(file_path, headers={"Access-Control-Allow-Origin": "*"})


# ---------------------------------------------------------------------------
# Start stream (with smart transcoding)
# ---------------------------------------------------------------------------

@router.post("/stream/{identifier}")
async def start_stream(
    identifier: str,
    request: Request,
    transcode: bool = Query(default=False)
):
    if not state.is_authenticated:
        raise HTTPException(status_code=401, detail="Not authenticated")

    try:
        session_id, sess = await state.start_stream(identifier)
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Stream error: {e}") from e

    # NOTE: We use root-relative paths for the frontend so it works through the proxy
    if transcode:
        try:
            await start_transcoder(session_id, sess)
        except Exception as e:
            state.stop_session(session_id)
            raise HTTPException(status_code=500, detail=f"Could not start FFmpeg: {type(e).__name__}") from e
        stream_url = f"/api/transcoded/{session_id}/playlist.m3u8"
    else:
        stream_url = f"/api/hls/{session_id}/playlist.m3u8"

    return {
        "session_id": session_id,
        "proxy_url": f"/api/hls/{session_id}/playlist.m3u8",
        "stream_url": stream_url,
        "transcoded": transcode
    }


# ---------------------------------------------------------------------------
# Stop stream + cleanup
# ---------------------------------------------------------------------------

@router.delete("/stream/{session_id}")
async def stop_stream(session_id: str):
    if not state.is_authenticated:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if teardown := state.stop_session(session_id):
        # Shielded so the tuner is still released if this request is dropped
        await asyncio.shield(teardown)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Raw HLS proxy
# ---------------------------------------------------------------------------

@router.get("/hls/{session_id}/{path:path}")
async def hls_proxy(session_id: str, path: str, request: Request):
    sess = state.get_session(session_id)
    if sess is None:
        raise HTTPException(status_code=404, detail="Stream session not found")
    sess.touch()

    if path == "playlist.m3u8":
        target_url = sess.stream.playlist_url
    else:
        # Preserve tokens if passed as query params
        query = str(request.url.query)
        target_url = sess.base_url + "/" + path.lstrip("/")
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
    if not state.is_authenticated:
        raise HTTPException(status_code=401, detail="Not authenticated")
    sess = state.get_session(session_id)
    proc = sess.proc if sess else None
    session_dir = TRANSCODE_DIR / session_id

    log_content = ""
    log_file = session_dir / "ffmpeg.log"
    if log_file.exists():
        try:
            # Get last 20 lines of log
            lines = log_file.read_text().splitlines()
            log_content = "\n".join(lines[-20:])
        except (OSError, ValueError) as e:
            log_content = f"Log not readable: {type(e).__name__}"

    if not proc:
        return {"status": "inactive", "log": log_content}

    return {
        "status": "active" if proc.poll() is None else "stopped",
        "return_code": proc.returncode,
        "files": [f.name for f in session_dir.glob("*") if f.is_file()],
        "log": log_content
    }


# ---------------------------------------------------------------------------
# Start FFmpeg
# ---------------------------------------------------------------------------

async def start_transcoder(session_id: str, sess: StreamSession):
    # At the limit, stop whichever stream has gone longest without a viewer
    transcoding = {k: v for k, v in state.streams.items() if v.work_dir}
    if len(transcoding) >= MAX_TRANSCODE_SESSIONS:
        stalest = min(transcoding, key=lambda k: transcoding[k].last_used)
        if teardown := state.stop_session(stalest):
            await asyncio.shield(teardown)

    session_dir = TRANSCODE_DIR / session_id
    session_dir.mkdir(exist_ok=True, parents=True)
    sess.work_dir = session_dir

    log_file = session_dir / "ffmpeg.log"

    cmd = [
        "ffmpeg",
        "-y",
        "-protocol_whitelist", "file,http,https,tcp,tls,crypto",
        "-i", sess.stream.playlist_url,
        # yadif: deinterlace 1080i OTA broadcast so browsers can render video
        "-vf", "yadif",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28",
        "-maxrate", "2000k", "-bufsize", "4000k",
        "-pix_fmt", "yuv420p", "-g", "60",
        "-c:a", "aac", "-b:a", "128k", "-ac", "2",
        "-f", "hls",
        "-hls_time", "6",
        "-hls_list_size", "6",
        "-hls_segment_filename", "%03d.ts",
        # Keep one continuous playlist if FFmpeg has to be restarted
        "-hls_flags", "delete_segments+independent_segments+append_list+omit_endlist",
        "-loglevel", "info",
        "playlist.m3u8"
    ]

    log_file.write_text(
        f"Starting FFmpeg for session {session_id}\n"
        f"Input: {sess.stream.playlist_url}\n"
        f"Command: {' '.join(cmd)}\n\n"
    )

    def launch():
        with open(log_file, "a") as f:
            sess.launch(cmd, stdout=f, stderr=subprocess.STDOUT, cwd=session_dir)

    launch()
    sess.supervisor = asyncio.create_task(_keep_transcoding(session_id, sess, launch))


async def _keep_transcoding(session_id: str, sess: StreamSession, launch: Callable[[], None]):
    """Restart FFmpeg if it exits while the stream is still open."""
    while state.get_session(session_id) is sess:
        if sess.proc.poll() is None:
            await asyncio.sleep(1)
        elif await state.wait_to_restart(session_id, sess):
            launch()
        else:
            # Without the session the player gets an error instead of a frozen picture
            state.stop_session(session_id)
