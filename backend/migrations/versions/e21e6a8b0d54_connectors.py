"""connectors

Downgrading drops the connectors with their settings and stored credentials; the documents they brought in stay.

Revision ID: e21e6a8b0d54
Revises: e20d5f7a9c43
Create Date: 2026-12-23 12:00:00

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'e21e6a8b0d54'
down_revision: Union[str, Sequence[str], None] = 'e20d5f7a9c43'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'connectors',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('org_id', sa.Integer(), sa.ForeignKey('orgs.id', ondelete='CASCADE'), nullable=False),
        sa.Column('workspace_id', sa.Integer(), sa.ForeignKey('workspaces.id', ondelete='CASCADE'), nullable=False),
        sa.Column('kind', sa.String(length=20), nullable=False),
        sa.Column('name', sa.String(length=200), nullable=False),
        sa.Column('config', sa.JSON(), nullable=False),
        sa.Column('secret', sa.Text(), nullable=False),
        sa.Column('acl', sa.JSON(), nullable=False),
        sa.Column('interval_minutes', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('error', sa.Text(), nullable=False),
        sa.Column('stats', sa.JSON(), nullable=False),
        sa.Column('last_sync', sa.DateTime(timezone=True), nullable=True),
        sa.Column('next_sync', sa.DateTime(timezone=True), nullable=True),
        sa.Column('locked_until', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_by', sa.Integer(), nullable=False),
        sa.Column('created', sa.DateTime(timezone=True), nullable=False),
        sqlite_autoincrement=True,  # ids are never reused
    )
    op.create_index('ix_connectors_org_id', 'connectors', ['org_id'])
    op.create_index('ix_connectors_workspace_id', 'connectors', ['workspace_id'])
    op.create_index('ix_connectors_next_sync', 'connectors', ['next_sync'])
    # a document a connector brought in: which connector, the item's id at the source, the revision that was fetched
    op.add_column('documents', sa.Column('connector_id', sa.Integer(), nullable=True))
    op.add_column('documents', sa.Column('external_id', sa.String(length=600), server_default='', nullable=False))
    op.add_column('documents', sa.Column('external_rev', sa.String(length=200), server_default='', nullable=False))
    op.create_index('ix_documents_connector_id', 'documents', ['connector_id'])


def downgrade() -> None:
    op.drop_index('ix_documents_connector_id', table_name='documents')
    op.drop_column('documents', 'external_rev')
    op.drop_column('documents', 'external_id')
    op.drop_column('documents', 'connector_id')
    op.drop_table('connectors')
