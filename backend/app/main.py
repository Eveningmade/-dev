"""脚本运行平台 - 应用入口。"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import settings
from .database import SessionLocal, init_db
from .models import User
from .routers import (
    accounts,
    agent,
    board,
    auth,
    automation,
    dashboard,
    exports,
    insights,
    integrations,
    mock,
    pipelines,
    pipeline_notes,
    permissions,
    platforms,
    resources,
    runs,
    scripts,
    system,
    ws,
)
from .routers import worker_api
from .security import hash_password
from .services import browser_env, builtin_scripts, runner, scheduler, script_manager


def _check_secret_key(db) -> None:
    """启动自检：SP_SECRET_KEY 与数据库既有密文不匹配时给出明确警告。

    换 key 不会报错，只会让解密结果变空，最终表现为「用户名或密码错误」
    或 SQL Server 18456「login failed」，排查成本很高，所以启动时就提示。
    """
    from .models import Credential, DataSource
    from .security import decrypt_text

    samples = [
        ("平台账号密码", db.query(Credential).filter(Credential.password_enc != "").first()),
        ("数据源密码", db.query(DataSource).filter(DataSource.password_enc != "").first()),
    ]
    broken = [
        label
        for label, row in samples
        if row is not None and bool(row.password_enc) and not decrypt_text(row.password_enc)
    ]
    if broken:
        print(
            "[安全] 警告：当前 SP_SECRET_KEY 与数据库既有密文不匹配，"
            f"{'、'.join(broken)}将无法解密（表现为登录失败 / 数据库连接 18456）。"
            "请恢复原密钥，或重新录入这些凭据。"
        )
    else:
        print("[安全] 加密密钥自检通过")


def bootstrap() -> None:
    init_db()
    db = SessionLocal()
    try:
        _check_secret_key(db)
        admin = db.query(User).filter(User.username == settings.admin_username).first()
        if not admin:
            db.add(
                User(
                    username=settings.admin_username,
                    display_name="系统管理员",
                    password_hash=hash_password(settings.admin_password_plain),
                    role="admin",
                )
            )
            db.commit()
        # 内置登录器 / 登录态检测器
        builtin_scripts.ensure_builtin_scripts(db)
        # 让已导入脚本的注入文件（sp_sdk.py / _sp_runner.py）跟随平台版本
        refreshed = script_manager.sync_runtime_files(db)
        if refreshed:
            print(f"[script] 已刷新 {refreshed} 个脚本包的注入文件")
        # 首次启动写入演示平台
        platforms.ensure_demo_platform(db)
        runner.ensure_local_worker(db)
        browser = browser_env.detect(refresh=True)
        print(
            "[browser] Playwright %s，可用通道 %s"
            % ("已就绪" if browser["playwright"] else "未安装",
               ", ".join(c["value"] for c in browser["channels"]) or "无")
        )
    finally:
        db.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    bootstrap()
    scheduler.start()
    await runner.local_executor.start()
    print(f"* 平台已启动：http://127.0.0.1:{settings.port}  （局域网访问请使用本机 IP）")
    try:
        yield
    finally:
        await runner.local_executor.stop()
        scheduler.shutdown()


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="影刀脚本集中调度与并行运行平台",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# 看板这类接口响应是几百 KB 的 JSON，压缩后只剩几十分之一
app.add_middleware(GZipMiddleware, minimum_size=1024)


@app.middleware("http")
async def disable_static_cache(request: Request, call_next):
    """前端资源不缓存，避免升级后浏览器仍使用旧版 JavaScript。"""
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
        response.headers["Pragma"] = "no-cache"
    return response

for router in (
    agent.router,
    dashboard.router,
    auth.router,
    auth.users_router,
    platforms.router,
    accounts.router,
    scripts.router,
    board.router,
    pipelines.router,
    pipeline_notes.router,
    permissions.router,
    runs.router,
    automation.router,
    resources.router,
    exports.router,
    insights.router,
    worker_api.router,
    system.router,
    integrations.router,
    mock.router,
    ws.router,
):
    app.include_router(router)


@app.exception_handler(NotImplementedError)
async def not_implemented(request: Request, exc: NotImplementedError):
    """示例版：登录编排、取数执行、影刀对接、Cookie 落库、通知发送等核心实现已移除。"""
    return JSONResponse(status_code=501, content={"detail": str(exc) or "示例版未实现"})


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):  # pragma: no cover
    return JSONResponse(status_code=500, content={"detail": f"服务器内部错误: {exc}"})


web_dir = settings.web_dir
if web_dir.exists():
    app.mount("/static", StaticFiles(directory=str(web_dir)), name="static")

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(str(web_dir / "index.html"))

    @app.get("/favicon.ico", include_in_schema=False)
    @app.get("/favicon.svg", include_in_schema=False)
    def favicon():
        icon = web_dir / "favicon.svg"
        if icon.exists():
            return FileResponse(str(icon), media_type="image/svg+xml")
        return JSONResponse({}, status_code=204)
else:  # pragma: no cover

    @app.get("/", include_in_schema=False)
    def index_missing():
        return {"message": "前端静态资源缺失，请检查 web 目录"}
