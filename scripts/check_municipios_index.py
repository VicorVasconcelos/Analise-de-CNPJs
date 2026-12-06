import sqlite3
from pathlib import Path

root = Path(__file__).resolve().parents[1]
database = root / "data" / "cnpj_database.db"
connection = sqlite3.connect(database, timeout=5)
row = connection.execute(
    "SELECT name FROM sqlite_master WHERE type='index' AND name=?",
    ("idx_estabelecimentos_uf_municipio",),
).fetchone()
result = row[0] if row else "NOT_CREATED"
print(result)
(root / "data" / "municipios_index_check.txt").write_text(result, encoding="utf-8")
connection.close()
