"""Migrate both databases and enroll the explicitly local API fixtures."""

import argparse
from os import environ

from alembic import command
from alembic.config import Config as AlembicConfig
from psycopg import sql
from sqlalchemy import create_engine

from services.api.config import ROOT, postgres_url
from services.api.database import execute
from services.api.fixtures import seed_fixtures


def upgrade(url, branch):
    config = AlembicConfig(str(ROOT / "alembic.ini"))
    config.attributes["database_url"] = url
    command.upgrade(config, f"{branch}@head")


def migrate_databases():
    cell_url = environ["GRAFT_MIGRATION_DATABASE_URL"]
    directory_url = environ["GRAFT_DIRECTORY_MIGRATION_URL"]
    if postgres_url(cell_url) == postgres_url(directory_url):
        raise ValueError("The cell and directory databases must be separate")
    upgrade(cell_url, "cell")
    upgrade(directory_url, "directory")


def seed_local():
    if environ.get("GRAFT_ENVIRONMENT") != "development":
        raise RuntimeError("Fixture seeding requires GRAFT_ENVIRONMENT=development")
    runtime = environ.get("GRAFT_DEV_RUNTIME_ROLE", "graft_app")
    engine = create_engine(postgres_url(environ["GRAFT_MIGRATION_DATABASE_URL"]))
    try:
        with engine.begin() as conn:
            permitted = execute(
                conn,
                """
                SELECT rolcanlogin AND NOT (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication)
                FROM pg_roles WHERE rolname=:runtime
                """,
                runtime=runtime,
            ).scalar_one_or_none()
            if not permitted:
                raise RuntimeError("Fixture seeding requires a limited database login role")
            seed_fixtures(conn)
            with conn.connection.driver_connection.cursor() as cursor:
                cursor.execute(sql.SQL("GRANT graft_command TO {}").format(sql.Identifier(runtime)))
    finally:
        engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("migrate", "seed", "bootstrap"))
    args = parser.parse_args()
    if args.command in {"seed", "bootstrap"} and environ.get("GRAFT_ENVIRONMENT") != "development":
        parser.error("Fixture seeding requires GRAFT_ENVIRONMENT=development")
    if args.command in {"migrate", "bootstrap"}:
        migrate_databases()
    if args.command in {"seed", "bootstrap"}:
        seed_local()


if __name__ == "__main__":
    main()
