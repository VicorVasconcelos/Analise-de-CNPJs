import json
import os
import psutil
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
STAGING_DB = REPO_ROOT / "data" / "cnpj_database_staging.db"
PROGRESS_FILE = REPO_ROOT / "data" / "import_progress.json"


def find_process() -> psutil.Process | None:
    candidates = []
    for process in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            cmdline = " ".join(process.info.get("cmdline") or [])
            if "import_rfb_month.py" not in cmdline:
                continue
            candidates.append(process)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    if not candidates:
        return None

    return max(candidates, key=lambda process: process.memory_info().rss)


def human_gb(value: int) -> str:
    return f"{value / 1024 / 1024 / 1024:.3f} GB"


def main() -> None:
    print("Monitoramento iniciado. Atualização a cada 15 segundos.")
    while True:
        os.system("cls")
        process = find_process()
        print("ATUALIZACAO DA IMPORTACAO CNPJ 2026-11")
        print("=" * 58)

        if process:
            with process.oneshot():
                cpu = process.cpu_percent(interval=0.5)
                memory = process.memory_info().rss
                elapsed = int(time.time() - process.create_time())
                print(f"Processo: PID {process.pid} | Python import_rfb_month.py")
                print(f"Estado: {process.status()} | CPU atual: {cpu:.1f}% | CPU acumulada: {process.cpu_times().user + process.cpu_times().system:.0f}s")
                print(f"Tempo rodando: {elapsed // 60}m {elapsed % 60}s | RAM: {memory / 1024 / 1024:.1f} MB")
        else:
            print("Processo: nao encontrado")

        if STAGING_DB.exists():
            stat = STAGING_DB.stat()
            print(f"Staging: {human_gb(stat.st_size)}")
            print(f"Ultima gravacao: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(stat.st_mtime))}")
        else:
            print("Staging: arquivo ainda nao criado")

        free_bytes = psutil.disk_usage(str(REPO_ROOT.drive)).free
        print(f"Espaco livre no disco C: {human_gb(free_bytes)}")

        if PROGRESS_FILE.exists():
            try:
                progress = json.loads(PROGRESS_FILE.read_text(encoding="utf-8"))
                print(f"Etapa: {progress.get('stage', 'desconhecida')}")
                print(f"Detalhe: {progress.get('detail', '')}")
                print(f"Atualizado: {progress.get('updated_at', '')}")
                if "archive_index" in progress:
                    print(f"Arquivo: {progress['archive_index']}/{progress['archive_count']}")
                if "aggregate_index" in progress:
                    print(f"Agregado: {progress['aggregate_index']}/{progress['aggregate_count']}")
            except json.JSONDecodeError:
                print("Etapa: JSON de progresso temporariamente indisponivel")
        else:
            print("Etapa detalhada: arquivo de progresso ainda nao criado pelo processo atual")

        print("=" * 58)
        print("Ctrl+C neste terminal para parar apenas o monitor.")
        time.sleep(15)


if __name__ == "__main__":
    main()
