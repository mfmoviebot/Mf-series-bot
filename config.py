import os

class Config:
    API_ID = int(os.getenv("API_ID", "0"))
    API_HASH = os.getenv("API_HASH", "")
    BOT_TOKEN = os.getenv("BOT_TOKEN", "")
    # Accept the variable names already used by Render and the project docs.
    MONGO_URI = (
        os.getenv("DB_URL")
        or os.getenv("MONGO_URI")
        or os.getenv("MONGO_URL", "")
    )
    DATABASE_NAME = os.getenv("DATABASE_NAME", "mf_autofilter")
    ADMIN_IDS = {
        int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",")
        if x.strip().lstrip("-").isdigit()
    }
    OWNER_ID = int(os.getenv("OWNER_ID", "0") or 0)
    PORT = int(os.getenv("PORT", "10000"))
    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
    WORKDIR = os.getenv("WORKDIR", ".")

    @classmethod
    def validate(cls):
        missing = []
        for key in ("API_ID", "API_HASH", "BOT_TOKEN", "MONGO_URI"):
            if not getattr(cls, key):
                missing.append(key)
        if missing:
            raise RuntimeError("Missing required environment variables: " + ", ".join(missing))
