from typing import Optional
from bson import ObjectId
from fastapi import FastAPI, Request, Response
from fastapi.encoders import ENCODERS_BY_TYPE
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager
import os
import sys
import traceback
from pymongo.errors import PyMongoError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

# Register ObjectId serialization globally so jsonable_encoder never throws 500 on MongoDB ObjectIds
ENCODERS_BY_TYPE[ObjectId] = str

from app.core.config import settings
from app.core.database import connect_to_mongo, close_mongo_connection, init_db_indexes, ensure_default_admin
from app.services.scheduler_service import scheduler_service
from app.api.api_router import api_router
from app.api.endpoints import content, insights, messages, reviews, social
from app.api.endpoints.reel import router as reel_router
from app.api.endpoints.credits import router as credits_router
from app.api.endpoints.festivals import router as festivals_router
from app.api.endpoints.agent import router as agent_router
from app.api.endpoints.fashion import router as fashion_router
from app.api.endpoints.instagram import router as instagram_router, legacy_router as instagram_legacy_router
from app.api.endpoints.facebook import router as facebook_router, legacy_router as facebook_legacy_router
from app.api.endpoints.linkedin import router as linkedin_router
from app.api.endpoints.brand import router as brand_router
from app.api.endpoints.influencers import router as influencers_router
from app.api.endpoints.influencer_profile import router as influencer_profile_router
from app.api.endpoints.business_collaborations import router as business_collaborations_router
from app.api.endpoints.influencer_content import router as influencer_content_router
from app.api.endpoints.influencer_earnings import router as influencer_earnings_router
from app.api.endpoints.payments import router as payments_router
from app.api.endpoints.transactions import router as transactions_router
from app.api.endpoints.influencer_marketplace import router as influencer_marketplace_router
from app.api.endpoints.leads import router as leads_router
from app.api.endpoints.photoshoot import router as photoshoot_router
from app.api.endpoints.chats import router as chats_router
from app.api.endpoints.team import router as team_router
from app.ai.providers.openai_provider import OpenAIServiceError
try:
    from tools.ppt_maker.api.routes import router as ppt_router
except ImportError as _ppt_err:
    import logging as _logging
    _logging.getLogger(__name__).warning("PPT generator routes disabled (missing dependency): %s", _ppt_err)
    ppt_router = None
from tools.support.api.routes import router as support_router
@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    connect_to_mongo()
    await init_db_indexes()
    await ensure_default_admin()
    await scheduler_service.start()
    yield
    # Shutdown
    await scheduler_service.stop()
    close_mongo_connection()

app = FastAPI(
    title="Dhanda Grow API",
    description="Backend API for Dhanda Grow Platform",
    version="1.0.0",
    lifespan=lifespan,
)

# Ensure directories exist and mount static assets
os.makedirs("uploads", exist_ok=True)


@app.middleware("http")
async def _restore_shared_uploads_middleware(request: Request, call_next):
    path = request.url.path or ""
    if path.startswith("/uploads/"):
        rel = path[len("/uploads/"):].lstrip("/")
        if rel and ".." not in rel.split("/"):
            local_target = os.path.join(os.getcwd(), "uploads", *rel.split("/"))
            if not os.path.isfile(local_target):
                from app.services.media_store import restore_media_from_db
                await restore_media_from_db(rel)
    return await call_next(request)


app.mount("/uploads", StaticFiles(directory="uploads"), name="uploads")
os.makedirs("media", exist_ok=True)
app.mount("/media", StaticFiles(directory="media"), name="media")
if os.path.exists("assets"):
    app.mount("/assets", StaticFiles(directory="assets"), name="assets")

# Set up CORS - works for localhost and all live deployments

# app.add_middleware(
#     CORSMiddleware,
#     allow_origins=settings.CORS_ORIGINS_LIST,
#     allow_origin_regex=r"https?://.*",
#     allow_credentials=True,
#     allow_methods=["*"],
#     allow_headers=["*"],
#     expose_headers=["*"],
# )


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS_LIST,
    allow_origin_regex=(
        r"^https?://(localhost|127\.0\.0\.1|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+|([a-z0-9-]+\.)*("
        + (
            (settings.FRONTEND_URL or "").replace("https://", "").replace("http://", "").split("/")[0].replace(".", r"\.")
            if settings.FRONTEND_URL else r"localhost|127\.0\.0\.1"
        )
        + r"|ngrok-free\.dev|ngrok\.io|dhandagrow\.com))(:\d+)?$"
    ),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "Accept",
        "Origin",
        "X-Requested-With",
        "X-CSRF-Token",              # [NEW] CSRF double-submit
        "ngrok-skip-browser-warning",  # [NEW] keep ngrok tunneling working
    ],
    expose_headers=["*"],
)

class _ResponseHeadersMiddleware:
    """Pure ASGI middleware to attach Vary: Origin and Private Network Access headers without BaseHTTPMiddleware overhead."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        req_headers = dict(scope.get("headers") or [])
        wants_pna = req_headers.get(b"access-control-request-private-network") == b"true"

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                vary_idx = next((i for i, (k, _) in enumerate(headers) if k.lower() == b"vary"), None)
                if vary_idx is not None:
                    existing_vary = headers[vary_idx][1].decode("latin-1")
                    if "Origin" not in existing_vary:
                        headers[vary_idx] = (headers[vary_idx][0], f"{existing_vary}, Origin".encode("latin-1"))
                else:
                    headers.append((b"vary", b"Origin"))
                if wants_pna:
                    headers.append((b"access-control-allow-private-network", b"true"))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_wrapper)


app.add_middleware(_ResponseHeadersMiddleware)


@app.exception_handler(PyMongoError)
async def pymongo_exception_handler(request: Request, exc: PyMongoError):
    return JSONResponse(
        status_code=503,
        content={
            "detail": "Database connection error. Please verify MongoDB network access and IP whitelist in Atlas.",
            "code": "DATABASE_UNAVAILABLE",
            "error": str(exc)[:200]
        }
    )


@app.exception_handler(OpenAIServiceError)
async def openai_service_exception_handler(request: Request, exc: OpenAIServiceError):
    return JSONResponse(
        status_code=exc.status_code if exc.status_code in [400, 401, 402, 403, 404, 429, 502, 504] else 502,
        content={
            "detail": exc.message,
            "code": exc.error_code,
            "status_code": exc.status_code,
            "details": exc.details
        }
    )


# Register all application routers
app.include_router(api_router, prefix="/api/v1")
app.include_router(reel_router)
app.include_router(content.router)
app.include_router(social.router)
app.include_router(social.api_social_router, include_in_schema=False)
app.include_router(insights.router, prefix="/api/v1/insights", tags=["Insights"])
app.include_router(messages.router, prefix="/api/v1/messages", tags=["Messages"])
app.include_router(reviews.router, prefix="/api/v1/reviews", tags=["Reviews"])
app.include_router(credits_router)
app.include_router(festivals_router, prefix="/api/v1")
app.include_router(agent_router, prefix="/api/v1")
app.include_router(team_router, prefix="/api/v1")
app.include_router(fashion_router)
app.include_router(instagram_legacy_router, prefix="/api/instagram", include_in_schema=False)
app.include_router(instagram_router, prefix="/api/v1/instagram")
app.include_router(facebook_legacy_router, prefix="/api/facebook", include_in_schema=False)
app.include_router(facebook_router, prefix="/api/v1/facebook")
app.include_router(linkedin_router, prefix="/api/linkedin", include_in_schema=False)
app.include_router(brand_router, prefix="/api/brands", tags=["Brand Kit"], include_in_schema=False)
app.include_router(brand_router, prefix="/api/brand", tags=["Brand Kit"], include_in_schema=False)
app.include_router(brand_router, prefix="/api/brand-kit", tags=["Brand Kit"], include_in_schema=False)
app.include_router(brand_router, prefix="/brand-kit", tags=["Brand Kit"], include_in_schema=False)
app.include_router(brand_router, prefix="/brand", tags=["Brand Kit"], include_in_schema=False)
app.include_router(payments_router, prefix="/api/payments", tags=["payments"], include_in_schema=False)
app.include_router(payments_router, prefix="/payments", tags=["payments"], include_in_schema=False)
app.include_router(transactions_router, prefix="/api/transactions", include_in_schema=False)
app.include_router(transactions_router, prefix="/transactions", include_in_schema=False)
app.include_router(influencers_router, prefix="/api/v1")
app.include_router(influencer_profile_router, prefix="/api/v1")
app.include_router(influencer_profile_router, include_in_schema=False)
app.include_router(business_collaborations_router, prefix="/api/v1")
app.include_router(influencer_content_router, prefix="/api/v1")
app.include_router(influencer_earnings_router, prefix="/api/v1")
app.include_router(influencer_marketplace_router, prefix="/api/v1")
app.include_router(leads_router, prefix="/api/leads", include_in_schema=False)
app.include_router(leads_router, prefix="/api/contact", include_in_schema=False)
app.include_router(leads_router, prefix="/leads", include_in_schema=False)
app.include_router(leads_router, prefix="/contact", include_in_schema=False)
app.include_router(photoshoot_router, prefix="/product-photoshoot", include_in_schema=False)
app.include_router(photoshoot_router, prefix="/api/product-photoshoot", include_in_schema=False)
app.include_router(chats_router, prefix="/chats", include_in_schema=False)
if ppt_router is not None:
    app.include_router(ppt_router)
app.include_router(support_router)
@app.get("/")
async def root():
    return {"message": "Welcome to Dhanda Grow API"}


@app.get("/health")
@app.get("/api/v1/health")
async def health():
    return {"status": "healthy", "service": "Dhanda Grow API"}


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    print("GLOBAL EXCEPTION:", exc, file=sys.stderr)
    traceback.print_exc()
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal Server Error", "error": str(exc), "traceback": traceback.format_exc()}
    )