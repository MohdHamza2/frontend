"""index job status

Revision ID: e19c4e6d8b32
Revises: e18b3d5c7a21
Create Date: 2026-12-23 02:00:00

"""
from typing import Sequence, Union

from alembic import op

revision: str = 'e19c4e6d8b32'
down_revision: Union[str, Sequence[str], None] = 'e18b3d5c7a21'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # every worker thread asks for the oldest open job every second or two; without this the whole job history is scanned each time
    op.create_index('ix_jobs_status', 'jobs', ['status'])


def downgrade() -> None:
    op.drop_index('ix_jobs_status', table_name='jobs')
