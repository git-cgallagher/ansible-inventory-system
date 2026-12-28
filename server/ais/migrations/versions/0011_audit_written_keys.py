"""Audit by key finds the rows that wrote many variables at once (issue #42).

Revision ID: 0011
Revises: 0010

``audit.record`` now lists the variables an ``import``, ``node.create``, ``node.delete`` or
``node.restore`` row set or removed in ``audit_key``, as profile rows do since 0009. This
fills them in for the rows that exist, from the value rows each one's revision opened or closed
(``audit.written_keys``). Data only: the downgrade removes them again.
"""
from __future__ import annotations

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

_NEW = "NOT EXISTS (SELECT 1 FROM audit_key k WHERE k.audit_id = a.id AND k.key = {key})"
# At the row's node (its target) and below: ``.`` is the path separator.
_BELOW = "(n.path = t.path OR substr(n.path, 1, length(t.path) + 1) = t.path || '.')"


def upgrade() -> None:
    for column in ("created_rev", "deleted_rev"):
        for table in ("node_variable", "profile_variable"):
            op.execute(
                f"INSERT INTO audit_key (audit_id, key) SELECT DISTINCT a.id, v.key FROM audit_log a JOIN {table} v ON v.{column} = a.revision "
                f"WHERE a.action = 'import' AND {_NEW.format(key='v.key')}"
            )
    for actions, column in (("'node.create', 'node.restore'", "created_rev"), ("'node.delete'", "deleted_rev")):
        op.execute(
            "INSERT INTO audit_key (audit_id, key) SELECT DISTINCT a.id, v.key FROM audit_log a "
            "JOIN node t ON t.id = CAST(a.target_id AS INTEGER) "
            f"JOIN node n ON n.{column} = a.revision AND {_BELOW} "
            f"JOIN node_variable v ON v.node_id = n.id AND v.{column} = a.revision "
            f"WHERE a.target_type = 'node' AND a.action IN ({actions}) AND {_NEW.format(key='v.key')}"
        )


def downgrade() -> None:
    op.execute("DELETE FROM audit_key WHERE audit_id IN (SELECT id FROM audit_log WHERE action IN ('import', 'node.create', 'node.restore', 'node.delete'))")
