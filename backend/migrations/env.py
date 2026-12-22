"""Alembic environment: uses the app's own settings and models, so `alembic upgrade head` targets DATABASE_URL."""
from alembic import context
from sqlalchemy import create_engine

from app.config import settings
from app.db import Base

with create_engine(settings.db_url).connect() as conn:
    # render_as_batch lets SQLite apply ALTERs that it cannot do in place
    context.configure(connection=conn, target_metadata=Base.metadata, render_as_batch=True, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()
