from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    DATABASE_URL: str
    MONGO_URL: str | None = None

    SECRET_KEY: SecretStr

    BUCKET_USER: str
    BUCKET_PASSWORD: SecretStr
    BUCKET_NAME: str
    BUCKET_REGION: str = "us-east-1"

    BUCKET_ENDPOINT_URL: str

    BUCKET_PUBLIC_URL: str

    DEBUG: bool = False
    COOKIE_SECURE: bool = False
    PRESIGNED_URL_EXPIRES_SECONDS: int = 3600

    CORS_ORIGINS: list[str] = Field(default_factory=list)

    ACCESS_TTL_MINUTES: int = 30
    REFRESH_TTL_DAYS: int = 30
    REDIS_URL: str

    CELERY_BROKER_URL: str
    CELERY_RESULT_BACKEND: str

    RAWG_API_KEY: str | None = None

    RATE_LIMIT_LOGIN_LIMIT: int = 5
    RATE_LIMIT_LOGIN_WINDOW: int = 60

    RATE_LIMIT_REGISTER_LIMIT: int = 3
    RATE_LIMIT_REGISTER_WINDOW: int = 60

    RATE_LIMIT_REFRESH_LIMIT: int = 10
    RATE_LIMIT_REFRESH_WINDOW: int = 60

    RATE_LIMIT_MODERATION_LIMIT: int = 20
    RATE_LIMIT_MODERATION_WINDOW: int = 60

    RATE_LIMIT_PASSWORD_UPDATE_LIMIT: int = 5
    RATE_LIMIT_PASSWORD_UPDATE_WINDOW: int = 60

    RATE_LIMIT_UPLOAD_IMAGE_LIMIT: int = 10
    RATE_LIMIT_UPLOAD_IMAGE_WINDOW: int = 300

    # Notifications (web notifications service + Celery tasks).
    NOTIFICATION_DEFAULT_TTL_DAYS: int = 30
    REMINDER_WINDOW_BEFORE_MINUTES: int = 105  # 1h45m
    REMINDER_WINDOW_AFTER_MINUTES: int = 135  # 2h15m
    NOTIFICATION_DEDUP_TTL_SECONDS: int = 30 * 24 * 60 * 60
    REMINDER_DEDUP_TTL_SECONDS: int = 3 * 60 * 60

    # Activity lifecycle worker batch size (also bounds reminder fan-out
    # `to_list` calls — see app/tasks/activity_lifecycle.py and
    # app/tasks/web_notifications.py).
    LIFECYCLE_BATCH_SIZE: int = 1000

    @property
    def refresh_ttl_seconds(self) -> int:
        return self.REFRESH_TTL_DAYS * 24 * 60 * 60


settings = Settings()
