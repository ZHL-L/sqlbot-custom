"""Administrator-configured question regression cases and reports."""
from alembic import op
from apps.datasource.qa_tables import metadata

revision = '074_business_qa'
down_revision = '073_sales_access'
branch_labels = None
depends_on = None


def upgrade():
    metadata.create_all(op.get_bind())


def downgrade():
    metadata.drop_all(op.get_bind())
