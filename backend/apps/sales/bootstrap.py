"""Import the existing local policy exactly once, without guessing web identities."""
from pathlib import Path
from sqlalchemy import select, insert, text
from apps.mcp.sales_access import SalesAccessPolicy, SalesAccessDenied
from apps.mcp.sales_gateway import DEFAULT_POLICY
from .tables import config, members, audit


def initialize_sales_access():
    from common.core.db import engine
    from common.core.config import settings
    from apps.datasource.models.datasource import CoreDatasource
    with engine.begin() as db:
        if db.dialect.name == 'postgresql':
            db.execute(text('SELECT pg_advisory_xact_lock(730930)'))
        if db.execute(select(config.c.id)).first():
            return
        path = Path(settings.WECOM_SALES_ACCESS_FILE or DEFAULT_POLICY)
        if not path.exists():
            return
        legacy = SalesAccessPolicy.load(path)
        ds = db.execute(select(CoreDatasource.oid, CoreDatasource.type)
                        .where(CoreDatasource.id == legacy.datasource_id)).first()
        if not ds or ds.type.lower() != 'sqlserver':
            return
        db.execute(insert(config).values(id=1, datasource_id=legacy.datasource_id, workspace_id=ds.oid))
        for userid, orgs in legacy._users.items():
            db.execute(insert(members).values(userid=userid, name=userid, web_user_id=None,
                enabled=True, web_enabled=False, wecom_enabled=True,
                organizations='all' if orgs is None else list(orgs), revision=1))
