"""Sync missing RBAC ORM columns (roles.is_system, roles.updated_at, permissions.created_at).

Revision ID: 028_sync_rbac_orm_columns
Revises: 027_study_result_result_id
Create Date: 2026-12-06 17:40:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "028_sync_rbac_orm_columns"
down_revision = "027_study_result_result_id"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "roles" in existing_tables:
        role_cols = {c["name"] for c in inspector.get_columns("roles")}
        if "is_system" not in role_cols or "updated_at" not in role_cols:
            with op.batch_alter_table("roles") as batch_op:
                if "is_system" not in role_cols:
                    batch_op.add_column(
                        sa.Column(
                            "is_system",
                            sa.Boolean(),
                            nullable=False,
                            server_default=sa.false(),
                        )
                    )
                if "updated_at" not in role_cols:
                    batch_op.add_column(
                        sa.Column(
                            "updated_at",
                            sa.DateTime(timezone=True),
                            nullable=True,
                            server_default=sa.func.now(),
                        )
                    )

    if "permissions" in existing_tables:
        perm_cols = {c["name"] for c in inspector.get_columns("permissions")}
        if "created_at" not in perm_cols:
            with op.batch_alter_table("permissions") as batch_op:
                batch_op.add_column(
                    sa.Column(
                        "created_at",
                        sa.DateTime(timezone=True),
                        nullable=True,
                        server_default=sa.func.now(),
                    )
                )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "permissions" in existing_tables:
        perm_cols = {c["name"] for c in inspector.get_columns("permissions")}
        if "created_at" in perm_cols:
            with op.batch_alter_table("permissions") as batch_op:
                batch_op.drop_column("created_at")

    if "roles" in existing_tables:
        role_cols = {c["name"] for c in inspector.get_columns("roles")}
        if "updated_at" in role_cols or "is_system" in role_cols:
            with op.batch_alter_table("roles") as batch_op:
                if "updated_at" in role_cols:
                    batch_op.drop_column("updated_at")
                if "is_system" in role_cols:
                    batch_op.drop_column("is_system")
