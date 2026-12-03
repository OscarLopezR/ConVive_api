
from pathlib import Path
import sqlglot

sql_file = Path(__file__).resolve().parent.parent / "db_vivienda.sql"
source = sql_file.read_text(encoding="utf-8")

statements = sqlglot.parse(source, read="mysql")

inserts = [
    statement
    for statement in statements
    if statement is not None and statement.key == "insert"
]

print(f"INSERT detectados: {len(inserts)}")

for index, statement in enumerate(inserts, start=1):
    converted = statement.sql(
        dialect="postgres",
        identify=True
    )

    print(f"\n--- INSERT {index} ---")
    print(converted[:1200])
