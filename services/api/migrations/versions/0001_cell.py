"""Apply the initial cell reference schema."""

from services.api.migrate import apply_reference, require_separate_database

revision = "0001_cell"
down_revision = None
branch_labels = ("cell",)
depends_on = None


def upgrade():
    require_separate_database("graft_directory")
    apply_reference("schema.sql", "10f4590c3cc0b33e798468a852370c22aae36cdbdb142127da42b2c9ab67abfd")
    apply_reference("production.sql", "72fe26c19f01c6440174070cc76d847fe8883e611055ddfb0013fe43c0c61562")
    apply_reference("runtime-grants.sql", "6dd9972fcba64e38514890debaf7ff61b7127225b6483d40d67087372349a958")
