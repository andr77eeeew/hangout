"""drop user telegram id

Revision ID: b7c8d9e0f1a2
Revises: a6b7c8d9e0f1
Create Date: 2026-06-06 18:00:00.000000

"""

from alembic import op
import sqlalchemy as sa


revision = "b7c8d9e0f1a2"
down_revision = "a6b7c8d9e0f1"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'users_telegram_id_key'
            ) THEN
                ALTER TABLE users DROP CONSTRAINT users_telegram_id_key;
            END IF;
        END $$;
        """
    )
    op.drop_column("users", "telegram_id")


def downgrade():
    op.add_column(
        "users", sa.Column("telegram_id", sa.String(length=255), nullable=True)
    )
    op.create_unique_constraint("users_telegram_id_key", "users", ["telegram_id"])
