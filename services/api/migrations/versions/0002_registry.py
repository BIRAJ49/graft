"""Store immutable registry manifests alongside existing references."""
from alembic import op

revision = "0002_registry"
down_revision = "0001_cell"
branch_labels = None
depends_on = None

def upgrade():
    op.execute("ALTER TABLE graft.package_policy ADD COLUMN manifest jsonb")
    op.execute("ALTER TABLE graft.build_profile ADD COLUMN manifest jsonb")
