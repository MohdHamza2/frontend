"""identity: sign-on providers per organization, groups, SCIM

Downgrading drops the configured providers and the groups; accounts stay, with the role they have at that moment.

Revision ID: e22f7b9c1e65
Revises: e21e6a8b0d54
Create Date: 2026-12-24 09:00:00

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'e22f7b9c1e65'
down_revision: Union[str, Sequence[str], None] = 'e21e6a8b0d54'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'identity_providers',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('org_id', sa.Integer(), sa.ForeignKey('orgs.id', ondelete='CASCADE'), nullable=False),
        sa.Column('kind', sa.String(length=10), nullable=False),
        sa.Column('label', sa.String(length=100), nullable=False),
        sa.Column('config', sa.JSON(), nullable=False),
        sa.Column('secret', sa.Text(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False),
        sa.Column('created', sa.DateTime(timezone=True), nullable=False),
        sqlite_autoincrement=True,  # an id is part of the address registered at the provider: never reused
    )
    op.create_index(op.f('ix_identity_providers_org_id'), 'identity_providers', ['org_id'])
    op.create_table(
        'groups',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('org_id', sa.Integer(), sa.ForeignKey('orgs.id', ondelete='CASCADE'), nullable=False),
        sa.Column('name', sa.String(length=200), nullable=False),
        sa.Column('external_id', sa.String(length=200), nullable=False, server_default=''),
        sa.Column('created', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('org_id', 'name', name='uq_groups_org_name'),
        sqlite_autoincrement=True,  # a directory keeps a group's id: never reused
    )
    op.create_index(op.f('ix_groups_org_id'), 'groups', ['org_id'])
    op.add_column('orgs', sa.Column('identity', sa.JSON(), nullable=True))
    op.add_column('users', sa.Column('groups', sa.JSON(), nullable=True))
    op.add_column('users', sa.Column('external_id', sa.String(length=200), nullable=False, server_default=''))
    op.add_column('users', sa.Column('deprovisioned', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('users', 'deprovisioned')
    op.drop_column('users', 'external_id')
    op.drop_column('users', 'groups')
    op.drop_column('orgs', 'identity')
    op.drop_index(op.f('ix_groups_org_id'), table_name='groups')
    op.drop_table('groups')
    op.drop_index(op.f('ix_identity_providers_org_id'), table_name='identity_providers')
    op.drop_table('identity_providers')
