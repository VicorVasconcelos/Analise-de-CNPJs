import os
from pathlib import Path

root = Path(__file__).resolve().parents[1]
active = root / "data" / "cnpj_database.db"
staging = root / "data" / "cnpj_database_staging.db"

if active.exists():
    raise SystemExit("O banco ativo ja existe; ativacao abortada")
if not staging.exists():
    raise SystemExit("O staging nao existe")

os.replace(staging, active)
print("activated")
print(f"active={active}")
print(f"size_bytes={active.stat().st_size}")
