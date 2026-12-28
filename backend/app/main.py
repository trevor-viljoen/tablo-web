import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import log_buffer as _log_buffer
from .routes import auth, channels, iptv, stream
from .state import state

_log_buffer.install()

LOGIN_RETRY_DELAYS = (5, 15, 30, 60, 120, 300)


async def _retry_login() -> None:
    """Keep trying the saved account, e.g. when the network is slow to come up."""
    for delay in LOGIN_RETRY_DELAYS:
        await asyncio.sleep(delay)
        if state.is_authenticated or await state.restore_login():
            return


@asynccontextmanager
async def lifespan(app: FastAPI):
    tasks = [asyncio.create_task(state.watch_streams())]
    if not await state.restore_login():
        tasks.append(asyncio.create_task(_retry_login()))
    yield
    for task in tasks:
        task.cancel()
    await state.shutdown()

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
