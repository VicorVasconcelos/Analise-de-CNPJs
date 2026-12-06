import psutil
from pathlib import Path

stage = Path(__file__).resolve().parents[1] / "data" / "cnpj_database_staging.db"
target = str(stage).lower()

for process in psutil.process_iter(["pid", "name", "cmdline"]):
    try:
        matches = [f.path for f in process.open_files() if f.path.lower() == target]
        if matches:
            print(process.pid, process.info.get("name"), " ".join(process.info.get("cmdline") or []))
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        pass
