import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from app.api.v1 import router
from app.api.v1.auth import limiter
from app.core.config import get_settings
from app.core.logging import setup_logging
from app.services.errors import ApiError
from app.services.retention import purge_daily

setup_logging()
s = get_settings()


@asynccontextmanager
async def lifespan(_: FastAPI):
    task = asyncio.create_task(purge_daily()) if s.purge_old_calendars else None
    yield
    if task:
        task.cancel()


app = FastAPI(lifespan=lifespan, title="Social Media Manager API", version="0.1.0", docs_url="/api/docs", openapi_url="/api/openapi.json", redoc_url=None)
app.state.limiter = limiter
app.add_middleware(CORSMiddleware, allow_origins=s.cors_origins, allow_credentials=True, allow_methods=["*"], allow_headers=["*"])


def _err(status: int, code: str, message: str, **extra) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message, **extra}}, status_code=status)


@app.exception_handler(ApiError)
async def api_error(_: Request, e: ApiError):
    return _err(e.status, e.code, e.message)


@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, e: RequestValidationError):
    fields = {".".join(str(p) for p in x["loc"][1:]): x["msg"] for x in e.errors()}
    return _err(422, "validation_error", "Invalid input", fields=fields)


app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.include_router(router)


@app.get("/health")
def health():
    return {"status": "ok"}
