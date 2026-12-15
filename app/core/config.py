from __future__ import annotations

import os
from functools import lru_cache

from dotenv import load_dotenv
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

try:
    load_dotenv()
except UnicodeDecodeError as e:
    raise RuntimeError(
        "Le fichier .env n'est pas en UTF-8. Réenregistrez-le en UTF-8 sans BOM "
        "(et évitez les accents dans les commentaires)."
    ) from e


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    environment: str = "development"
    cors_origins: str = "http://localhost:8080"
    app_url: str = "http://localhost:8080"
    site_url: str = "http://localhost:8080"
    log_level: str = "INFO"

    # PostgreSQL (Neon). DATABASE_URL = chaîne poolée (PgBouncer) pour l'app ;
    # DIRECT_URL = connexion directe, réservée aux migrations Alembic.
    database_url: str = ""
    direct_url: str = ""

    firebase_project_id: str = ""
    firebase_api_key: str = ""
    firebase_service_account: str = ""
    firebase_service_account_path: str = ""
    firebase_community_project_id: str = ""
    firebase_community_service_account: str = ""
    firebase_community_service_account_path: str = ""
    firebase_live_project_id: str = ""
    firebase_live_service_account: str = ""
    firebase_live_service_account_path: str = ""

    jeko_api_key: str = ""
    jeko_api_key_id: str = ""
    jeko_store_id: str = ""
    jeko_webhook_secret: str = ""

    cloudinary_cloud_name: str = Field(default="", alias="CLOUDINARY_CLOUD_NAME")
    cloudinary_api_key: str = Field(default="", alias="CLOUDINARY_API_KEY")
    cloudinary_api_secret: str = Field(default="", alias="CLOUDINARY_API_SECRET")

    resend_api_key: str = ""
    waitlist_mail_from: str = "Yâmarché <noreply@yamarche.com>"
    supplier_mail_from: str = "Yâmarché <noreply@yamarche.com>"
    supplier_mail_to: str = "contact@yamarche.com"

    cron_secret: str = ""
    cart_reminder_idle_min: int = 30

    openrouter_api_key: str = ""
    openrouter_models: str = "google/gemma-4-31b-it:free,nvidia/nemotron-3.5-lightning:free,google/gemma-4-26b-a4b-it"

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def is_production(self) -> bool:
        return self.environment.lower() == "production"

    @property
    def postgres_configured(self) -> bool:
        return bool(self.database_url or self.direct_url)

    def validate_runtime(self) -> None:
        if self.is_production:
            if not self.database_url:
                raise RuntimeError("DATABASE_URL manquant côté serveur (Neon, chaîne poolée)")
            if not self.firebase_service_account and not self.firebase_service_account_path:
                raise RuntimeError("FIREBASE_SERVICE_ACCOUNT manquant côté serveur")
            if not self.firebase_project_id:
                raise RuntimeError("FIREBASE_PROJECT_ID manquant côté serveur")
            if not (self.firebase_api_key or os.environ.get("VITE_FIREBASE_API_KEY")):
                raise RuntimeError("FIREBASE_API_KEY manquant côté serveur")
            if (self.firebase_community_service_account or self.firebase_community_service_account_path) and not self.firebase_community_project_id:
                raise RuntimeError("FIREBASE_COMMUNITY_PROJECT_ID manquant côté serveur")
            if (self.firebase_live_service_account or self.firebase_live_service_account_path) and not self.firebase_live_project_id:
                raise RuntimeError("FIREBASE_LIVE_PROJECT_ID manquant côté serveur")


@lru_cache
def get_settings() -> Settings:
    return Settings()