import json
import sqlite3
from pathlib import Path

root = Path(__file__).resolve().parents[1]
database = root / "data" / "cnpj_database.db"
connection = sqlite3.connect(database, timeout=30)

exists = connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='municipios_por_uf'").fetchone()
columns = [row[1] for row in connection.execute("PRAGMA table_info(municipios_por_uf)")] if exists else []
counts = dict(connection.execute("SELECT uf, COUNT(*) FROM municipios_por_uf GROUP BY uf").fetchall()) if exists else {}
samples = {
    uf: connection.execute("SELECT municipio, nome_municipio FROM municipios_por_uf WHERE uf=? ORDER BY nome_municipio LIMIT 5", (uf,)).fetchall()
    for uf in ("SP", "CE", "DF")
} if exists else {}

report = {"exists": bool(exists), "columns": columns, "counts": counts, "samples": samples}
(root / "data" / "municipios_por_uf_check.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
connection.close()
print(json.dumps(report, ensure_ascii=False))
