import os
import time
from pathlib import Path

import psutil

root = Path(__file__).resolve().parents[1]
active = root / "data" / "cnpj_database.db"
staging = root / "data" / "cnpj_database_staging.db"

for process in psutil.process_iter(["pid", "name", "cmdline"]):
    try:
        cmdline = " ".join(process.info.get("cmdline") or [])
        if "src\\app.py" in cmdline:
            process.terminate()
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        pass

time.sleep(3)

if active.exists():
    raise SystemExit("Banco ativo ainda existe")
if not staging.exists():
    raise SystemExit("Staging nao existe")

os.replace(staging, active)
print("activated")
print(active)
print(active.stat().st_size)
