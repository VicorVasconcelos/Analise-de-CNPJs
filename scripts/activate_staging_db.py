import os
from datetime import datetime
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[1]
ACTIVE = ROOT / "data" / "cnpj_database.db"
STAGING = ROOT / "data" / "cnpj_database_staging.db"
BACKUP = ROOT / "data" / ("cnpj_database_before_2026-11_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".db")

if not STAGING.is_file():
    raise SystemExit("Staging nao encontrado")
if not ACTIVE.is_file():
    raise SystemExit("Banco ativo nao encontrado")

for process in psutil.process_iter(["pid"]):
    try:
        for connection in process.net_connections(kind="inet"):
            if connection.status == psutil.CONN_LISTEN and connection.laddr and connection.laddr.port == 5000:
                process.terminate()
                process.wait(timeout=10)
                break
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        pass

for suffix in ("-wal", "-shm", "-journal"):
    auxiliary = Path(str(ACTIVE) + suffix)
    if auxiliary.exists():
        auxiliary.unlink()

os.replace(ACTIVE, BACKUP)
os.replace(STAGING, ACTIVE)
print(f"BACKUP={BACKUP}")
print(f"ACTIVE={ACTIVE}")
print(f"ACTIVE_SIZE_BYTES={ACTIVE.stat().st_size}")
