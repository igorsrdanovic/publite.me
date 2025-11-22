import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response, status
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.exc import SQLAlchemyError

from alembic import command
from alembic.config import Config
from app import utils
from app.auth import SECRET_KEY
from app.crud import settings
from app.database import get_db
from app.logging_config import get_logger, setup_logging
from app.middleware.rate_limit import RateLimitMiddleware
from app.middleware.static_cache import CacheableStaticFiles
from app.routers import admin_router, blog_router, import_router, media_router
from app.session import get_session

# Setup logging
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
setup_logging(LOG_LEVEL)
logger = get_logger(__name__)


def run_migrations():
    alembic_cfg = Config("alembic.ini")
    command.upgrade(alembic_cfg, "head")


@asynccontextmanager
async def lifespan(app_: FastAPI):
    logger.info("Application starting up...")
    logger.info("Running database migrations...")
    try:
        run_migrations()
        logger.info("Database migrations completed successfully")
    except Exception as e:
        logger.error(f"Failed to run migrations: {e}")
        raise
    yield
    logger.info("Application shutting down...")


app = FastAPI(
    title="publite.me",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

STATIC_ROOT = os.getenv("STATIC_ROOT", "app/static")
MEDIA_ROOT = os.getenv("MEDIA_ROOT", "app/static/media")

os.makedirs(f"{MEDIA_ROOT}/original", exist_ok=True)
os.makedirs(f"{MEDIA_ROOT}/thumbnails", exist_ok=True)
os.makedirs(f"{MEDIA_ROOT}/medium", exist_ok=True)

# Add middleware (order matters: first added = outermost layer)
app.add_middleware(RateLimitMiddleware, requests_per_minute=60)
app.add_middleware(GZipMiddleware, minimum_size=1000)

app.mount("/static", CacheableStaticFiles(directory=STATIC_ROOT), name="static")
app.mount("/media", CacheableStaticFiles(directory=MEDIA_ROOT), name="media")

templates = Jinja2Templates(directory="app/templates")

app.include_router(admin_router.router)
app.include_router(blog_router.router)
app.include_router(import_router.router)
app.include_router(media_router.router)


@app.get("/health")
async def health_check():
    """Health check endpoint for container orchestration and monitoring"""
    return {"status": "healthy", "service": "publite.me"}


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    """Add security headers to all responses"""
    response = await call_next(request)

    # Security headers
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers[
        "Permissions-Policy"
    ] = "geolocation=(), microphone=(), camera=()"

    return response


@app.middleware("http")
async def add_settings_and_session(request: Request, call_next):
    """Add settings and session to request state"""
    request.state.templates = templates
    db = next(get_db())
    try:
        request.state.settings = settings.get_settings(db)
        session = await get_session(request, db)
        response = await call_next(request)

        if isinstance(response, Response):
            session.save(response)

        return response
    except SQLAlchemyError as e:
        logger.error(f"Database error in middleware: {e}")
        request.state.settings = None
        response = await call_next(request)
        return response
    except Exception as e:
        logger.error(f"Unexpected error in middleware: {e}", exc_info=True)
        request.state.settings = None
        response = await call_next(request)
        return response
    finally:
        db.close()


@app.middleware("http")
async def csrf_middleware(request: Request, call_next):
    if request.method in ("GET", "HEAD", "OPTIONS"):
        csrf_token = utils.generate_csrf_token()
        signed_token = utils.sign_csrf_token(csrf_token, SECRET_KEY)
        request.state.csrf_token = signed_token
        response = await call_next(request)
        response.set_cookie(
            key="csrf_token",
            value=signed_token,
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
            max_age=3600,
        )
        return response

    if request.method in ("POST", "PUT", "DELETE", "PATCH"):
        cookie_token = request.cookies.get("csrf_token")
        if not cookie_token:
            return JSONResponse(
                status_code=403, content={"detail": "CSRF token missing"}
            )
        form_token = request.headers.get("X-CSRF-Token")

        if not form_token:
            try:
                body = await request.body()

                async def receive():
                    return {"type": "http.request", "body": body}

                request._receive = receive
                form_data = await request.form()
                form_token = form_data.get("csrf_token")
            except Exception:
                pass

        if not form_token or not utils.validate_csrf_token(form_token, SECRET_KEY):
            return JSONResponse(
                status_code=403, content={"detail": "Invalid CSRF token"}
            )

        request.state.csrf_token = cookie_token

    return await call_next(request)


@app.middleware("http")
async def set_csp_header(request: Request, call_next):
    """Set Content Security Policy headers"""
    nonce = utils.generate_csrf_token()
    request.state.csp_nonce = nonce

    response = await call_next(request)

    # Comprehensive CSP policy
    csp_directives = [
        "default-src 'self'",
        "script-src 'self' 'unsafe-inline'",  # unsafe-inline needed for some inline scripts
        "style-src 'self' 'unsafe-inline'",  # unsafe-inline needed for inline styles
        "img-src 'self' data: https:",
        "font-src 'self' data:",
        "connect-src 'self'",
        "frame-ancestors 'none'",
        "base-uri 'self'",
        "form-action 'self'",
    ]
    csp = "; ".join(csp_directives)

    response.headers["Content-Security-Policy"] = csp

    return response


@app.exception_handler(404)
async def custom_404_handler(request: Request, exc: Exception):
    """Handle 404 errors with custom template"""
    try:
        db = next(get_db())
        blog_settings = settings.get_settings(db)
        db.close()
    except Exception as e:
        logger.error(f"Error loading settings for 404 page: {e}")
        blog_settings = None

    return templates.TemplateResponse(
        "404.html",
        {"request": request, "settings": blog_settings},
        status_code=status.HTTP_404_NOT_FOUND,
    )


@app.exception_handler(500)
async def custom_500_handler(request: Request, exc: Exception):
    """Handle 500 errors with custom template"""
    logger.error(f"Internal server error: {exc}", exc_info=True)
    try:
        db = next(get_db())
        blog_settings = settings.get_settings(db)
        db.close()
    except Exception as e:
        logger.error(f"Error loading settings for 500 page: {e}")
        blog_settings = None

    return templates.TemplateResponse(
        "catchall.html",
        {"request": request, "settings": blog_settings},
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )


@app.post("/csp-report")
async def csp_report(request: Request):
    """Receive and log CSP violation reports"""
    try:
        report = await request.json()
        logger.warning(f"CSP Violation: {report}")
        return JSONResponse(status_code=status.HTTP_204_NO_CONTENT)
    except Exception as e:
        logger.error(f"Error processing CSP report: {e}")
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"detail": "Invalid CSP report"},
        )
