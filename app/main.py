import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import api_router
from app.core.config import get_settings
from app.core.errors import register_exception_handlers

settings = get_settings()


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings.validate_runtime()
    import logging

    logger = logging.getLogger("yamarche.startup")
    if not (settings.firebase_api_key or os.environ.get("VITE_FIREBASE_API_KEY")):
        logger.warning("FIREBASE_API_KEY manquant : /api/firebase-token renverra 401")
    from app.core.jeko import jeko_config

    if not jeko_config().ready:
        logger.warning("Configuration Jèko incomplète : /api/jeko renverra 503 JEKO_CONFIG")
    if not settings.postgres_configured:
        logger.warning("DATABASE_URL manquant : endpoints Postgres indisponibles (migration Neon en cours)")
    yield
    from app.core.db import dispose_engine

    await dispose_engine()


app = FastAPI(
    title="Yâmarché API",
    version="0.1.0",
    lifespan=lifespan,
    docs_url=None if settings.is_production else "/docs",
    redoc_url=None if settings.is_production else "/redoc",
    openapi_url=None if settings.is_production else "/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

register_exception_handlers(app)
app.include_router(api_router, prefix="/api")


@app.get("/health")
async def health() -> dict:
    return {"ok": True, "service": "yamarche-api"}