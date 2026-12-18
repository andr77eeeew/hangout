import os

import pytest

os.environ["DATABASE_URL"] = "postgresql+asyncpg://test:test@localhost/testdb"
os.environ["MONGO_URL"] = "mongodb://localhost:27017/testdb"
os.environ["REDIS_URL"] = "redis://localhost:6379/15"
os.environ["SECRET_KEY"] = "test_secret_key_which_is_long_enough_for_hs256"
os.environ["BUCKET_USER"] = "testuser"
os.environ["BUCKET_PASSWORD"] = "testpassword"
os.environ["BUCKET_NAME"] = "testbucket"
os.environ["BUCKET_ENDPOINT_URL"] = "http://localhost:9000"
os.environ["BUCKET_PUBLIC_URL"] = "http://localhost:9000"
os.environ["CELERY_BROKER_URL"] = "amqp://guest:guest@localhost:5672//"
os.environ["CELERY_RESULT_BACKEND"] = "redis://localhost:6379/0"

from unittest.mock import AsyncMock, MagicMock

from anyio import CancelScope
from anyio.from_thread import start_blocking_portal
from httpx import ASGITransport, AsyncClient
from starlette.testclient import TestClient, WebSocketTestSession

from app.core.database import get_db
from app.core.mongo import (
    get_activities_collection,
    get_membership_collection,
    get_notifications_collection,
)
from app.core.redis_client import get_redis
from app.core.storage import get_s3_client, get_s3_public_sign_client
from app.main import app
from app.models.user import User


@pytest.fixture(autouse=True)
def no_celery_broker(monkeypatch):
    """Keep `.delay()` from reaching a real broker, which would hang the suite."""
    delay = MagicMock()
    monkeypatch.setattr("celery.app.task.Task.delay", delay)
    return delay


@pytest.fixture(autouse=True)
def production_like_websockets(monkeypatch):
    """Make TestClient WebSockets behave the way they do under uvicorn.

    By default every `websocket_connect` runs in its own event loop and leaving
    the `with` block cancels the handler halfway through its cleanup. Both make
    multi-user chat tests hang at random.
    """
    original_init = WebSocketTestSession.__init__

    def init(self, app, scope, portal_factory):
        async def run_to_completion(scope, receive, send):
            with CancelScope(shield=True):
                await app(scope, receive, send)

        original_init(self, run_to_completion, scope, portal_factory)

    monkeypatch.setattr(WebSocketTestSession, "__init__", init)
    with start_blocking_portal() as portal:
        monkeypatch.setattr(TestClient, "portal", portal)
        yield


@pytest.fixture
def mock_db():
    mock = AsyncMock()
    mock.add = MagicMock()
    return mock


@pytest.fixture
def mock_redis():
    mock = AsyncMock()
    pipe = AsyncMock()
    pipe.set = MagicMock(return_value=pipe)
    pipe.sadd = MagicMock(return_value=pipe)
    pipe.expire = MagicMock(return_value=pipe)
    mock.pipeline = MagicMock()
    mock.pipeline.return_value.__aenter__.return_value = pipe
    return mock


@pytest.fixture
def mock_mongo():
    return AsyncMock()


@pytest.fixture
def mock_membership_col():
    return AsyncMock()


@pytest.fixture
def mock_notifications_col():
    return AsyncMock()


@pytest.fixture
def mock_s3():
    return MagicMock()


@pytest.fixture
def mock_s3_sign():
    mock = MagicMock()
    mock.generate_presigned_url.return_value = "http://fake-s3-url/image.jpg"
    return mock


@pytest.fixture
def mock_user():
    from datetime import datetime, timezone

    from app.models.user import UserRole

    return User(
        id=1,
        email="test@user.com",
        username="testuser",
        is_active=True,
        password="hashed_password",
        avatar="avatars/test.jpg",
        banner=None,
        created_at=datetime.now(timezone.utc),
        user_role=UserRole.client,
    )


@pytest.fixture
async def async_client(
    mock_db,
    mock_redis,
    mock_mongo,
    mock_membership_col,
    mock_notifications_col,
    mock_s3,
    mock_s3_sign,
):
    app.dependency_overrides[get_db] = lambda: mock_db
    app.dependency_overrides[get_redis] = lambda: mock_redis
    app.dependency_overrides[get_activities_collection] = lambda: mock_mongo
    app.dependency_overrides[get_membership_collection] = lambda: mock_membership_col
    app.dependency_overrides[get_notifications_collection] = lambda: (
        mock_notifications_col
    )
    app.dependency_overrides[get_s3_client] = lambda: mock_s3
    app.dependency_overrides[get_s3_public_sign_client] = lambda: mock_s3_sign

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        yield client

    app.dependency_overrides.clear()
