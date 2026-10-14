"""Persist notice receipts and separate authorization from profile edits."""
from alembic import op
import sqlalchemy as sa

revision = '075_sales_notice'
down_revision = '074_business_qa'
branch_labels = None
depends_on = None


def upgrade():
    # 073 imports current metadata, so a fresh install already has these objects.
    inspector = sa.inspect(op.get_bind())
    if 'scope_revision' not in {c['name'] for c in inspector.get_columns('sales_access_member')}:
        op.add_column('sales_access_member', sa.Column('scope_revision', sa.Integer(), nullable=True))
    op.execute('UPDATE sales_access_member SET scope_revision = revision WHERE scope_revision IS NULL')
    if not inspector.has_table('sales_notice_receipt'):
        op.create_table('sales_notice_receipt',
            sa.Column('user_id', sa.BigInteger(), primary_key=True),
            sa.Column('workspace_id', sa.BigInteger(), primary_key=True),
            sa.Column('notice_key', sa.String(64), primary_key=True))


def downgrade():
    op.drop_table('sales_notice_receipt')
    op.drop_column('sales_access_member', 'scope_revision')
