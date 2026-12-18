import logging
import uuid
from io import BytesIO

from PIL import Image, UnidentifiedImageError

from fastapi import HTTPException, UploadFile, status
from redis.asyncio import Redis
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.image_utils import build_image_url, normalize_image_key
from app.core.security import hash_password, verify_password
from app.models.user import User
from app.schemas.user import (
    PasswordUpdate,
    PublicUserProfileResponse,
    UserResponse,
    UserUpdate,
)
from app.services.auth import AuthService

Image.MAX_IMAGE_PIXELS = 25_000_000

logger = logging.getLogger(__name__)


class ProfileService:
    @staticmethod
    async def update_user(user_id: int, data: UserUpdate, db: AsyncSession):
        update_data = data.model_dump(exclude_unset=True)
        if not update_data:
            raise HTTPException(status_code=400, detail="Nothing to Update")

        if "email" in update_data:
            check_email = await db.execute(
                select(User).where(
                    User.email == update_data["email"], User.id != user_id
                )
            )
            user_email = check_email.scalar_one_or_none()
            if user_email is not None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Email already registered",
                )
        if "username" in update_data:
            check_username = await db.execute(
                select(User).where(
                    User.username == update_data["username"], User.id != user_id
                )
            )
            user_username = check_username.scalar_one_or_none()
            if user_username is not None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Username already registered",
                )

        await db.execute(update(User).where(User.id == user_id).values(**update_data))
        try:
            await db.flush()
            await db.commit()
        except IntegrityError:
            raise HTTPException(status_code=400, detail="User already exists")
        result = await db.execute(select(User).where(User.id == user_id))
        return result.scalar_one()

    @staticmethod
    async def get_public_profile(
        user_id: int,
        db: AsyncSession,
        s3_public_sign,
    ) -> PublicUserProfileResponse:
        result = await db.execute(
            select(User).where(User.id == user_id, User.is_active.is_(True))
        )
        user = result.scalar_one_or_none()
        if user is None:
            raise HTTPException(status_code=404, detail="User not found")

        data = PublicUserProfileResponse.model_validate(user).model_dump()
        data["avatar"] = build_image_url(
            normalize_image_key(user.avatar), s3_public_sign
        )
        data["banner"] = build_image_url(
            normalize_image_key(user.banner), s3_public_sign
        )
        return PublicUserProfileResponse(**data)

    @staticmethod
    async def update_password(
        user_id: int, data: PasswordUpdate, db: AsyncSession, redis: Redis
    ):
        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
        if user is None:
            raise HTTPException(status_code=404, detail="User not found")

        if not verify_password(data.old_password, user.password):
            raise HTTPException(status_code=400, detail="Old password is incorrect")

        if verify_password(data.new_password, user.password):
            raise HTTPException(
                status_code=400, detail="New password must be different"
            )

        new_hashed = hash_password(data.new_password)

        await db.execute(
            update(User)
            .where(User.id == user_id)
            .values(
                password=new_hashed,
                session_version=User.session_version + 1,
            )
        )
        await db.flush()
        await db.commit()

        await AuthService.revoke_all_user_sessions(redis, user_id)

    @staticmethod
    def to_user_response(user: User, s3_public_sign) -> UserResponse:
        data = UserResponse.model_validate(user).model_dump()
        data["avatar"] = build_image_url(
            normalize_image_key(user.avatar), s3_public_sign
        )
        data["banner"] = build_image_url(
            normalize_image_key(user.banner), s3_public_sign
        )
        return UserResponse(**data)

    @staticmethod
    def _validate_image_bytes(
        content: bytes, allowed_formats: set[str]
    ) -> tuple[str, str]:
        """Validate image content and return (canonical_ext, content_type)."""
        try:
            with Image.open(BytesIO(content)) as image:
                image.verify()
                image_format = (image.format or "").upper()
            # Re-open after verify() to inspect dimensions safely.
            with Image.open(BytesIO(content)) as image2:
                width, height = image2.size
        except (UnidentifiedImageError, OSError, ValueError):
            raise HTTPException(status_code=400, detail="Invalid image file")

        if image_format not in allowed_formats:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported image format. Allowed: {', '.join(sorted(allowed_formats))}",
            )
        if width * height > Image.MAX_IMAGE_PIXELS:
            raise HTTPException(status_code=400, detail="Image is too large")

        format_to_ext = {
            "JPEG": (".jpg", "image/jpeg"),
            "PNG": (".png", "image/png"),
            "GIF": (".gif", "image/gif"),
            "WEBP": (".webp", "image/webp"),
        }
        return format_to_ext[image_format]

    @staticmethod
    async def _upload_user_image(
        *,
        file: UploadFile,
        user_id: int,
        db: AsyncSession,
        s3: object,
        field_name: str,
        key_prefix: str,
        max_size_mb: int,
    ) -> User:
        content_type = file.content_type or ""
        if not content_type.startswith("image/"):
            raise HTTPException(status_code=400, detail="Only image files are allowed")

        content = await file.read()
        if len(content) > max_size_mb * 1024 * 1024:
            raise HTTPException(
                status_code=400, detail=f"File size exceeds {max_size_mb}MB"
            )

        # Decoder is the only source of truth for ext/content-type.
        # Client-supplied filename and Content-Type header are ignored.
        ext, canonical_content_type = ProfileService._validate_image_bytes(
            content, {"JPEG", "PNG", "GIF", "WEBP"}
        )

        object_key = f"{key_prefix}/{uuid.uuid4()}{ext}"
        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
        if user is None:
            raise HTTPException(status_code=404, detail="User not found")

        old_key = normalize_image_key(
            user.avatar if field_name == "avatar" else user.banner
        )

        try:
            await run_in_threadpool(
                s3.put_object,  # type: ignore[attr-defined]
                Bucket=settings.BUCKET_NAME,
                Key=object_key,
                Body=content,
                ContentType=canonical_content_type,
            )
        except Exception as s3_error:
            logger.error("S3 upload failed: %s", s3_error)
            raise HTTPException(
                status_code=503, detail="File upload service unavailable"
            )

        try:
            await db.execute(
                update(User)
                .where(User.id == user_id)
                .values(**{field_name: object_key})
            )
            await db.flush()
            await db.commit()
            await db.refresh(user)
        except SQLAlchemyError:
            await db.rollback()
            try:
                await run_in_threadpool(
                    s3.delete_object,  # type: ignore[attr-defined]
                    Bucket=settings.BUCKET_NAME,
                    Key=object_key,
                )
            except Exception as cleanup_error:
                # Schedule async reconciliation so orphan objects do not pile up
                # in S3 when both the DB write and the immediate cleanup fail.
                logger.warning(
                    "Failed to delete uploaded object %s after DB error: %s",
                    object_key,
                    cleanup_error,
                )
                from app.tasks.async_utils import schedule_orphan_s3_cleanup

                schedule_orphan_s3_cleanup(object_key)
            raise HTTPException(status_code=500, detail="Failed to update user profile")

        if old_key and old_key != object_key:
            try:
                await run_in_threadpool(
                    s3.delete_object,  # type: ignore[attr-defined]
                    Bucket=settings.BUCKET_NAME,
                    Key=old_key,
                )
            except Exception as delete_error:
                logger.warning(
                    "Failed to delete old object %s: %s", old_key, delete_error
                )

        return user

    @staticmethod
    async def upload_avatar(
        file: UploadFile, user_id: int, db: AsyncSession, s3: object
    ):
        return await ProfileService._upload_user_image(
            file=file,
            user_id=user_id,
            db=db,
            s3=s3,
            field_name="avatar",
            key_prefix="avatars",
            max_size_mb=5,
        )

    @staticmethod
    async def upload_banner(
        file: UploadFile, user_id: int, db: AsyncSession, s3: object
    ):
        return await ProfileService._upload_user_image(
            file=file,
            user_id=user_id,
            db=db,
            s3=s3,
            field_name="banner",
            key_prefix="banners",
            max_size_mb=10,
        )
