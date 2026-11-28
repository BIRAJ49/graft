"""Apply a versioned reference schema in Alembic's transaction."""

from hashlib import sha256

from alembic import op
from sqlalchemy import text

from services.api.config import ROOT


def apply_reference(filename, checksum):
    source = (ROOT / "docs" / filename).read_bytes()
    if sha256(source).hexdigest() != checksum:
        raise RuntimeError(f"Reference SQL for this migration changed: {filename}")

    lines = source.decode().splitlines()
    begin = lines.index("BEGIN;")
    if lines[-1] != "COMMIT;":
        raise RuntimeError(f"Missing outer transaction in {filename}")
    sql = "\n".join(lines[begin + 1:-1])
    bind = op.get_bind()
    with bind.connection.driver_connection.cursor() as cursor:
        cursor.execute(sql, prepare=False)
    bind.execute(text("SET LOCAL search_path TO public, pg_catalog"))


def require_separate_database(other_schema):
    if op.get_bind().scalar(text("SELECT to_regnamespace(:schema)"), {"schema": other_schema}):
        raise RuntimeError("The cell and directory migrations require separate databases")
