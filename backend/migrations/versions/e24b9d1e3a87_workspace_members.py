"""workspace members: who may open a workspace (empty = the whole organization)

Revision ID: e24b9d1e3a87
Revises: e23a8c0d2f76
Create Date: 2026-12-26

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'e24b9d1e3a87'
down_revision: Union[str, Sequence[str], None] = 'e23a8c0d2f76'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('workspaces', sa.Column('members', sa.JSON(), server_default='[]', nullable=False))


def downgrade() -> None:
    with op.batch_alter_table('workspaces') as batch:  # SQLite cannot drop a column in place
        batch.drop_column('members')
