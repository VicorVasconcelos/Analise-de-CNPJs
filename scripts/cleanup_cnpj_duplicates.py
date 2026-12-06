from pathlib import Path
import psutil

root = Path(__file__).resolve().parents[1]
data = root / "data"

for process in psutil.process_iter(["pid", "name", "cmdline"]):
    try:
        cmdline = " ".join(process.info.get("cmdline") or [])
        if "src\\app.py" in cmdline:
            process.terminate()
            process.wait(timeout=10)
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        pass

active = data / "cnpj_database.db"
staging = data / "cnpj_database_staging.db"
removed = []

if staging.exists():
    try:
        staging.unlink()
        removed.append(str(staging))
    except PermissionError:
        print(f"BLOQUEADO: {staging}")

for backup in data.glob("cnpj_database_before_2026-11*.db"):
    try:
        backup.unlink()
        removed.append(str(backup))
    except PermissionError:
        print(f"BLOQUEADO: {backup}")

print("ATIVO=" + str(active))
print("ATIVO_EXISTE=" + str(active.exists()))
print("REMOVIDOS=" + repr(removed))
