"""add user ban metadata

Revision ID: a6b7c8d9e0f1
Revises: 9a1b2c3d4e5f
Create Date: 2026-06-05 16:25:00.000000

"""

from alembic import op
import sqlalchemy as sa


revision = "a6b7c8d9e0f1"
down_revision = "9a1b2c3d4e5f"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "users", sa.Column("ban_reason", sa.String(length=500), nullable=True)
    )
    op.add_column(
        "users", sa.Column("banned_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "users", sa.Column("banned_until", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("users", sa.Column("banned_by_id", sa.Integer(), nullable=True))
    op.add_column(
        "users", sa.Column("unban_reason", sa.String(length=500), nullable=True)
    )
    op.add_column(
        "users", sa.Column("unbanned_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("users", sa.Column("unbanned_by_id", sa.Integer(), nullable=True))


def downgrade():
    op.drop_column("users", "unbanned_by_id")
    op.drop_column("users", "unbanned_at")
    op.drop_column("users", "unban_reason")
    op.drop_column("users", "banned_by_id")
    op.drop_column("users", "banned_until")
    op.drop_column("users", "banned_at")
    op.drop_column("users", "ban_reason")
