from os import environ

from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from services.api.config import postgres_url

url = context.config.attributes.get("database_url") or environ["GRAFT_MIGRATION_DATABASE_URL"]
if context.is_offline_mode():
    raise RuntimeError("Run the SQL-first migration against a PostgreSQL database")

engine = create_engine(postgres_url(url), poolclass=NullPool)
try:
    with engine.connect() as connection:
        context.configure(connection=connection, version_table_schema="public")
        with context.begin_transaction():
            context.run_migrations()
finally:
    engine.dispose()
