
from pathlib import Path

import psycopg
from psycopg import sql
import sqlglot

from .config import settings


TABLES = [
    "ROL",
    "USUARIO",
    "USUARIO_ROL",
    "TOKEN_RECUPERACION",
    "ACCION_ADMIN",
    "PERFIL",
    "PREFERENCIAS",
    "HABITACION",
    "FOTOGRAFIAS",
    "SOLICITUD",
    "CONTRATO",
    "EVALUACION",
    "DOCUMENTO_PDF",
    "REGISTRO_CORREO",
]


def main():
    sql_file = Path(__file__).resolve().parent.parent / "db_vivienda.sql"

    if not sql_file.exists():
        raise FileNotFoundError(f"No se encontró: {sql_file}")

    source = sql_file.read_text(encoding="utf-8")
    statements = sqlglot.parse(source, read="mysql")

    inserts = [
        statement
        for statement in statements
        if statement is not None and statement.key == "insert"
    ]

    if len(inserts) != 10:
        raise RuntimeError(
            f"Se esperaban 10 INSERT, pero se encontraron {len(inserts)}"
        )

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

            # Comprobar que ninguna tabla tenga datos.
            for table in TABLES:
                cur.execute(
                    sql.SQL("SELECT COUNT(*) FROM {}").format(
                        sql.Identifier(table)
                    )
                )
                count = cur.fetchone()[0]

                if count != 0:
                    raise RuntimeError(
                        f"La tabla {table} ya contiene {count} registros. "
                        "Se cancela la importación."
                    )

            print("Las 14 tablas están vacías.")
            print("Iniciando importación...")

            total = 0

            # Ejecutar los INSERT convertidos, en orden.
            for statement in inserts:
                converted = statement.sql(
                    dialect="postgres",
                    identify=True
                )

                cur.execute(converted, prepare=False)

                table = statement.this.name
                inserted = cur.rowcount
                total += inserted

                print(f"{table}: {inserted} registros importados")

            if total != 37:
                raise RuntimeError(
                    f"Se esperaban 37 registros, pero se importaron {total}"
                )

    print("\nIMPORTACIÓN COMPLETADA")
    print(f"Total de registros importados: {total}")


if __name__ == "__main__":
    main()

