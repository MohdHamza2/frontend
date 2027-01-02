"""grids and watches: questions asked of many documents, and questions asked again on a schedule

Revision ID: e26a7c4d9f10
Revises: e25c0f2a4b98
Create Date: 2027-01-02

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'e26a7c4d9f10'
down_revision: Union[str, Sequence[str], None] = 'e25c0f2a4b98'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _common():
    return [sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('org_id', sa.Integer(), sa.ForeignKey('orgs.id', ondelete='CASCADE'), nullable=False),
            sa.Column('workspace_id', sa.Integer(), sa.ForeignKey('workspaces.id', ondelete='CASCADE'), nullable=False),
            sa.Column('user_id', sa.Integer(), nullable=False)]


def upgrade() -> None:
    op.create_table(
        'grids', *_common(),
        sa.Column('name', sa.String(200), nullable=False),
        sa.Column('columns', sa.JSON(), nullable=False),
        sa.Column('doc_ids', sa.JSON(), nullable=False),
        sa.Column('status', sa.String(12), nullable=False),
        sa.Column('data', sa.JSON(), nullable=False),
        sa.Column('error', sa.Text(), nullable=False),
        sa.Column('created', sa.DateTime(timezone=True), nullable=False),
        sqlite_autoincrement=True,  # ids are never reused: a deleted row's background work must not land in the next one
    )
    op.create_table(
        'watches', *_common(),
        sa.Column('via', sa.String(20), nullable=False),
        sa.Column('question', sa.Text(), nullable=False),
        sa.Column('every_hours', sa.Integer(), nullable=False),
        sa.Column('active', sa.Boolean(), nullable=False),
        sa.Column('next_run', sa.DateTime(timezone=True), nullable=False),
        sa.Column('last_run', sa.DateTime(timezone=True), nullable=True),
        sa.Column('seen', sa.DateTime(timezone=True), nullable=True),
        sa.Column('fingerprint', sa.String(64), nullable=False),
        sa.Column('answer', sa.Text(), nullable=False),
        sa.Column('data', sa.JSON(), nullable=False),
        sa.Column('error', sa.Text(), nullable=False),
        sa.Column('created', sa.DateTime(timezone=True), nullable=False),
        sqlite_autoincrement=True,
    )
    for t in ('grids', 'watches'):
        for c in ('org_id', 'workspace_id', 'user_id'):
            op.create_index(f'ix_{t}_{c}', t, [c])
    op.create_index('ix_watches_next_run', 'watches', ['next_run'])


def downgrade() -> None:
    op.drop_table('watches')
    op.drop_table('grids')
