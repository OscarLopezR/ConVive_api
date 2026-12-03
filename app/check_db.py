
"""Diagnóstico de conexión con YugabyteDB Aeon. Uso: python -m app.check_db"""

from sqlalchemy import text

from .database import engine
from .config import settings


print("Host:", settings.DB_HOST)
print("Puerto:", settings.DB_PORT)
print("Base de datos:", settings.DB_NAME)
print("Usuario:", settings.DB_USER)
print("Certificado configurado:", "SI" if settings.DB_SSLROOTCERT else "NO")

try:
    with engine.connect() as conn:
        result = conn.execute(
            text("SELECT current_database(), current_user, version()")
        ).one()

        print("\nCONEXION EXITOSA")
        print("Base de datos:", result[0])
        print("Usuario conectado:", result[1])
        print("Servidor:", result[2])

except Exception as exc:
    print("\nFALLO DE CONEXION")
    print(type(exc).__name__, "-", str(exc).splitlines()[0])
