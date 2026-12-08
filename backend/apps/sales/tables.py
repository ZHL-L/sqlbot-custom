import re

from sqlalchemy import (MetaData, Table, Column, Integer, BigInteger, String,
                        Boolean, JSON, UniqueConstraint)

metadata = MetaData()
config = Table('sales_access_config', metadata,
    Column('id', Integer, primary_key=True),
    Column('datasource_id', BigInteger, nullable=False),
    Column('workspace_id', BigInteger, nullable=False))
members = Table('sales_access_member', metadata,
    Column('userid', String(256), primary_key=True),
    Column('name', String(128), nullable=False),
    Column('web_user_id', BigInteger, nullable=True, unique=True),
    Column('enabled', Boolean, nullable=False),
    Column('web_enabled', Boolean, nullable=False),
    Column('wecom_enabled', Boolean, nullable=False),
    Column('organizations', JSON, nullable=False),
    Column('revision', Integer, nullable=False),
    Column('scope_revision', Integer, nullable=True))
notice_receipts = Table('sales_notice_receipt', metadata,
    Column('user_id', BigInteger, primary_key=True),
    Column('workspace_id', BigInteger, primary_key=True),
    Column('notice_key', String(64), primary_key=True))
bindings = Table('sales_access_chat', metadata,
    Column('chat_id', BigInteger, primary_key=True),
    Column('sqlbot_user', BigInteger, nullable=False),
    Column('userid', String(256), nullable=False),
    Column('channel', String(12), nullable=False),
    Column('fingerprint', String(64), nullable=False))
audit = Table('sales_access_audit', metadata,
    Column('id', String(32), primary_key=True),
    Column('created_at', String(32), nullable=False),
    Column('actor', BigInteger, nullable=False),
    Column('userid', String(256), nullable=False),
    Column('before', JSON), Column('after', JSON, nullable=False))

# This is the initial selector catalog requested by the administrator. An
# explicit "all" grant retains its existing meaning: all current/future orgs.
ORGANIZATIONS = [
    (100101, '青岛公司'), (100102, '福州公司'), (100103, '济南公司'),
    (100137, '北京公司'), (100153, '上海公司'), (100154, '厦门公司'),
    (100155, '深圳公司'), (100156, '南京公司'), (264946, '广州公司'),
    (463217, '杭州公司'), (1545541, '成都公司'),
]


def named_organization_ids(question):
    return {oid for oid, name in ORGANIZATIONS if re.search(
        re.escape(name.removesuffix('公司')) + r'\s*(?:销售组织|分公司|公司|机构|组织)', question)}
