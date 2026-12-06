import sqlite3
from pathlib import Path

root = Path(__file__).resolve().parents[1]
database = root / "data" / "cnpj_database.db"
connection = sqlite3.connect(database, timeout=30)

print("database", database)
print("table", connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='municipios'").fetchone())
print("columns", [row[1] for row in connection.execute("PRAGMA table_info(municipios)")])
print("count", connection.execute("SELECT COUNT(*) FROM municipios").fetchone()[0])
print("sample", connection.execute("SELECT * FROM municipios LIMIT 10").fetchall())
print("uf-index", connection.execute("SELECT name FROM sqlite_master WHERE type='index' AND name='idx_estabelecimentos_uf_municipio'").fetchone())
print("speed-test-count", connection.execute("SELECT COUNT(*) FROM municipios WHERE nome_municipio IS NOT NULL AND nome_municipio != ''").fetchone()[0])
connection.close()
