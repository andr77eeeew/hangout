from celery import Celery
from celery.schedules import crontab

from app.core.config import settings

celery_app = Celery(
    "hangout_tasks",
    broker=settings.CELERY_BROKER_URL,
    backend=settings.CELERY_RESULT_BACKEND,
    include=[
        "app.tasks.rawg",
        "app.tasks.activity_lifecycle",
        "app.tasks.web_notifications",
        "app.tasks.ban",
        "app.tasks.consistency",
        "app.tasks.s3_cleanup",
    ],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    broker_connection_retry_on_startup=True,
    max_retries=3,
    retry_backoff=True,
    retry_backoff_max=30,
)


celery_app.conf.beat_schedule = {
    "check-activity-reminders": {
        "task": "app.tasks.web_notifications.check_activity_reminders",
        "schedule": crontab(minute="*/15"),
    },
    "update-activity-lifecycle": {
        "task": "app.tasks.activity_lifecycle.update_activity_lifecycle_statuses",
        "schedule": crontab(minute="*/5"),
    },
    "expire-temporary-bans": {
        "task": "app.tasks.ban.expire_temporary_bans",
        "schedule": crontab(minute="*/5"),
    },
}
