"""Configuración leída de variables de entorno (o de un archivo .env)."""
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _bool(value: str | None, default: bool = False) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in ("1", "true", "si", "sí", "yes", "on")


@dataclass
class Settings:
    access_token: str
    phone_number_id: str
    waba_id: str
    graph_api_version: str
    webhook_verify_token: str
    app_secret: str
    default_country_code: str
    send_rate_per_second: float
    app_user: str
    app_password: str
    demo_flag: bool
    database_path: str

    @classmethod
    def from_env(cls) -> "Settings":
        db_path = os.getenv("DATABASE_PATH", "data/whatsapp_sender.db")
        if not os.path.isabs(db_path):
            db_path = str(BASE_DIR / db_path)
        return cls(
            access_token=os.getenv("WHATSAPP_TOKEN", "").strip(),
            phone_number_id=os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip(),
            waba_id=os.getenv("WHATSAPP_WABA_ID", "").strip(),
            graph_api_version=os.getenv("GRAPH_API_VERSION", "v23.0").strip(),
            webhook_verify_token=os.getenv("WEBHOOK_VERIFY_TOKEN", "").strip(),
            app_secret=os.getenv("META_APP_SECRET", "").strip(),
            default_country_code=os.getenv("DEFAULT_COUNTRY_CODE", "54").strip().lstrip("+"),
            send_rate_per_second=max(0.1, float(os.getenv("SEND_RATE_PER_SECOND", "10"))),
            app_user=os.getenv("APP_USER", "admin").strip(),
            app_password=os.getenv("APP_PASSWORD", ""),
            demo_flag=_bool(os.getenv("DEMO_MODE"), False),
            database_path=db_path,
        )

    @property
    def demo_mode(self) -> bool:
        """En modo demo no se llama a Meta: se simulan plantillas y envíos."""
        return self.demo_flag or not self.access_token

    @property
    def missing_credentials(self) -> list[str]:
        missing = []
        if not self.access_token:
            missing.append("WHATSAPP_TOKEN")
        if not self.phone_number_id:
            missing.append("WHATSAPP_PHONE_NUMBER_ID")
        if not self.waba_id:
            missing.append("WHATSAPP_WABA_ID")
        return missing


settings = Settings.from_env()
