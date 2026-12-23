"""user sso subject

Revision ID: e20d5f7a9c43
Revises: e19c4e6d8b32
Create Date: 2026-12-23 04:00:00

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'e20d5f7a9c43'
down_revision: Union[str, Sequence[str], None] = 'e19c4e6d8b32'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # the identity ("issuer subject") an account signs in with through single sign-on; empty for accounts that never have
    op.add_column('users', sa.Column('sso_subject', sa.String(length=400), server_default='', nullable=False))


def downgrade() -> None:
    op.drop_column('users', 'sso_subject')
