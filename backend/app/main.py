import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi import FastAPI, HTTPException, Request
from sqlalchemy.exc import SQLAlchemyError
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.state_store import shared_state
from app import llm_metrics
from app.active_sessions import cleanup_loop, trackers
from app.config import get_settings
from app.event_logging import configure_event_logging
from app.db import engine
from app.detectors.traffic import TrafficMiddleware
from app.hermes_client import hermes_manager
from app.mcp_tools import mcp
from app.service_auth import InternalMCP, authorized, metrics_token
from app.routers import chat
from app.telegram_service import telegram_service

# uvicorn's default logging config covers only "uvicorn*" loggers; without an
# explicit root handler the app's INFO logs (Telegram polling, agent calls)
# are silently dropped. basicConfig is a no-op when handlers already exist.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

logging.getLogger("httpx").setLevel(logging.WARNING)
configure_event_logging()

settings = get_settings()
mcp_app = mcp.http_app()


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.app_env == "test":
        yield
        return
    async with mcp_app.lifespan(app), llm_metrics.listen():
        await telegram_service.start()
        reaper = asyncio.create_task(hermes_manager.reap_idle(), name="mai-agent-hermes-reaper")
        cleanup = asyncio.create_task(cleanup_loop(list(trackers.values())), name="active-sessions")
        try:
            yield
        finally:
            cleanup.cancel()
            with suppress(asyncio.CancelledError):
                await cleanup
            await telegram_service.stop()
            reaper.cancel()
            with suppress(asyncio.CancelledError):
                await reaper
            await hermes_manager.close_all()
            await shared_state.close()


app = FastAPI(
    title=settings.app_name,
    lifespan=lifespan,
    telemetry={"logs": False},
)

app.add_middleware(TrafficMiddleware)
app.include_router(chat.router)


@app.get("/health", tags=["system"])
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready", tags=["system"])
def readiness() -> dict[str, str]:
    migrations = ScriptDirectory(str(Path(__file__).resolve().parents[1] / "alembic"))
    expected = set(migrations.get_heads())
    try:
        with engine.connect() as connection:
            current = set(MigrationContext.configure(connection).get_current_heads())
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Database is unavailable") from exc
    if current != expected:
        raise HTTPException(status_code=503, detail="Database migrations are pending")
    return {"status": "ready"}

@app.get("/metrics", include_in_schema=False)
def metrics(request: Request):
    if not authorized(request.scope, metrics_token()):
        return Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
    return Response(
        content=generate_latest(),
        headers={"Content-Type": CONTENT_TYPE_LATEST}
    )


try:
    app.mount("/", InternalMCP(mcp_app))
except AttributeError:
    # FastMCP versions without HTTP mounting can still run the registered tools separately.
    pass
