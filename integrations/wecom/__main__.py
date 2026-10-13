import argparse
import asyncio
import logging
from logging.handlers import RotatingFileHandler
import sys

from .config import Config, ROOT
from .diagnostics import error_message
from .identity import IdentityError, IdentityResolver, identity_hint
from .mcp_client import SQLBot
from .state import State, single_instance

LOG = logging.getLogger("sqlbot.wecom")


class QuietSDKLogger:
    # SDK logs can contain complete frames. App logs only lifecycle and error types.
    def debug(self, message, *args):
        pass

    info = debug
    warn = debug
    error = debug


async def run_connection(config, state):
    sdk_dir = ROOT / ".tools/wecom-sdk"
    if sdk_dir.is_dir():
        sys.path.insert(0, str(sdk_dir))
    try:
        from aibot import WSClient, WSClientOptions
    except ImportError:
        raise RuntimeError("企微 SDK 未安装，请先运行 setup-wecom.ps1") from None
    from .bot import Bridge

    delay = 1
    while True:
        authenticated, stopped = asyncio.Event(), asyncio.Event()
        tasks = set()
        client = WSClient(WSClientOptions(
            bot_id=config.bot_id, secret=config.bot_secret,
            max_reconnect_attempts=0, logger=QuietSDKLogger()))
        bridge = Bridge(config, state, SQLBot(config), client)

        def on_authenticated():
            authenticated.set()
            LOG.info("企微认证成功，等待测试成员发送文字消息")

        def on_error(error):
            LOG.warning("wecom_connection_error type=%s", type(error).__name__)
            stopped.set()

        def on_message(frame):
            if authenticated.is_set() and not stopped.is_set():
                task = asyncio.create_task(bridge.handle(frame))
                tasks.add(task)
                task.add_done_callback(tasks.discard)

        client.on("authenticated", on_authenticated)
        client.on("error", on_error)
        client.on("disconnected", lambda reason: stopped.set())
        client.on("event.disconnected_event", lambda frame: stopped.set())
        client.on("message", on_message)
        auth_wait = stop_wait = None
        try:
            async with asyncio.timeout(30):
                await client.connect()
                auth_wait = asyncio.create_task(authenticated.wait())
                stop_wait = asyncio.create_task(stopped.wait())
                await asyncio.wait({auth_wait, stop_wait}, return_when=asyncio.FIRST_COMPLETED)
            if authenticated.is_set() and not stopped.is_set():
                delay = 1
                await stopped.wait()
        except TimeoutError:
            LOG.warning("企微连接或认证超时")
        except Exception as exc:
            LOG.warning("wecom_connection_failed type=%s", type(exc).__name__)
        finally:
            stopped.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for task in (auth_wait, stop_wait):
                if task is not None:
                    task.cancel()
            await asyncio.gather(*(t for t in (auth_wait, stop_wait) if t is not None),
                                 return_exceptions=True)
            client.disconnect()
            # Give the SDK's asynchronous disconnect cleanup a turn to run.
            await asyncio.sleep(0)
        LOG.info("连接已断开，%s 秒后重连；请确认 Bot ID、Secret 和网络", delay)
        await asyncio.sleep(delay)
        delay = min(delay * 2, 30)


def main():
    parser = argparse.ArgumentParser(description="企微长连接 → SQLBot MCP")
    parser.add_argument("--env-file", default=str(ROOT / ".env.wecom"))
    checks = parser.add_mutually_exclusive_group()
    checks.add_argument("--check-config", action="store_true", help="只校验本地配置，不联网")
    checks.add_argument("--check-mcp", action="store_true", help="检查 MCP 登录和资源，不连接企微、不执行查询")
    checks.add_argument("--check-identity", action="store_true", help="验证一名成员的加密 ID 转换，不发消息、不查询数据")
    checks.add_argument("--check-access", action="store_true", help="检查名单成员的后端组织授权，不发送消息、不查询业务数据")
    parser.add_argument("--callback-userid", help="身份检查使用的机器人回调加密 userid")
    args = parser.parse_args()
    if args.check_identity != bool(args.callback_userid):
        parser.error("--check-identity 和 --callback-userid 必须一起使用")
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")
    LOG.setLevel(logging.INFO)
    log_dir = ROOT / "logs"
    log_dir.mkdir(exist_ok=True)
    file_handler = RotatingFileHandler(log_dir / "wecom.log", maxBytes=1024 * 1024,
                                      backupCount=3, encoding="utf-8")
    file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    LOG.addHandler(file_handler)
    # MCP/httpx logs must not include tools' credential arguments or query responses.
    for name in ("mcp", "httpx", "httpcore", "websockets"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    try:
        config = Config.load(args.env_file, require_bot=not args.check_mcp)
        LOG.info("bridge_config images_enabled=%s image_delivery=media_upload image_diagnostics=2 sales_access=%s",
                 config.return_images, config.sales_access)
        if args.check_config:
            print("配置校验通过（未验证凭证是否有效，未连接任何服务）")
            return 0
        if args.check_identity:
            if config.identity_mode != "directory":
                raise ValueError("请先配置 WECOM_IDENTITY_MODE=directory 和自建应用凭证")
            user = asyncio.run(IdentityResolver(config).resolve(args.callback_userid))
            print(f"身份转换成功：通讯录 userid = {user}")
            if config.sales_access:
                print("请在网页的销售组织权限页面核对该 userid 的授权。")
            else:
                print("此成员已在测试名单中。" if user in config.allowed_users else "此成员尚未加入 WECOM_ALLOWED_USERS，不能查询。")
            print("未连接机器人长连接、未发送消息、未调用 MCP。")
            return 0
        if args.check_access:
            if not config.sales_access:
                raise ValueError("请先配置 WECOM_SALES_ACCESS=true")
            async def check_access():
                sqlbot = SQLBot(config)
                await sqlbot.check()
                for user in sorted(config.allowed_users):
                    result = await sqlbot.check_sales_access(user)
                    if not isinstance(result, dict) or not result.get("authorized"):
                        print(f"{user}: 无可用组织权限（如预期应有权限，请核对后端配置及签名密钥）")
                    else:
                        orgs = result.get("organizations")
                        print(f"{user}: " + ("全部组织" if orgs == "all" else str(orgs)))
            asyncio.run(check_access())
            print("组织权限由网页统一管理；以上仅检查本机名单中的成员，新成员无需写入本机名单。")
            print("组织授权检查完成；未发送企微消息，未查询业务数据。")
            return 0
        if args.check_mcp:
            count = asyncio.run(SQLBot(config).check())
            print(f"MCP 检查通过：发现 {count} 个工具，账号及指定工作空间/数据源/模型可用。未执行业务查询。")
            return 0
        with single_instance(config.state_path.with_suffix(".lock")):
            asyncio.run(SQLBot(config).check())
            state = State(config.state_path, config.namespace, config.session_ttl)
            try:
                asyncio.run(run_connection(config, state))
            finally:
                state.close()
    except KeyboardInterrupt:
        LOG.info("机器人接入已停止")
        return 0
    except IdentityError as exc:
        LOG.error("身份转换检查失败：reason=%s errcode=%s；%s",
                  exc.reason, exc.code, identity_hint(exc))
        return 1
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        LOG.error("%s", error_message(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
