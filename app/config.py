
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Conexión YugabyteDB Aeon (YSQL)
    DB_HOST: str = "mx-central-1.0f172408-8930-40be-8e39-5b9f2fa52f75.aws.yugabyte.cloud"
    DB_PORT: int = 5433
    DB_NAME: str = "dbvivienda"
    DB_USER: str = "admin"
    DB_PASSWORD: str = ""
    DB_SSLROOTCERT: str = ""

    SECRET_KEY: str = "dev-secret-change-me"
    ACCESS_TOKEN_MINUTES: int = 60
    RESET_TOKEN_MINUTES: int = 30
    FRONTEND_URL: str = "http://localhost:4200"

    # Archivos
    UPLOADS_DIR: str = "uploads"
    PRIVATE_DOCS_DIR: str = "private_docs"

    # Correo
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM: str = "no-reply@convive.local"


settings = Settings()
