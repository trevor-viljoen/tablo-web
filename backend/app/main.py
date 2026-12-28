import json
import logging
from contextlib import asynccontextmanager

import requests
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from tablo_api.auth import TabloAuthError

from . import log_buffer as _log_buffer
from .routes import auth, channels, iptv, stream
from .state import BAD_DATA, CONFIG_PATH, state

_log_buffer.install()
log = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
    if CONFIG_PATH.exists():
        try:
            cfg = json.loads(CONFIG_PATH.read_text())
            if cfg.get("email") and cfg.get("password"):
                await state.login(cfg["email"], cfg["password"])
        except (requests.RequestException, TabloAuthError, OSError, *BAD_DATA) as e:
            log.warning("Could not sign in with the saved account (%s)", type(e).__name__)
    yield
    await state.http.aclose()

app = FastAPI(title="Tablo Web", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Explicitly include routers with the /api prefix
app.include_router(auth.router)
app.include_router(channels.router)
app.include_router(iptv.router)
app.include_router(stream.router, prefix="/api")

@app.get("/api/health")
async def health():
    return {"ok": True}
