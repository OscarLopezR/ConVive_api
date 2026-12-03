
from pathlib import Path
import psycopg

from .config import settings


# Archivo SQL ubicado en la raíz del proyecto
sql_file = Path(__file__).resolve().parent.parent / "db_vivienda_yugabyte.sql"

if not sql_file.exists():
    raise FileNotFoundError(f"No se encontró el archivo: {sql_file}")

sql_script = sql_file.read_text(encoding="utf-8")

print("Conectando con YugabyteDB...")

with psycopg.connect(
    host=settings.DB_HOST,
    port=settings.DB_PORT,
    dbname=settings.DB_NAME,
    user=settings.DB_USER,
    password=settings.DB_PASSWORD,
    sslmode="verify-full",
    sslrootcert=settings.DB_SSLROOTCERT,
) as conn:
    with conn.cursor() as cur:
        cur.execute(sql_script, prepare=False)

print("ESQUEMA CREADO CORRECTAMENTE")
