import logging
import re
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from http import HTTPStatus
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from starlette.responses import Response

from app.api.router import api_router
from app.core.config import settings
from app.core.database import DatabaseSchemaOutOfDate, check_database, close_database
from app.core.observability import current_correlation_id, reset_correlation_id, set_correlation_id
from app.integrations.registry import build_integration_registry
from app.schemas.errors import ProblemDetails
from app.schemas.health import WorkerHealthOut
from app.services.email_delivery import smtp_is_configured
from app.workers.application.heartbeat import active_worker_count

logger = logging.getLogger(__name__)
CORRELATION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    logging.basicConfig(level=settings.log_level.upper())
    # Pytest uses a placeholder DATABASE_URL unless integration tests override it.
    if settings.app_env != "test":
        try:
            # Check if the database is reachable and if the schema is current.
            await check_database()
        except DatabaseSchemaOutOfDate as exc:
            applied = sorted(exc.applied_heads) if exc.applied_heads else ["unavailable"]
            expected = sorted(exc.expected_heads) if exc.expected_heads else ["unknown"]
            logger.critical(
                "startup_blocked_database_schema_mismatch applied=%s expected=%s",
                applied,
                expected,
            )
            raise RuntimeError(
                "Database schema is not current. Apply migrations: `alembic upgrade head` "
                "(or run the `migrate` Compose service) before starting the API.",
            ) from exc
        except Exception as exc:
            # In production, refuse to start without a migrated, reachable database.
            if settings.app_env == "production":
                logger.exception("startup_database_unavailable")
                raise RuntimeError(
                    "Database is unavailable or migrations could not be verified at startup.",
                ) from exc
            logger.warning(
                "startup_database_check_skipped",
                extra={"error_type": type(exc).__name__},
            )
    redis_client = Redis.from_url(
        settings.redis_url,
        decode_responses=True,
    )
    app.state.redis = redis_client
    app.state.integration_registry = build_integration_registry()
    try:
        yield
    finally:
        await redis_client.aclose()
        await close_database()


app = FastAPI(
    title=settings.app_name,
    description="AI-powered customer support platform",
    version="0.1.0",
    debug=settings.debug,
    lifespan=lifespan,
)
app.state.integration_registry = build_integration_registry()
app.include_router(api_router, prefix=settings.api_v1_prefix)

_default_openapi = app.openapi


def custom_openapi() -> dict[str, object]:
    schema = _default_openapi()
    schema.setdefault("components", {}).setdefault("schemas", {})["ProblemDetails"] = (
        ProblemDetails.model_json_schema()
    )
    return schema


app.openapi = custom_openapi  # type: ignore[method-assign]


@app.middleware("http")
async def correlate_request(request: Request, call_next) -> Response:
    """Propagate a validated correlation ID and log request metadata without payloads."""
    supplied = request.headers.get("x-correlation-id", "")
    correlation_id = supplied if CORRELATION_ID_PATTERN.fullmatch(supplied) else str(uuid4())
    token = set_correlation_id(correlation_id)
    started = time.monotonic()
    try:
        response = await call_next(request)
        response.headers["X-Correlation-ID"] = correlation_id
        route = request.scope.get("route")
        logger.info(
            "http_request_complete",
            extra={
                "correlation_id": correlation_id,
                "method": request.method,
                "route": getattr(route, "path", "unmatched"),
                "status_code": response.status_code,
                "duration_ms": round((time.monotonic() - started) * 1000),
            },
        )
        return response
    finally:
        reset_correlation_id(token)


def problem_response(
    request: Request,
    status_code: int,
    detail: str,
    code: str,
    *,
    extra: dict[str, object] | None = None,
) -> JSONResponse:
    try:
        title = "Unprocessable Content" if status_code == 422 else HTTPStatus(status_code).phrase
    except ValueError:
        title = "Application error"
    problem = ProblemDetails(
        type=f"urn:supportpilot:problem:{code}",
        title=title,
        status=status_code,
        detail=detail,
        instance=request.url.path,
        code=code,
    ).model_dump(exclude_none=True)
    if extra:
        problem.update(extra)
    return JSONResponse(
        status_code=status_code,
        content=problem,
        media_type="application/problem+json",
    )


#problemetic file order this should be somewhere in error handling file 
def error_code(status_code: int) -> str:
    return {
        400: "bad_request",
        401: "unauthorized",
        403: "forbidden",
        404: "not_found",
        409: "conflict",
        413: "payload_too_large",
        415: "unsupported_media_type",
        422: "validation_error",
        429: "too_many_requests",
    }.get(status_code, "internal_error" if status_code >= 500 else "http_error")


@app.exception_handler(HTTPException)
async def handle_http_exception(request: Request, exc: HTTPException) -> JSONResponse:
    detail = exc.detail if isinstance(exc.detail, str) else "The request could not be completed"
    return problem_response(request, exc.status_code, detail, error_code(exc.status_code))


@app.exception_handler(RequestValidationError)
async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = [
        {"loc": list(error["loc"]), "msg": error["msg"], "type": error["type"]}
        for error in exc.errors()
    ]
    return problem_response(
        request,
        422,
        "Request validation failed",
        "validation_error",
        extra={"errors": errors},
    )


@app.exception_handler(Exception)
async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    route = request.scope.get("route")
    logger.exception(
        "unhandled_api_error",
        exc_info=exc,
        extra={
            "correlation_id": current_correlation_id(),
            "method": request.method,
            "route": getattr(route, "path", "unmatched"),
        },
    )
    return problem_response(
        request,
        500,
        "An unexpected server error occurred",
        "internal_error",
    )


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Correlation-ID"],
    expose_headers=["X-Correlation-ID"],
)


@app.get("/")
async def root() -> dict[str, str]:
    return {
        "name": settings.app_name,
        "status": "running",
        "version": "0.1.0",
    }


@app.get("/health/live")
async def liveness() -> dict[str, str]:
    return {"status": "alive"}


@app.get("/health/worker", response_model=WorkerHealthOut)
async def worker_health() -> WorkerHealthOut:
    """Expose whether at least one durable worker has sent a recent heartbeat."""
    redis_client: Redis = app.state.redis
    workers = await active_worker_count(redis_client)
    return WorkerHealthOut(
        status="active" if workers else "inactive",
        active_workers=workers,
        checked_at=datetime.now(UTC),
    )


@app.get("/health/ready")
async def readiness() -> dict[str, object]:
    try:
        await check_database()
        redis_client: Redis = app.state.redis
        await redis_client.ping()
        if not smtp_is_configured():
            raise HTTPException(
                status_code=503,
                detail="Transactional email is not configured; workspace OTP sign-in is unavailable.",
            )
    except DatabaseSchemaOutOfDate as exc:
        applied = sorted(exc.applied_heads) or ["unavailable"]
        expected = sorted(exc.expected_heads) or ["unknown"]
        logger.warning(
            "Database schema migrations are not current; applied=%s expected=%s",
            applied,
            expected,
        )
        raise HTTPException(
            status_code=503,
            detail="Database schema migrations are not current. Apply the latest Alembic migrations.",
        ) from None
    except HTTPException:
        raise
    except Exception:
        logger.exception("Readiness check failed")
        raise HTTPException(
            status_code=503,
            detail="Application dependencies unavailable",
        ) from None

    return {
        "status": "ready",
        "checks": {
            "database": "connected",
            "redis": "connected",
        },
    }
