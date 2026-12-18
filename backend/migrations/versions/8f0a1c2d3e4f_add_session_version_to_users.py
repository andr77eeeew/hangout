"""add session version to users

Revision ID: 8f0a1c2d3e4f
Revises: 117d550df876
Create Date: 2026-06-04 16:20:00.000000

"""

from alembic import op
import sqlalchemy as sa


revision = "8f0a1c2d3e4f"
down_revision = "117d550df876"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "users",
        sa.Column(
            "session_version",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )


def downgrade():
    op.drop_column("users", "session_version")
