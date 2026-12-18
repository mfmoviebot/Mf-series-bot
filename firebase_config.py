"""Firebase Admin SDK bootstrap supporting JSON and Base64 environment values."""
import base64, json, logging, os
from pathlib import Path
import firebase_admin
from firebase_admin import credentials, db
from config import Config

log = logging.getLogger(__name__)

def initialize_firebase(cfg: Config):
    if firebase_admin._apps:
        return db.reference("/")
    raw = cfg.firebase_service_account.strip()
    try:
        if not raw and cfg.firebase_service_account_file:
            raw = Path(cfg.firebase_service_account_file).read_text(encoding="utf-8").strip()
        try:
            info = json.loads(raw)
        except json.JSONDecodeError:
            info = json.loads(base64.b64decode(raw, validate=True).decode("utf-8"))
        if not isinstance(info, dict) or not info.get("private_key") or not info.get("client_email"):
            raise ValueError("Service account JSON is missing required fields")
        credential = credentials.Certificate(info)
        firebase_admin.initialize_app(credential, {"databaseURL": cfg.firebase_database_url})
        # Minimal connectivity check; do not dump returned data or credentials.
        db.reference("/settings").get()
        log.info("Firebase Admin SDK initialized and database reachable")
        return db.reference("/")
    except Exception:
        log.exception("Firebase initialization failed (credential contents suppressed)")
        raise RuntimeError("Firebase initialization failed; verify the service account and database URL") from None
