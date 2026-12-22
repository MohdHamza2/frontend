"""eval dataset owner, index on chunks.parent_id

Revision ID: e17a4c2b9f10
Revises: e16d21790a5d
Create Date: 2026-12-22 21:20:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'e17a4c2b9f10'
down_revision: Union[str, Sequence[str], None] = 'e16d21790a5d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # existing datasets get 0: only admins can open or run them until they are saved again
    with op.batch_alter_table('eval_datasets', schema=None) as batch_op:
        batch_op.add_column(sa.Column('user_id', sa.Integer(), server_default='0', nullable=False))
    # retrieval looks up the quarantined siblings of a parent passage on every query
    with op.batch_alter_table('chunks', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_chunks_parent_id'), ['parent_id'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('chunks', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_chunks_parent_id'))
    with op.batch_alter_table('eval_datasets', schema=None) as batch_op:
        batch_op.drop_column('user_id')
