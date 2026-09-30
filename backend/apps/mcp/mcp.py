# Author: Junjun
# Date: 2025/7/1
import json
import base64
import tempfile
from pathlib import Path
from datetime import timedelta
from typing import Optional

import jwt
from fastapi import HTTPException, status, APIRouter
# from fastapi.security import OAuth2PasswordBearer
from jwt.exceptions import InvalidTokenError
from pydantic import ValidationError, BaseModel, Field
from sqlmodel import select

from apps.chat.api.chat import create_chat, question_answer_inner
from apps.chat.models.chat_model import ChatMcp, CreateChat, ChatStart, McpQuestion, McpAssistant, ChatQuestion, \
    ChatFinishStep, McpDs, ChatToken, WsMcp
from apps.datasource.crud.datasource import get_datasource_list
from apps.system.crud.aimodel_manage import get_ai_model_list_by_workspace
from apps.system.crud.user import authenticate, user_ws_options
from apps.system.crud.user import get_db_user
from apps.system.models.system_model import UserWsModel
from apps.system.models.user import UserModel
from apps.system.schemas.system_schema import BaseUserDTO, AssistantHeader
from apps.system.schemas.system_schema import UserInfoDTO
from common.audit.models.log_model import OperationType, OperationModules
from common.audit.schemas.logger_decorator import LogConfig, system_log
from common.audit.schemas.request_context import RequestContext
from common.core import security
from common.core.config import settings
from common.core.deps import SessionDep, Trans
from common.core.schemas import TokenPayload, XOAuth2PasswordBearer, Token
from common.core.security import create_access_token
from apps.mcp.sales_access import SalesAccessDenied, authorize_sales_member
from apps.mcp.sales_gateway import (DEFAULT_POLICY, DEFAULT_STATE, ScopeStore, SalesContext,
                                    verify_delegation, may_reuse_chat)
from apps.sales.policy import get_policy, UnifiedSalesContext
from apps.sales.conversations import account_user, WecomSalesContext
from apps.sales.notices import failure_response, MESSAGES

reusable_oauth2 = XOAuth2PasswordBearer(
    tokenUrl=f"{settings.API_V1_STR}/login/access-token"
)

router = APIRouter(tags=["mcp"], prefix="/mcp")


class WecomSalesRequest(BaseModel):
    token: str
    userid: str
    oid: str
    datasource_id: int
    question: str = ""
    chat_id: Optional[int] = None
    custom_model: str = ""
    return_img: bool = True
    timestamp: int
    nonce: str
    signature: str = Field(repr=False)


def wecom_authority(session, req, action):
    store = ScopeStore(settings.WECOM_SCOPE_STATE_FILE or DEFAULT_STATE)
    policy_path = Path(settings.WECOM_SALES_ACCESS_FILE or DEFAULT_POLICY)
    verify_delegation(settings.WECOM_SCOPE_KEY, action,
                      req.model_dump(exclude={"signature"}), req.signature, store)
    user = get_user(session, req.token)
    # Current scoped dataset is a service-account integration. Do not silently
    # bypass a non-admin SQLBot account's existing native row/column policies.
    if not user.isAdmin:
        raise SalesAccessDenied("当前销售权限接入需使用配置的 SQLBot 管理服务账号")
    scope = get_policy().authorize(req.datasource_id, userid=req.userid, channel='wecom')
    return user, scope, store, policy_path


@router.post("/mcp_wecom_scope", operation_id="mcp_wecom_scope")
async def wecom_scope(session: SessionDep, req: WecomSalesRequest):
    try:
        _, scope, _, _ = wecom_authority(session, req, "scope")
        return {"authorized": True, "scope_id": scope.fingerprint,
                "organizations": "all" if scope.org_ids is None else list(scope.org_ids)}
    except SalesAccessDenied:
        return {"authorized": False, "error": "sales_access_denied"}


async def private_chart(result):
    """Return PNG inline to the authenticated caller, never via public /images/."""
    import httpx
    chart = result.get("chart") or {}
    if chart.get("type") not in ("bar", "column", "line", "pie"):
        return
    image_dir = Path(settings.WECOM_SCOPE_STATE_FILE or DEFAULT_STATE).parent / "private-images"
    image_dir.mkdir(parents=True, exist_ok=True)
    fd, path = tempfile.mkstemp(suffix=".png", prefix="sqlbot-private-", dir=image_dir)
    import os
    os.close(fd)
    try:
        axes = []
        spec = chart.get("axis") or {}
        for role in ("x", "y", "series"):
            values = spec.get(role) or []
            if isinstance(values, dict):
                values = [values]
            axes.extend({"name": v.get("name"), "value": v["value"], "type": role}
                        for v in values if isinstance(v, dict) and v.get("value"))
        body = {"type": chart["type"], "axis": json.dumps(axes),
                "data": json.dumps((result.get("data") or {}).get("data", []), ensure_ascii=False),
                "path": path, "title": result.get("title")}
        async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
            response = await client.post(settings.MCP_IMAGE_HOST, json=body)
            response.raise_for_status()
        file = Path(path)
        if not 0 < file.stat().st_size <= 10 * 1024 * 1024:
            raise ValueError("invalid_private_image_size")
        raw = file.read_bytes()
        if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("invalid_private_image")
        result["image_base64"] = base64.b64encode(raw).decode("ascii")
    finally:
        Path(path).unlink(missing_ok=True)


@router.post("/mcp_wecom_question", operation_id="mcp_wecom_question")
async def wecom_question(session: SessionDep, trans: Trans, req: WecomSalesRequest):
    from apps.chat.models.chat_model import Chat
    from apps.datasource.models.datasource import CoreDatasource
    try:
        user, scope, store, policy_path = wecom_authority(session, req, "question")
        # Quick commands can address stored analysis records; keep the scoped
        # entry point on the validated, fresh SQL path only.
        if any(command in req.question.lower() for command in ("/analysis", "/predict", "/regenerate")):
            raise SalesAccessDenied("组织权限模式暂不支持快捷分析或重新生成指令")
        ws = await user_ws_options(session, user.id, trans)
        if req.oid not in {str(w.id) for w in ws}:
            raise SalesAccessDenied("无权访问指定工作空间")
        user.oid = int(req.oid)
        ds = session.get(CoreDatasource, scope.datasource_id)
        if not ds or ds.oid != user.oid or ds.type.lower() != "sqlserver":
            raise SalesAccessDenied("销售权限数据源配置无效")
        available = get_datasource_list(session=session, user=user)
        if not any(item.id == ds.id for item in available):
            raise SalesAccessDenied("账号无权访问销售数据源")
        policy = get_policy()
        # The admin token authenticates the bridge, not the author of the question.
        owner_id = policy.wecom_owner(scope, user.id)
        user = account_user(session, owner_id, ds.oid)
        candidate_id = req.chat_id
        previous = policy.binding(candidate_id) if candidate_id is not None else None
        if previous and previous['userid'] == scope.userid and (
                previous['sqlbot_user'] != user.id or previous['fingerprint'] != scope.fingerprint):
            candidate_id = None  # A rebind/revocation must start a fresh history.
        if policy.reusable(candidate_id, user.id, scope, 'wecom'):
            c = session.get(Chat, candidate_id)
            if not c or c.create_by != user.id or c.oid != user.oid or c.datasource != ds.id:
                raise SalesAccessDenied("销售会话归属无效")
        else:
            c = create_chat(session, user, CreateChat(origin=1, datasource=ds.id), False)
            policy.bind(c.id, user.id, scope, 'wecom')
        ctx = WecomSalesContext(scope, user.id, c.id, 'wecom', policy)
        ctx.validate(ds.id)
        question = ChatMcp(token=req.token, chat_id=c.id, question=req.question,
                           datasource_id=ds.id, custom_model=req.custom_model)
        question._sales_context = ctx
        response = await question_answer_inner(session, user, question, in_chat=False,
                                               stream=False, return_img=False)
        result = json.loads(response.body)
        ctx.validate(ds.id)
        result['chat_id'] = c.id
        if result.get("success") is not True:
            if result.get('error') in MESSAGES and result.get('notice'):
                return result
            return failure_response(code='sales_query_failed')
        if req.return_img:
            try:
                await private_chart(result)
            except Exception:
                result["image_error"] = "private_chart_unavailable"
        ctx.validate(ds.id)
        result["chat_id"] = c.id
        result["scope_id"] = scope.fingerprint
        return result
    except SalesAccessDenied as exc:
        return failure_response(exc)


@router.post("/access_token", operation_id="access_token")
async def access_token(session: SessionDep, chat: ChatToken):
    user: BaseUserDTO = authenticate(session=session, account=chat.username, password=chat.password)
    if not user:
        raise HTTPException(status_code=400, detail="Incorrect account or password")

    if not user.oid or user.oid == 0:
        raise HTTPException(status_code=400, detail="No associated workspace, Please contact the administrator")
    access_token_expires = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    user_dict = user.to_dict()
    t = Token(access_token=create_access_token(
        user_dict, expires_delta=access_token_expires
    ))
    # c = create_chat(session, user, CreateChat(origin=1), False)
    return {"access_token": t.access_token}


def get_user(session: SessionDep, token: str):
    try:
        payload = jwt.decode(
            token, settings.SECRET_KEY, algorithms=[security.ALGORITHM]
        )
        token_data = TokenPayload(**payload)
    except (InvalidTokenError, ValidationError):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Could not validate credentials",
        )
    # session_user = await get_user_info(session=session, user_id=token_data.id)

    db_user: UserModel = get_db_user(session=session, user_id=token_data.id)
    session_user = UserInfoDTO.model_validate(db_user.model_dump())
    session_user.isAdmin = session_user.id == 1 and session_user.account == 'admin'
    session_user.language = 'zh-CN'
    if session_user.isAdmin:
        session_user = session_user
    ws_model: UserWsModel = session.exec(
        select(UserWsModel).where(UserWsModel.uid == session_user.id, UserWsModel.oid == session_user.oid)).first()
    session_user.weight = ws_model.weight if ws_model else -1

    session_user = UserInfoDTO.model_validate(session_user)
    if not session_user:
        raise HTTPException(status_code=404, detail="User not found")

    if session_user.status != 1:
        raise HTTPException(status_code=400, detail="Inactive user")
    return session_user


@router.post("/mcp_start", operation_id="mcp_start")
@system_log(LogConfig(
    operation_type=OperationType.CREATE,
    module=OperationModules.CHAT,
    result_id_expr="id",
    save_on_success_only=True
))
async def mcp_start(session: SessionDep, trans: Trans, chat: ChatStart):
    res_token = None
    user = None
    if chat.token:
        res_token = chat.token
        user = get_user(session, chat.token)
    else:
        user = authenticate(session=session, account=chat.username, password=chat.password)
        if not user:
            raise HTTPException(status_code=400, detail="Incorrect account or password")

        if not user.oid or user.oid == 0:
            raise HTTPException(status_code=400, detail="No associated workspace, Please contact the administrator")
        access_token_expires = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
        user_dict = user.to_dict()
        t = Token(access_token=create_access_token(
            user_dict, expires_delta=access_token_expires
        ))
        res_token = t.access_token

    if chat.oid:
        w_list = await user_ws_options(session, user.id, trans)
        oid_list = [item.id for item in w_list]
        if int(chat.oid) not in oid_list:
            raise HTTPException(status_code=400, detail="The current user is not in the selected workspace")

        user.oid = int(chat.oid)

    request = RequestContext.get_request()
    request.state.current_user = user

    c = create_chat(session, user, CreateChat(origin=1), False)
    return {"access_token": res_token, "chat_id": c.id}


@router.post("/mcp_ws_list", operation_id="mcp_ws_list")
async def ws_list(session: SessionDep, trans: Trans, token: str):
    session_user = get_user(session, token)
    return await user_ws_options(session, session_user.id, trans)


@router.post("/mcp_ds_list", operation_id="mcp_datasource_list")
async def datasource_list(session: SessionDep, trans: Trans, mcp_ds: McpDs):
    session_user = get_user(session, mcp_ds.token)
    if mcp_ds.oid:
        w_list = await user_ws_options(session, session_user.id, trans)
        oid_list = [item.id for item in w_list]
        if int(mcp_ds.oid) not in oid_list:
            raise HTTPException(status_code=400, detail="The current user is not in the selected workspace")

        session_user.oid = int(mcp_ds.oid)
    ds_list = get_datasource_list(session=session, user=session_user)
    result = []
    for item in ds_list:
        dic = item.__dict__
        dic.pop('embedding', None)
        dic.pop('table_relation', None)
        dic.pop('recommended_config', None)
        dic.pop('configuration', None)
        result.append(dic)
    return result


@router.post("/mcp_model_list", operation_id="mcp_model_list")
async def get_model_by_ws(session: SessionDep, mcp_oid: WsMcp):
    return get_ai_model_list_by_workspace(session, int(mcp_oid.oid), False)


@router.post("/mcp_question", operation_id="mcp_question")
async def mcp_question(session: SessionDep, trans: Trans, chat: McpQuestion):
    session_user = get_user(session, chat.token)
    lang = chat.lang
    if lang in ["zh-CN", "zh-TW", "en", "ko-KR", "th-TH"]:
        session_user.language = lang
    # if chat.oid:
    #     w_list = await user_ws_options(session, session_user.id, trans)
    #     oid_list = [item.id for item in w_list]
    #     if int(chat.oid) not in oid_list:
    #         raise HTTPException(status_code=400, detail="The current user is not in the selected workspace")
    #
    #     session_user.oid = int(chat.oid)
    ds_id: Optional[int] = None
    if chat.datasource_id:
        if isinstance(chat.datasource_id, str):
            if chat.datasource_id.strip() == "":
                ds_id = None
            else:
                try:
                    ds_id = int(chat.datasource_id.strip())
                except ValueError:
                    raise HTTPException(status_code=400, detail="Invalid datasource ID")
        elif isinstance(chat.datasource_id, int):
            ds_id = chat.datasource_id
        else:
            raise HTTPException(status_code=400, detail="Invalid datasource ID")

    mcp_chat = ChatMcp(token=chat.token, chat_id=chat.chat_id, question=chat.question, datasource_id=ds_id,
                       custom_model=chat.custom_model)

    return await question_answer_inner(session=session, current_user=session_user, request_question=mcp_chat,
                                       in_chat=False, stream=chat.stream, return_img=chat.return_img)


# Cordys crm
@router.post("/mcp_assistant", operation_id="mcp_assistant")
async def mcp_assistant(session: SessionDep, chat: McpAssistant):
    session_user = BaseUserDTO(**{
        "id": -1, "account": 'sqlbot-mcp-assistant', "oid": 1, "assistant_id": -1, "password": '', "language": "zh-CN"
    })
    # session_user: UserModel = get_db_user(session=session, user_id=1)
    # session_user.oid = 1
    c = create_chat(session, session_user, CreateChat(origin=1), False)

    # build assistant param
    configuration = {"endpoint": chat.url}
    # authorization = [{"key": "x-de-token",
    #                 "value": "eyJ0eXAiOiJKV1QiLCJhbGciOiJIUzI1NiJ9.eyJ1aWQiOjEsIm9pZCI6MSwiZXhwIjoxNzU4NTEyMDA2fQ.3NR-pgnADLdXZtI3dXX5-LuxfGYRvYD9kkr2de7KRP0",
    #                 "target": "header"}]
    mcp_assistant_header = AssistantHeader(id=1, name='mcp_assist', domain='', type=1,
                                           configuration=json.dumps(configuration),
                                           certificate=chat.authorization)

    # assistant question
    mcp_chat = ChatQuestion(chat_id=c.id, question=chat.question)
    # ask
    return await question_answer_inner(session=session, current_user=session_user, request_question=mcp_chat,
                                       current_assistant=mcp_assistant_header,
                                       in_chat=False, stream=chat.stream, finish_step=ChatFinishStep.QUERY_DATA)
