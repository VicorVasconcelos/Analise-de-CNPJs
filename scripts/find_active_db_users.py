import psutil
from pathlib import Path

root = Path(__file__).resolve().parents[1]
targets = {
    str(root / "data" / "cnpj_database.db").lower(),
    str(root / "data" / "cnpj_database.db-wal").lower(),
}

for process in psutil.process_iter(["pid", "name", "cmdline"]):
    try:
        matches = [f.path for f in process.open_files() if f.path.lower() in targets]
        if matches:
            print(process.pid, process.info.get("name"), " ".join(process.info.get("cmdline") or []))
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        pass
