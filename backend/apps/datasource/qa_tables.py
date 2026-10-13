from sqlalchemy import MetaData, Table, Column, String, BigInteger, JSON

metadata = MetaData()
cases = Table('business_qa_case', metadata,
    Column('id', String(32), primary_key=True),
    Column('workspace_id', BigInteger, nullable=False),
    Column('datasource_id', BigInteger, nullable=False, index=True),
    Column('config', JSON, nullable=False),
    Column('updated_at', String(32), nullable=False))
runs = Table('business_qa_run', metadata,
    Column('id', String(32), primary_key=True),
    Column('case_id', String(32), nullable=False, index=True),
    Column('workspace_id', BigInteger, nullable=False),
    Column('datasource_id', BigInteger, nullable=False),
    Column('created_at', String(32), nullable=False),
    Column('result', JSON, nullable=False))
