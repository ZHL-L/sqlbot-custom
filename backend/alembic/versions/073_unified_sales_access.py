"""Persistent sales grants, identity links, audit and conversation bindings."""
from alembic import op
from apps.sales.tables import metadata

revision = '073_sales_access'
down_revision = 'f898322341a5'
branch_labels = None
depends_on = None


def upgrade():
    metadata.create_all(op.get_bind())


def downgrade():
    metadata.drop_all(op.get_bind())
