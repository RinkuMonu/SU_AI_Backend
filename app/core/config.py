import os
import warnings
from typing import List, Optional
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import model_validator

try:
    from jwt.warnings import InsecureKeyLengthWarning
    warnings.filterwarnings("ignore", category=InsecureKeyLengthWarning)
except ImportError:
    pass

class Settings(BaseSettings):
    ENVIRONMENT: str = "development"
    NODE_ENV: str = "development"
    FRONTEND_URL: str = "http://localhost:3000"
    CORS_ORIGINS: str = "http://localhost:3000,http://127.0.0.1:3000,http://localhost:3001,http://127.0.0.1:3001,http://localhost:5173,http://127.0.0.1:5173,https://dhandagrow.com,https://www.dhandagrow.com,https://api.dhandagrow.com"
    PORT: int = 8000

    MONGO_URI: str = "mongodb+srv://rinkuyadav9460_db_user:PJrNGHmujot6YovI@cluster0.wrmtwnk.mongodb.net/"
    DATABASE_NAME: str = "sevenunique_ai_db"

    JWT_SECRET_KEY: Optional[str] = "development-secret-key-unsafe"
    JWT_ACCESS_SECRET: str = "development_access_secret"
    JWT_REFRESH_SECRET: str = "development_refresh_secret"
    TOKEN_ENCRYPTION_KEY: str = "development_encryption_key"
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24 * 365 * 5  # 5 years (persistent until logout)
    REFRESH_TOKEN_EXPIRE_DAYS: int = 365 * 5  # 5 years

    AI_PROVIDER: str = "openai"
    OPENAI_API_KEY: Optional[str] = None
    OPENAI_TEXT_MODEL: str = "gpt-4.1-mini"
    OPENAI_IMAGE_MODEL: str = "gpt-image-2"
    OPENAI_REASONING_MODEL: str = "gpt-4.1-mini"
    OPENAI_STT_MODEL: str = "whisper-1"
    VIDEO_PROVIDER: str = "mock"
    VOICE_PROVIDER: str = "edge-tts"
    REEL_USE_NEURAL_VOICE: bool = True
    VIDEO_API_KEY: Optional[str] = None
    RUNWAYML_API_SECRET: Optional[str] = None
    RUNWAY_API_VERSION: str = "2024-11-06"
    RUNWAY_VIDEO_MODEL: str = "gemini_omni_flash_1.2"
    RUNWAY_VIDEO_QUALITY: str = "360p"
    REEL_RENDER_MODE: str = "full_ai"
    REEL_COST_MODE: str = "premium"
    REEL_HYBRID_MAX_AI_CLIPS: int = 6
    LIPSYNC_PROVIDER: str = "auto"  # auto | fal | sync_labs | none
    FAL_KEY: Optional[str] = None
    FAL_LIPSYNC_MODEL: str = "fal-ai/sync-lipsync/v2"
    SYNC_API_KEY: Optional[str] = None
    SYNC_LABS_MODEL: str = "lipsync-2"
    IMAGE_API_KEY: Optional[str] = None
    IMAGE_API_URL: Optional[str] = None
    GROQ_API_KEY: str | None = None
    GROQ_MODEL: str = "llama-3.1-70b-versatile"

    # Speech-to-Text (STT) configuration
    STT_PROVIDER: str = "auto"
    STT_GROQ_MODEL: str = "whisper-large-v3"
    STT_OPENAI_MODEL: str = "whisper-1"
    STT_MAX_AUDIO_SIZE_MB: int = 25
    JWT_SECRET: Optional[str] = None
    MONGODB_URI: Optional[str] = None

    FASHION_IMAGE_PROVIDER: str = "openai"
    FASHION_IMAGE_API_KEY: str | None = None
    VIRTUAL_TRYON_PROVIDER: str = "openai"
    VIRTUAL_TRYON_API_KEY: str | None = None

    INSTAGRAM_APP_ID: str | None = None
    INSTAGRAM_APP_SECRET: str | None = None
    INSTAGRAM_APPID: str | None = None
    INSTAGRAM_SECTRET: str | None = None
    INSTAGRAM_SECRET: str | None = None
    INSTAGRAM_API_VERSION: str = "v21.0"
    INSTAGRAM_REDIRECT_URI: str = "http://localhost:8000/api/instagram/callback"

    FACEBOOK_APP_ID: str | None = None
    FACEBOOK_APP_SECRET: str | None = None
    FACEBOOK_API_VERSION: str = "v19.0"
    FACEBOOK_REDIRECT_URI: str = "https://api.dhandagrow.com/api/facebook/callback"
    FACEBOOK_SCOPES: str = "public_profile,email,pages_show_list,pages_read_engagement,pages_manage_posts,instagram_basic,instagram_content_publish"
    FACEBOOK_IG_CONFIG_ID: Optional[str] = None
    GOOGLE_CLIENT_ID: Optional[str] = None
    GOOGLE_CLIENT_SECRET: Optional[str] = None
    GOOGLE_REDIRECT_URI: str = "https://api.dhandagrow.com/api/v1/auth/google/callback"
    GOOGLE_CALLBACK_URL: str = "https://api.dhandagrow.com/api/v1/auth/google/callback"
    google_client_id: Optional[str] = None
    google_client_secret: Optional[str] = None
    NEXT_PUBLIC_GOOGLE_CLIENT_ID: Optional[str] = None
    # LinkedIn OAuth
    LINKEDIN_CLIENT_ID: Optional[str] = None
    LINKEDIN_CLIENT_SECRET: Optional[str] = None
    Linkedin_client_id: Optional[str] = None
    Linkedin_client_secret: Optional[str] = None
    LINKEDIN_REDIRECT_URI: str = "https://dhandagrow.com/login/user"
    LINKEDIN_SCOPES: str = "openid profile email w_member_social"

    BACKEND_URL: str = "http://localhost:8000"
    NEXT_PUBLIC_API_URL: str | None = None

    SMTP_HOST: str | None = "smtp.gmail.com"
    SMTP_PORT: int = 587
    SMTP_USERNAME: str | None = None
    SMTP_PASSWORD: str | None = None
    SMTP_FROM_EMAIL: str = "noreply@dhandagrow.com"
    SMTP_USER: str | None = None
    SMTP_PASS: str | None = None
    SMTP_FROM: str | None = None

    # Cashfree Subscriptions & AutoPay (Recurring)
    CASHFREE_APP_ID: str = ""
    CASHFREE_SECRET_KEY: str = ""
    CASHFREE_ENV: str = "PROD"
    CASHFREE_API_VERSION: str = "2025-01-01"
    CASHFREE_FLOW: str = "SUBSCRIPTION"
    CASHFREE_RETURN_URL: Optional[str] = None
    
    GEOAPIFY_API_KEY: str = ""
    FIRECRAWL_API_KEY: Optional[str] = None
    FIRECRAWL_API_URL: str = "https://api.firecrawl.dev/v1/scrape"
    GOOGLE_MAPS_API_KEY: Optional[str] = None
    GOOGLE_MAP_API_KEY: Optional[str] = None

    def get_google_maps_api_key(self) -> str:
        import os
        return (
            self.GOOGLE_MAPS_API_KEY
            or self.GOOGLE_MAP_API_KEY
            or os.getenv("GOOGLE_MAPS_API_KEY", "")
            or os.getenv("GOOGLE_MAP_API_KEY", "")
        ).strip()

    def get_public_url(self, path: Optional[str]) -> str:
        """Converts a local media path into a fully qualified public URL using BACKEND_URL."""
        if not path:
            return ""
        import re
        base = (self.BACKEND_URL or "https://untapped-petite-shallot.ngrok-free.dev").rstrip("/")
        # If path points to localhost/127.0.0.1 or a stale ngrok URL for local media, rewrite to active BACKEND_URL
        if "localhost" in path or "127.0.0.1" in path:
            return re.sub(r"^https?://(localhost|127\.0\.0\.1)(:\d+)?", base, path)
        if "ngrok" in path and any(seg in path for seg in ("/uploads/", "/media/", "/assets/", "/static/")):
            path = re.sub(r"^https?://[^/]+", "", path)
        if path.startswith("http://") or path.startswith("https://"):
            return path
        clean_path = path if path.startswith("/") else f"/{path}"
        if base:
            return f"{base}{clean_path}"
        return clean_path

    @property
    def CORS_ORIGINS_LIST(self) -> List[str]:
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]

    @model_validator(mode="after")
    def resolve_smtp_settings(self):
        if not self.SMTP_USERNAME and self.SMTP_USER:
            self.SMTP_USERNAME = self.SMTP_USER
        if not self.SMTP_PASSWORD and self.SMTP_PASS:
            self.SMTP_PASSWORD = self.SMTP_PASS.replace(" ", "")
        elif self.SMTP_PASSWORD:
            self.SMTP_PASSWORD = self.SMTP_PASSWORD.replace(" ", "")
        if self.SMTP_FROM:
            self.SMTP_FROM_EMAIL = self.SMTP_FROM
        elif self.SMTP_USERNAME and self.SMTP_FROM_EMAIL == "noreply@dhandagrow.com":
            self.SMTP_FROM_EMAIL = self.SMTP_USERNAME
                # Resolve LinkedIn settings
        if not self.LINKEDIN_CLIENT_ID and self.Linkedin_client_id:
            self.LINKEDIN_CLIENT_ID = self.Linkedin_client_id
        if not self.LINKEDIN_CLIENT_SECRET and self.Linkedin_client_secret:
            self.LINKEDIN_CLIENT_SECRET = self.Linkedin_client_secret

        if self.NEXT_PUBLIC_API_URL and self.BACKEND_URL == "http://localhost:8000":
            self.BACKEND_URL = self.NEXT_PUBLIC_API_URL
        if not self.INSTAGRAM_APP_ID and self.INSTAGRAM_APPID:
            self.INSTAGRAM_APP_ID = self.INSTAGRAM_APPID
        if not self.INSTAGRAM_APP_SECRET and (self.INSTAGRAM_SECTRET or self.INSTAGRAM_SECRET):
            self.INSTAGRAM_APP_SECRET = self.INSTAGRAM_SECTRET or self.INSTAGRAM_SECRET
        if not self.JWT_SECRET_KEY and self.JWT_SECRET:
            self.JWT_SECRET_KEY = self.JWT_SECRET
        if self.JWT_SECRET and self.JWT_ACCESS_SECRET == "development_access_secret":
            self.JWT_ACCESS_SECRET = self.JWT_SECRET
        if not self.GOOGLE_CLIENT_ID:
            self.GOOGLE_CLIENT_ID = self.google_client_id or self.NEXT_PUBLIC_GOOGLE_CLIENT_ID
        if not self.GOOGLE_CLIENT_SECRET and self.google_client_secret:
            self.GOOGLE_CLIENT_SECRET = self.google_client_secret
        if self.MONGODB_URI and (not self.MONGO_URI or self.MONGO_URI == "mongodb://localhost:27017"):
            self.MONGO_URI = self.MONGODB_URI
        if not self.MSG91_WHATSAPP_AUTHKEY and os.getenv("MSG91_WHATSAPP_AUTHKEY"):
            self.MSG91_WHATSAPP_AUTHKEY = os.getenv("MSG91_WHATSAPP_AUTHKEY")
        if not self.FAST2SMS_API_KEY and os.getenv("FAST2SMS_API_KEY"):
            self.FAST2SMS_API_KEY = os.getenv("FAST2SMS_API_KEY")
        if not self.FAST2SMS_OTP_ID and os.getenv("FAST2SMS_OTP_ID"):
            self.FAST2SMS_OTP_ID = os.getenv("FAST2SMS_OTP_ID")
        if os.getenv("FAST2SMS_SENDER_ID"):
            self.FAST2SMS_SENDER_ID = os.getenv("FAST2SMS_SENDER_ID")
        if os.getenv("FAST2SMS_DLT_MESSAGE_ID"):
            self.FAST2SMS_DLT_MESSAGE_ID = os.getenv("FAST2SMS_DLT_MESSAGE_ID")
        if os.getenv("FAST2SMS_ROUTE"):
            self.FAST2SMS_ROUTE = os.getenv("FAST2SMS_ROUTE")
        if os.getenv("FAST2SMS_VARIABLES_FORMAT"):
            self.FAST2SMS_VARIABLES_FORMAT = os.getenv("FAST2SMS_VARIABLES_FORMAT")
        if not self.OPENAI_API_KEY and os.getenv("OPENAI_API_KEY"):
            self.OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
        if not self.RUNWAYML_API_SECRET and os.getenv("RUNWAYML_API_SECRET"):
            self.RUNWAYML_API_SECRET = os.getenv("RUNWAYML_API_SECRET")
        if self.RUNWAYML_API_SECRET and (not self.VIDEO_PROVIDER or self.VIDEO_PROVIDER == "mock"):
            self.VIDEO_PROVIDER = "runway"
        if os.getenv("RUNWAY_VIDEO_MODEL"):
            self.RUNWAY_VIDEO_MODEL = os.getenv("RUNWAY_VIDEO_MODEL")
        if os.getenv("OPENAI_IMAGE_MODEL"):
            self.OPENAI_IMAGE_MODEL = os.getenv("OPENAI_IMAGE_MODEL")
        return self


    # SMS / MSG91 Configuration
    SMS_PROVIDER: str = "msg91"
    MSG91_AUTH_KEY: str | None = None
    MSG91_TEMPLATE_ID_N_REG: str | None = None
    MSG91_TEMPLATE_ID_FOR_LOG: str | None = None
    MSG91_TEMPLATE_ID_FOR_FORGET_PASWORD: str | None = None
    MSG91_TEMPLATE_ID_FOR_RESET_MPIN: str | None = None

    # Fast2SMS Configuration
    FAST2SMS_API_KEY: Optional[str] = None
    FAST2SMS_OTP_ID: Optional[str] = None
    FAST2SMS_SENDER_ID: str = "DGROW"
    FAST2SMS_DLT_MESSAGE_ID: str = "229008"
    FAST2SMS_ROUTE: str = "dlt"
    FAST2SMS_VARIABLES_FORMAT: str = "{otp}|10"

    # MSG91 WhatsApp Configuration
    MSG91_WHATSAPP_AUTHKEY: Optional[str] = None
    MSG91_WHATSAPP_INTEGRATED_NUMBER: str = "917733886507"
    MSG91_WHATSAPP_TEMPLATE_NAME: str = "otp_template"
    MSG91_WHATSAPP_LANGUAGE: str = "en"
    MSG91_WHATSAPP_NAMESPACE: str = "a84d2159_8fa6_4354_9967_74f013129d57"

    # MSG91 Email Configuration
    MSG91_EMAIL_API_URL: str = "https://control.msg91.com/api/v5/email/send"
    MSG91_AUTHKEY: Optional[str] = None
    MSG91_EMAIL_AUTH_KEY: Optional[str] = None
    MSG91_REGISTERED_DOMAIN: Optional[str] = None
    MSG91_FROM_EMAIL: Optional[str] = None
    MSG91_AUTO_DEBIT_TEMPLATE: str = "autopay_debit_initiated"
    MSG91_PAYMENT_FAILED_TEMPLATE: str = "payment_failed_28"
    MSG91_LOGIN_TEMPLATE: str = "login_templete"

    COMPANY_NAME: str = "Dhanda Grow"
    SUPPORT_EMAIL: str = "support@dhandagrow.com"
    SECURITY_URL: str = "https://dhandagrow.com/security"
    ADMIN_EMAIL: str = "admin@dhandagrow.com"
    ADMIN_INITIAL_PASSWORD: str = "Dhandagrow@0041"

    # Legacy aliases
    MSG91_EMAIL_TEMPLATE_ID: str = "autopay_debit_initiated"
    MSG91_EMAIL_PAYMENT_FAILED_TEMPLATE_ID: str = "payment_failed_28"
    MSG91_EMAIL_FROM_EMAIL: str = "DhandaGrow@dhandagrow.com"
    MSG91_EMAIL_FROM_NAME: str = "DhandaGrow"
    MSG91_EMAIL_DOMAIN: str = "dhandagrow.com"
    MSG91_EMAIL_REPLY_TO: Optional[str] = "dhandagrow@dhandagrow.com"

    def get_msg91_email_auth_key(self) -> Optional[str]:
        return self.MSG91_AUTHKEY or self.MSG91_EMAIL_AUTH_KEY or self.MSG91_AUTH_KEY or os.getenv("MSG91_AUTHKEY")

    def get_msg91_registered_domain(self) -> str:
        return self.MSG91_REGISTERED_DOMAIN or self.MSG91_EMAIL_DOMAIN or os.getenv("MSG91_REGISTERED_DOMAIN") or "dhandagrow.com"

    def get_msg91_from_email(self) -> str:
        domain = self.get_msg91_registered_domain()
        return self.MSG91_FROM_EMAIL or self.MSG91_EMAIL_FROM_EMAIL or os.getenv("MSG91_FROM_EMAIL") or f"DhandaGrow@{domain}"

    _backend_env = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env")
    model_config = SettingsConfigDict(env_file=(_backend_env, ".env"), env_file_encoding="utf-8", extra="allow")


settings = Settings()