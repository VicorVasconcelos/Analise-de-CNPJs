import json
import sqlite3
from pathlib import Path

root = Path(__file__).resolve().parents[1]
database = root / "data" / "cnpj_database.db"
report_path = root / "data" / "active_database_validation.json"

connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
report = {
    "database": str(database),
    "size_bytes": database.stat().st_size,
    "integrity": connection.execute("PRAGMA integrity_check").fetchone()[0],
}
for table in ("empresas", "estabelecimentos", "socios", "simples", "cnaes", "municipios", "naturezas", "qualificacoes", "paises", "motivos"):
    report[table] = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
report["portes"] = connection.execute("SELECT porte, COUNT(*) FROM empresas GROUP BY porte ORDER BY porte").fetchall()
connection.close()
report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print(report_path)
