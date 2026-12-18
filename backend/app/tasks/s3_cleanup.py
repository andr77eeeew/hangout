import logging

from botocore.exceptions import ClientError

from app.core.celery_config import celery_app
from app.core.config import settings
from app.core.storage import get_s3_client

logger = logging.getLogger(__name__)


@celery_app.task(
    bind=True,
    autoretry_for=(ClientError,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 5},
)
def delete_orphan_s3_object(self, object_key: str) -> str:
    """Compensation task: removes an orphaned S3 object that has no DB reference.

    Called by `schedule_orphan_s3_cleanup` when the request-time cleanup failed
    after a DB write also failed. Retries on transient S3 errors.
    """
    client = get_s3_client()
    client.delete_object(Bucket=settings.BUCKET_NAME, Key=object_key)
    logger.info("Deleted orphan S3 object %s", object_key)
    return object_key