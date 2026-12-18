"""Validated environment configuration. Never log secret values."""
import os
from dataclasses import dataclass


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value

@dataclass(frozen=True)
class Config:
    api_id: int
    api_hash: str
    bot_token: str
    admin_ids: frozenset[int]
    owner_id: int
    firebase_database_url: str
    firebase_service_account: str
    log_channel_id: int | None
    port: int


def load_config() -> Config:
    try:
        api_id = int(_required("API_ID"))
        owner_id = int(_required("OWNER_ID"))
        admins = frozenset(int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip())
        log_channel_id = int(os.environ["LOG_CHANNEL_ID"]) if os.getenv("LOG_CHANNEL_ID") else None
        port = int(os.getenv("PORT", "10000"))
    except ValueError as exc:
        raise RuntimeError("API_ID, OWNER_ID, ADMIN_IDS, LOG_CHANNEL_ID and PORT must contain valid integers") from exc
    return Config(api_id, _required("API_HASH"), _required("BOT_TOKEN"), admins, owner_id,
                  _required("FIREBASE_DATABASE_URL"), _required("FIREBASE_SERVICE_ACCOUNT"), log_channel_id, port)
