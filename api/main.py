"""Application factory and command line entry point."""

import threading
from pathlib import Path
from time import monotonic

import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from api.ratelimit import SlidingWindowLimiter
from api.routes import router
from mcp_server.database import init_db, make_engine
from settings import Settings, get_settings

STATIC = Path(__file__).parent / "static"
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    engine = make_engine(settings.database_url)
    init_db(engine)

    app = FastAPI(title="Guarded MCP Console", docs_url=None, redoc_url=None)
    app.state.settings = settings
    app.state.engine = engine
    # Held while the demo database is reset, so no request sees half-deleted tables.
    # A plain Lock: FastAPI may enter and exit a dependency on different worker threads.
    app.state.db_lock = threading.Lock()

    limit = settings.effective_rate_limit
    if limit > 0:
        limiter = SlidingWindowLimiter(limit)

        @app.middleware("http")
        async def rate_limit(request: Request, call_next):
            if request.url.path == "/healthz":
                return await call_next(request)
            client = request.client.host if request.client else "unknown"
            allowed, retry_after = limiter.check(client, monotonic())
            if not allowed:
                return JSONResponse(
                    {"detail": "Too many requests from this address. Try again shortly."},
                    status_code=429,
                    headers={"Retry-After": str(retry_after)},
                )
            return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "X-Reviewer"],
    )
    # Rejects unexpected Host headers, which stops DNS rebinding against localhost.
    # In public demo mode the accepted hosts come from ALLOWED_HOSTS (any host by default).
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)

    @app.middleware("http")
    async def add_security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response

    app.include_router(router)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/healthz")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    return app


def run() -> None:
    settings = get_settings()
    # Behind a hosting proxy the client address arrives in X-Forwarded-For.
    uvicorn.run(
        "api.main:create_app",
        factory=True,
        host=settings.host,
        port=settings.port,
        proxy_headers=settings.public_demo_mode,
        forwarded_allow_ips="*" if settings.public_demo_mode else None,
    )


if __name__ == "__main__":
    run()
