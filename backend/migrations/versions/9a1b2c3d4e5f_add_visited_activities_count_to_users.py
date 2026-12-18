"""add visited activities count to users

Revision ID: 9a1b2c3d4e5f
Revises: 8f0a1c2d3e4f
Create Date: 2026-06-04 18:25:00.000000

"""

from alembic import op
import sqlalchemy as sa


revision = "9a1b2c3d4e5f"
down_revision = "8f0a1c2d3e4f"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "users",
        sa.Column(
            "visited_activities_count",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )


def downgrade():
    op.drop_column("users", "visited_activities_count")
