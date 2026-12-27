"""How the web UI looks for a user.

Revision ID: 0010
Revises: 0009

``user_account.look``: the user's theme and light/dark choice (``PUT /api/v1/auth/me/look``),
NULL until they choose one. A plain nullable column, so no batch rebuild on SQLite: dropping and
renaming ``user_account`` would cascade into ``api_token``.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("user_account", sa.Column("look", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("user_account", "look")  # SQLite 3.35+ drops a plain column in place
