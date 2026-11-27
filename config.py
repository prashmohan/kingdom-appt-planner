import os

from dotenv import load_dotenv

load_dotenv()


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-key-for-internal-use-only-123")
    SUPERADMIN_SECRET = os.environ.get(
        "SUPERADMIN_SECRET", "dev-superadmin-secret-change-me"
    )
    DATABASE_PATH = os.environ.get("DATABASE_PATH", "data/planner.db")
    ENABLE_SCREENSHOT_UPLOAD = (
        os.environ.get("ENABLE_SCREENSHOT_UPLOAD", "false").lower() == "true"
    )
    GA_MEASUREMENT_ID = os.environ.get("GA_MEASUREMENT_ID")
    EXTERNAL_API_SECRET = os.environ.get("EXTERNAL_API_SECRET")
    MIGHTPULSE_API_KEY = os.environ.get("MIGHTPULSE_API_KEY")
    MIGHTPULSE_BASE_URL = os.environ.get(
        "MIGHTPULSE_BASE_URL", "https://api.mightpulse.com/v1"
    )
    MAX_SCREENSHOT_COUNT = 5
    MAX_SCREENSHOT_FILE_SIZE = 5 * 1024 * 1024  # 5MB per screenshot
    MAX_CONTENT_LENGTH = (
        20 * 1024 * 1024
    )  # 20MB total upload limit for multi-screenshots

    # Session cookie security defaults
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = os.environ.get("SESSION_COOKIE_SAMESITE", "Lax")
    SESSION_COOKIE_SECURE = (
        os.environ.get("SESSION_COOKIE_SECURE", "false").lower() == "true"
    )
