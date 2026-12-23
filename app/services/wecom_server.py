"""企业微信回调 FastAPI 服务。

启动方式::

    python -m app.services.wecom_server --host 127.0.0.1 --port 8787
    # 可选 --library <材料库根目录> / --config-dir <配置目录>；默认读 MATERIAL_HUB_HOME / config

路由：
* ``GET  /api/wecom/callback``：企业微信验证回调 URL（验签 → 解密 echostr → 返回明文）；
* ``POST /api/wecom/callback``：接收加密 XML 回调（验签 → 解密 → 解析 file/image 消息 →
  后台下载素材、落地收件箱、进入复核台并主动通知，最佳努力）；
* ``GET  /healthz``：健康检查（JSON，不触网）。

启动、运行期间每 20 秒、/healthz 及退出时都会写 ``runtime_heartbeats(service='wecom')``。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import subprocess
import sys
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from app.bootstrap import ensure_library
from app.config import PROJECT_ROOT, Library
from app.services import runtime, wecom
from app.services.events import log_event
from app.services.settings import get_wecom_config
from app.utils import now_iso

logger = logging.getLogger(__name__)

SERVICE_NAME = "wecom"
CALLBACK_PATH = "/api/wecom/callback"
HEALTH_PATH = "/healthz"
HEARTBEAT_INTERVAL_SECONDS = 20
STALE_AFTER_SECONDS = runtime.HEARTBEAT_STALE_SECONDS


# --------------------------------------------------------------------------- #
# 心跳
# --------------------------------------------------------------------------- #
def _wecom_config_for(lib: Library) -> dict[str, Any]:
    try:
        return get_wecom_config(lib)
    except Exception:  # noqa: BLE001
        return {}


def _heartbeat_detail(state: Any, lib: Library) -> dict[str, Any]:
    cfg = _wecom_config_for(lib)
    return {
        "service": "wecom_server",
        "host": getattr(state, "host", "127.0.0.1"),
        "port": getattr(state, "port", 8787),
        "callback_path": CALLBACK_PATH,
        "health_path": HEALTH_PATH,
        "configured": not wecom.validate_wecom_config(cfg, require_notify=False),
        "notify_ready": not wecom.validate_wecom_config(cfg, require_notify=True),
        "started_at": getattr(state, "started_at", ""),
        "library_root": str(lib.root),
        "pid": os.getpid(),
    }


def _write_heartbeat(state: Any, status: str) -> bool:
    lib = getattr(state, "lib", None)
    if lib is None:
        return False
    try:
        return runtime.write_heartbeat(lib, SERVICE_NAME, status, _heartbeat_detail(state, lib))
    except Exception:  # noqa: BLE001 - 心跳 best effort
        logger.debug("写企业微信心跳失败", exc_info=True)
        return False


def _heartbeat_status_snapshot(status: str) -> dict[str, Any]:
    return {"status": status, "time": now_iso()}


# --------------------------------------------------------------------------- #
# 请求辅助
# --------------------------------------------------------------------------- #
def _ensure_request_lib(request: Request) -> Library:
    """取当前服务的材料库（固定传入或按环境变量解析），按需幂等初始化。"""
    state = request.app.state
    lib = getattr(state, "lib", None)
    if lib is None:
        lib = Library()
        state.lib = lib
    if not getattr(state, "lib_ready", False):
        try:
            ensure_library(lib)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=503, detail=f"材料库不可用：{type(exc).__name__}: {exc}") from exc
        state.lib_ready = True
    return lib


def _query_auth(request: Request) -> tuple[str, str, str]:
    q = request.query_params
    signature = (q.get("msg_signature") or q.get("signature") or "").strip()
    timestamp = (q.get("timestamp") or "").strip()
    nonce = (q.get("nonce") or "").strip()
    return signature, timestamp, nonce


def _config_errors_or_503(cfg: dict[str, Any]) -> None:
    errors = wecom.validate_wecom_config(cfg, require_notify=False)
    if errors:
        raise HTTPException(status_code=503, detail="企业微信回调未配置：" + "；".join(errors))


# --------------------------------------------------------------------------- #
# 应用工厂
# --------------------------------------------------------------------------- #
def create_app(
    lib: Library | None = None,
    *,
    host: str | None = None,
    port: int | None = None,
) -> FastAPI:
    """创建 FastAPI 应用；``lib`` 为空时在首次请求/启动时按环境变量解析并初始化。"""
    default_host = host or os.environ.get("MATERIAL_HUB_WECOM_HOST", "127.0.0.1")
    try:
        default_port = int(port if port is not None else os.environ.get("MATERIAL_HUB_WECOM_PORT", "8787"))
    except (TypeError, ValueError):
        default_port = 8787

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        state = app_instance.state
        state.host = default_host
        state.port = default_port
        state.started_at = now_iso()
        state.heartbeat_task = None
        resolved = state.lib if getattr(state, "lib", None) is not None else Library()
        state.lib = resolved
        ensure_library(resolved)
        state.lib_ready = True
        _write_heartbeat(state, "running")

        async def _loop() -> None:
            while True:
                await asyncio.sleep(HEARTBEAT_INTERVAL_SECONDS)
                try:
                    _write_heartbeat(state, "running")
                except Exception:  # noqa: BLE001
                    logger.debug("周期刷新企业微信心跳失败", exc_info=True)

        task = asyncio.create_task(_loop(), name="wecom-heartbeat")
        state.heartbeat_task = task
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            state.heartbeat_task = None
            _write_heartbeat(state, "stopped")

    app = FastAPI(
        title="师材 · 企业微信回调服务",
        version="1.0.0",
        description="企业微信自建应用回调：验签、解密、图片/文件消息入收件箱并通知结果。",
        lifespan=lifespan,
    )
    app.state.lib = lib
    app.state.lib_ready = False
    app.state.host = default_host
    app.state.port = default_port
    app.state.started_at = ""

    @app.get("/")
    async def index() -> dict[str, Any]:
        return {
            "service": "wecom_server",
            "callback": CALLBACK_PATH,
            "health": HEALTH_PATH,
            "docs": "/docs",
        }

    @app.get(HEALTH_PATH)
    async def healthz(request: Request) -> JSONResponse:
        """健康检查：不依赖网络，返回配置是否齐全；顺带刷新一次 wecom 心跳。"""
        try:
            lib = _ensure_request_lib(request)
        except HTTPException as exc:
            return JSONResponse(
                status_code=503,
                content={"status": "error", "service": "wecom_server", "error": str(exc.detail), "time": now_iso()},
            )
        cfg = _wecom_config_for(lib)
        configured = not wecom.validate_wecom_config(cfg, require_notify=False)
        notify_ready = not wecom.validate_wecom_config(cfg, require_notify=True)
        try:
            if getattr(request.app.state, "started_at", ""):
                _write_heartbeat(request.app.state, "running")
        except Exception:  # noqa: BLE001
            pass
        return JSONResponse(
            {
                "status": "ok",
                "service": "wecom_server",
                "configured": bool(configured),
                "notify_ready": bool(notify_ready),
                "callback_path": CALLBACK_PATH,
                "library_root": str(lib.root),
                "time": now_iso(),
                "stale_after_seconds": STALE_AFTER_SECONDS,
            }
        )

    @app.get(CALLBACK_PATH)
    async def wecom_callback_verify(request: Request) -> PlainTextResponse:
        """企业微信验证回调 URL：验签 → 解密 echostr → 原样返回明文。"""
        lib = _ensure_request_lib(request)
        cfg = _wecom_config_for(lib)
        _config_errors_or_503(cfg)
        signature, timestamp, nonce = _query_auth(request)
        echostr = (request.query_params.get("echostr") or "").strip()
        if not (signature and timestamp and nonce and echostr):
            raise HTTPException(status_code=400, detail="缺少 msg_signature / timestamp / nonce / echostr 参数")
        if not wecom.verify(str(cfg.get("token") or ""), timestamp, nonce, echostr, signature):
            raise HTTPException(status_code=403, detail="签名校验失败")
        try:
            plain = wecom.decrypt(
                str(cfg.get("encoding_aes_key") or ""), echostr, corp_id=str(cfg.get("corp_id") or "")
            )
        except wecom.WeComCryptoError as exc:
            raise HTTPException(status_code=400, detail=f"回调解密失败：{exc}") from exc
        return PlainTextResponse(plain)

    @app.post(CALLBACK_PATH)
    async def wecom_callback_receive(request: Request, background_tasks: BackgroundTasks) -> PlainTextResponse:
        """接收企业微信加密回调：验签 → 解密 → 解析 → 后台处理 → 立即返回 success。"""
        lib = _ensure_request_lib(request)
        cfg = _wecom_config_for(lib)
        _config_errors_or_503(cfg)
        signature, timestamp, nonce = _query_auth(request)
        if not (signature and timestamp and nonce):
            raise HTTPException(status_code=400, detail="缺少 msg_signature / timestamp / nonce 参数")
        raw = await request.body()
        if len(raw) > wecom.MAX_CALLBACK_XML_BYTES:
            raise HTTPException(status_code=413, detail="回调请求体过大")
        try:
            outer = wecom.parse_xml_fields(raw)
        except wecom.WeComCryptoError as exc:
            raise HTTPException(status_code=400, detail=f"回调 XML 解析失败：{exc}") from exc
        encrypt_text = str(outer.get("Encrypt") or "").strip()
        if not encrypt_text:
            raise HTTPException(status_code=400, detail="回调 XML 缺少 Encrypt 字段")
        if not wecom.verify(str(cfg.get("token") or ""), timestamp, nonce, encrypt_text, signature):
            raise HTTPException(status_code=403, detail="签名校验失败")
        try:
            inner_xml = wecom.decrypt(
                str(cfg.get("encoding_aes_key") or ""), encrypt_text, corp_id=str(cfg.get("corp_id") or "")
            )
            message = wecom.parse_xml_fields(inner_xml)
        except wecom.WeComCryptoError as exc:
            raise HTTPException(status_code=400, detail=f"回调解密失败：{exc}") from exc
        # 先返回 200 "success"，再在后台线程/事件循环里下载素材与识别（避免企微 5 秒超时重试）。
        background_tasks.add_task(wecom.process_wecom_message, lib, message)
        return PlainTextResponse("success")

    return app


# 模块级 app：供 `uvicorn app.services.wecom_server:app` 使用（导入时不读库、不联网）。
app = create_app()


# --------------------------------------------------------------------------- #
# 启动辅助 / CLI
# --------------------------------------------------------------------------- #
def _worker_env(lib: Library) -> dict[str, str]:
    env = os.environ.copy()
    env["MATERIAL_HUB_HOME"] = str(lib.root)
    env["MATERIAL_HUB_CONFIG_DIR"] = str(lib.config_dir)
    env["MATERIAL_HUB_DISABLE_RUNTIME"] = "1"
    env.setdefault("PYTHONIOENCODING", "utf-8")
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(PROJECT_ROOT) + (os.pathsep + existing if existing else "")
    return env


def wecom_server_log_path(lib: Library) -> Path:
    return lib.logs_dir / "wecom_server.log"


def start_wecom_server(lib: Library, *, host: str = "127.0.0.1", port: int = 8787) -> subprocess.Popen:
    """以独立子进程启动回调服务（日志写 ``<lib>/logs/wecom_server.log``）。"""
    log_path = wecom_server_log_path(lib)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable,
        "-m",
        "app.services.wecom_server",
        "--host",
        str(host),
        "--port",
        str(int(port)),
        "--library",
        str(lib.root),
        "--config-dir",
        str(lib.config_dir),
    ]
    creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) if os.name == "nt" else 0
    with open(log_path, "ab") as log_file:
        header = (
            f"[{now_iso()}] [wecom] 启动回调服务 http://{host}:{int(port)} "
            f"callback={CALLBACK_PATH} health={HEALTH_PATH} | home={lib.root}\n"
        )
        log_file.write(header.encode("utf-8"))
        log_file.flush()
        proc = subprocess.Popen(
            cmd,
            cwd=str(PROJECT_ROOT),
            env=_worker_env(lib),
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            creationflags=creationflags,
        )
    return proc


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="app.services.wecom_server",
        description="师材企业微信回调 FastAPI 服务",
    )
    parser.add_argument("--host", default=os.environ.get("MATERIAL_HUB_WECOM_HOST", "127.0.0.1"))
    parser.add_argument(
        "--port", type=int, default=int(os.environ.get("MATERIAL_HUB_WECOM_PORT", "8787") or 8787)
    )
    parser.add_argument("--library", default="", help="材料库根目录（默认读取 MATERIAL_HUB_HOME / config）")
    parser.add_argument("--config-dir", default="", help="配置目录（默认读取 MATERIAL_HUB_CONFIG_DIR）")
    parser.add_argument("--log-level", default="info", help="uvicorn 日志级别")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.library:
        os.environ["MATERIAL_HUB_HOME"] = str(Path(args.library).expanduser().resolve())
    if args.config_dir:
        os.environ["MATERIAL_HUB_CONFIG_DIR"] = str(Path(args.config_dir).expanduser().resolve())
    # 回调服务独立进程不需要再启动 scheduler/inbox watcher。
    os.environ["MATERIAL_HUB_DISABLE_RUNTIME"] = "1"
    lib = ensure_library(Library())
    application = create_app(lib, host=args.host, port=args.port)
    import uvicorn

    uvicorn.run(application, host=args.host, port=int(args.port), log_level=args.log_level)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "create_app",
    "app",
    "main",
    "start_wecom_server",
    "wecom_server_log_path",
    "CALLBACK_PATH",
    "HEALTH_PATH",
]
