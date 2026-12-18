import logging
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware

from app.api import (
    activity,
    auth,
    chat,
    games,
    health,
    membership,
    moderation,
    notifications,
    profile,
    report,
    users,
)
from app.core.config import settings
from app.core.mongo import close_mongo, ensure_mongo_indexes, init_mongo
from app.core.http_client import init_http_client, close_http_client
from app.core.redis_client import redis_client
from app.core.storage import ensure_bucket_exists

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Each init step is paired with its cleanup ONLY after the init succeeds.
    # This prevents calling close_*() on resources that were never opened,
    # which would otherwise mask the original startup error in the traceback.
    async with AsyncExitStack() as stack:
        await ensure_bucket_exists()

        await redis_client.ping()
        stack.push_async_callback(redis_client.aclose)

        await init_mongo()
        stack.push_async_callback(close_mongo)
        await ensure_mongo_indexes()

        await init_http_client()
        stack.push_async_callback(close_http_client)

        yield


app = FastAPI(
    swagger_ui_parameters={"persistAuthorization": True},
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health.router)
app.include_router(auth.router)
app.include_router(profile.router)
app.include_router(activity.router)
app.include_router(games.router)
app.include_router(membership.router)
app.include_router(moderation.router)
app.include_router(notifications.router)
app.include_router(chat.router)
app.include_router(report.router)
app.include_router(users.router)


@app.get("/")
async def root():
    return {"project": "Hangout", "version": "0.1.0"}
