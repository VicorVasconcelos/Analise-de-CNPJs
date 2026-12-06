import sqlite3
import sys
from pathlib import Path

if len(sys.argv) != 2:
    print("Uso: validate_cnpj_database.py CAMINHO_DO_BANCO")
    raise SystemExit(2)

path = Path(sys.argv[1])
if not path.is_file():
    print(f"ERRO: banco nao encontrado: {path}")
    raise SystemExit(1)

connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
print(f"integrity={integrity}")
for table in ("empresas", "estabelecimentos", "socios", "simples"):
    count = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    print(f"{table}={count}")
connection.close()
