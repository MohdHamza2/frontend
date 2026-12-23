"""job leases, evaluation run heartbeat

Revision ID: e18b3d5c7a21
Revises: e17a4c2b9f10
Create Date: 2026-12-23 00:10:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'e18b3d5c7a21'
down_revision: Union[str, Sequence[str], None] = 'e17a4c2b9f10'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # a job is claimed by writing the worker and a lease on its row; an expired lease means the worker died
    with op.batch_alter_table('jobs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('locked_by', sa.String(length=80), server_default='', nullable=False))
        batch_op.add_column(sa.Column('locked_until', sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column('traceparent', sa.String(length=64), server_default='', nullable=False))
    # which process runs an evaluation and when it last saved a question, so a dead replica's run can be told from a live one
    with op.batch_alter_table('eval_runs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('worker', sa.String(length=80), server_default='', nullable=False))
        batch_op.add_column(sa.Column('updated', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('eval_runs', schema=None) as batch_op:
        batch_op.drop_column('updated')
        batch_op.drop_column('worker')
    with op.batch_alter_table('jobs', schema=None) as batch_op:
        batch_op.drop_column('traceparent')
        batch_op.drop_column('locked_until')
        batch_op.drop_column('locked_by')
