"""health reports: a kept knowledge health report per workspace

Revision ID: e25c0f2a4b98
Revises: e24b9d1e3a87
Create Date: 2026-12-26

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'e25c0f2a4b98'
down_revision: Union[str, Sequence[str], None] = 'e24b9d1e3a87'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'health_reports',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('org_id', sa.Integer(), sa.ForeignKey('orgs.id', ondelete='CASCADE'), nullable=False),
        sa.Column('workspace_id', sa.Integer(), sa.ForeignKey('workspaces.id', ondelete='CASCADE'), nullable=False),
        sa.Column('status', sa.String(12), nullable=False),
        sa.Column('data', sa.JSON(), nullable=False),
        sa.Column('error', sa.Text(), nullable=False),
        sa.Column('created', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('ix_health_reports_org_id', 'health_reports', ['org_id'])
    op.create_index('ix_health_reports_workspace_id', 'health_reports', ['workspace_id'])


def downgrade() -> None:
    op.drop_table('health_reports')
