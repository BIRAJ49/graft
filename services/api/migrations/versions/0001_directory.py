"""Apply the initial directory reference schema."""

from services.api.migrate import apply_reference, require_separate_database

revision = "0001_directory"
down_revision = None
branch_labels = ("directory",)
depends_on = None


def upgrade():
    require_separate_database("graft")
    apply_reference("directory.sql", "0f334ce6bf6fba95a27a8499e0c7ee92d6716ded3925a16fd81cc2d4e206b3fd")
