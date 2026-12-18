"""fix_tags_identity

Revision ID: 3d6a5a9a9fd3
Revises: 1293d68a626b
Create Date: 2026-06-03 16:09:25.995467

"""

from alembic import op


# revision identifiers, used by Alembic.
revision = "3d6a5a9a9fd3"
down_revision = "1293d68a626b"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("CREATE SEQUENCE IF NOT EXISTS tags_id_seq OWNED BY tags.id")
    op.execute("ALTER TABLE tags ALTER COLUMN id SET DEFAULT nextval('tags_id_seq')")
    op.execute(
        "SELECT setval('tags_id_seq', COALESCE((SELECT MAX(id) FROM tags), 0) + 1, false)"
    )


def downgrade():
    op.execute("ALTER TABLE tags ALTER COLUMN id DROP DEFAULT")
    op.execute("DROP SEQUENCE IF EXISTS tags_id_seq")
