from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.notification_preferences import NotificationPreferences
from app.schemas.notifications import NotificationPreferencesUpdate


class NotificationPreferencesService:
    @staticmethod
    async def get_preferences(
        user_id: int, db: AsyncSession
    ) -> NotificationPreferences:
        result = await db.execute(
            select(NotificationPreferences).where(
                NotificationPreferences.user_id == user_id
            )
        )
        prefs = result.scalar_one_or_none()
        if prefs is None:
            prefs = NotificationPreferences(
                user_id=user_id,
                membership_updates=True,
                activity_reminders=True,
                tag_subscriptions=True,
                report_updates=True,
            )
            db.add(prefs)
            await db.flush()
            await db.commit()
            await db.refresh(prefs)
        return prefs

    # Whitelist of preference fields the API may toggle. Mirrors the schema
    # — used to avoid ever calling setattr() with a key the client invented.
    _ALLOWED_FIELDS = frozenset(
        {
            "membership_updates",
            "activity_reminders",
            "tag_subscriptions",
            "report_updates",
        }
    )

    @staticmethod
    async def update_preferences(
        user_id: int, data: NotificationPreferencesUpdate, db: AsyncSession
    ) -> NotificationPreferences:
        prefs = await NotificationPreferencesService.get_preferences(user_id, db)
        update_data = data.model_dump(exclude_unset=True)
        for key, value in update_data.items():
            if value is None:
                continue
            if key in NotificationPreferencesService._ALLOWED_FIELDS:
                setattr(prefs, key, value)
        await db.flush()
        await db.commit()
        await db.refresh(prefs)
        return prefs
