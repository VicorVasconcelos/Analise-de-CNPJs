import argparse
import csv
import json
import sqlite3
import sys
import time
import zipfile
from pathlib import Path
from typing import TextIO

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
from create_aggregates import queries as aggregate_queries

SOURCE_TABLES = {
    "cnaes": ("Cnaes", 2),
    "empresas": ("Empresas", 7),
    "estabelecimentos": ("Estabelecimentos", 30),
    "motivos": ("Motivos", 2),
    "municipios": ("Municipios", 2),
    "naturezas": ("Naturezas", 2),
    "paises": ("Paises", 2),
    "qualificacoes": ("Qualificacoes", 2),
    "simples": ("Simples", 7),
    "socios": ("Socios", 11),
}
PARTITIONED_TABLES = {"empresas", "estabelecimentos", "socios"}
BATCH_SIZE = 20000


def write_progress(stage_db: Path, stage: str, detail: str = "", **values) -> None:
    report = {
        "stage": stage,
        "detail": detail,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "staging_db": str(stage_db),
        **values,
    }
    report_path = REPO_ROOT / "data" / "import_progress.json"
    temporary_path = report_path.with_suffix(".json.tmp")
    temporary_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary_path.replace(report_path)


def expected_archives(source_dir: Path) -> list[Path]:
    archives = []
    for table, (prefix, _) in SOURCE_TABLES.items():
        part_count = 10 if table in PARTITIONED_TABLES else 1
        suffixes = (f"{index}.zip" for index in range(part_count)) if part_count == 10 else (".zip",)
        archives.extend(source_dir / f"{prefix}{suffix}" for suffix in suffixes)
    missing = [path.name for path in archives if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"ZIPs ausentes em {source_dir}: {', '.join(missing)}")
    return archives


def copy_database(source_path: Path, stage_path: Path) -> None:
    stage_path.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(f"{stage_path}{suffix}")
        if candidate.exists():
            candidate.unlink()
    source = sqlite3.connect(source_path, timeout=60)
    stage = sqlite3.connect(stage_path, timeout=60)
    try:
        source.backup(stage, pages=1000, sleep=0.25)
    finally:
        stage.close()
        source.close()


def import_archive(
    connection: sqlite3.Connection,
    archive_path: Path,
    table: str,
    expected_columns: int,
) -> int:
    table_columns = [row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')]
    if not table_columns:
        raise RuntimeError(f"Tabela ausente no banco de origem: {table}")

    placeholders = ",".join("?" for _ in table_columns)
    column_sql = ",".join(f'"{column}"' for column in table_columns)
    insert_sql = f'INSERT INTO "{table}" ({column_sql}) VALUES ({placeholders})'
    inserted = 0

    with zipfile.ZipFile(archive_path) as archive:
        csv_members = [name for name in archive.namelist() if not name.endswith("/")]
        if not csv_members:
            raise RuntimeError(f"Nenhum membro de dados encontrado em {archive_path.name}")

        for member in csv_members:
            batch = []
            with archive.open(member) as binary_file:
                text_file: TextIO = __import__("io").TextIOWrapper(
                    binary_file, encoding="latin1", newline=""
                )
                reader = csv.reader(text_file, delimiter=";")
                for line_number, row in enumerate(reader, start=1):
                    if not row:
                        continue
                    if len(row) != expected_columns:
                        raise ValueError(
                            f"{archive_path.name}:{member}:{line_number}: "
                            f"esperadas {expected_columns} colunas, recebidas {len(row)}"
                        )
                    if table == "empresas":
                        row = [row[0], row[1], row[2], row[5], row[4], row[6], row[3]]
                    batch.append(row)
                    if len(batch) >= BATCH_SIZE:
                        connection.executemany(insert_sql, batch)
                        inserted += len(batch)
                        batch.clear()
                if batch:
                    connection.executemany(insert_sql, batch)
                    inserted += len(batch)

    connection.commit()
    print(f"{archive_path.name}: {inserted:,} linhas", flush=True)
    return inserted


def update_database(source_dir: Path, active_db: Path, stage_db: Path) -> None:
    archives = expected_archives(source_dir)
    write_progress(stage_db, "validando", "ZIPs confirmados", zip_count=len(archives))
    copy_database(active_db, stage_db)
    write_progress(stage_db, "copiando", "Banco ativo copiado para staging")
    connection = sqlite3.connect(stage_db, timeout=60)
    connection.execute("PRAGMA journal_mode=OFF")
    connection.execute("PRAGMA synchronous=OFF")
    connection.execute("PRAGMA temp_store=MEMORY")

    schemas = {}
    indexes = []
    for table in SOURCE_TABLES:
        row = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if not row or not row[0]:
            raise RuntimeError(f"Esquema da tabela {table} não encontrado no banco ativo")
        schemas[table] = row[0]
        indexes.extend(
            item[0]
            for item in connection.execute(
                "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
                (table,),
            )
        )

    try:
        for aggregate in aggregate_queries:
            connection.execute(f'DROP TABLE IF EXISTS "{aggregate}"')
        for table in SOURCE_TABLES:
            connection.execute(f'DROP TABLE "{table}"')
            connection.execute(schemas[table])
        connection.commit()

        for archive_index, archive_path in enumerate(archives, start=1):
            table = next(
                name
                for name, (prefix, _) in SOURCE_TABLES.items()
                if archive_path.name.startswith(prefix)
            )
            write_progress(
                stage_db,
                "importando",
                archive_path.name,
                archive_index=archive_index,
                archive_count=len(archives),
                table=table,
            )
            print(f"[{archive_index}/{len(archives)}] Importando {archive_path.name}...", flush=True)
            expected_columns = SOURCE_TABLES[table][1]
            import_archive(connection, archive_path, table, expected_columns)

        for index_sql in indexes:
            connection.execute(index_sql)
        connection.commit()

        aggregate_items = list(aggregate_queries.items())
        for aggregate_index, (aggregate, sql) in enumerate(aggregate_items, start=1):
            write_progress(
                stage_db,
                "agregados",
                aggregate,
                aggregate_index=aggregate_index,
                aggregate_count=len(aggregate_items),
            )
            print(f"[{aggregate_index}/{len(aggregate_items)}] Reconstruindo {aggregate}...", flush=True)
            connection.execute(sql)
            connection.commit()
            print(f"Agregado reconstruído: {aggregate}", flush=True)

        counts = {
            table: connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            for table in SOURCE_TABLES
        }
        if any(count == 0 for count in counts.values()):
            raise RuntimeError(f"Tabela vazia após importação: {counts}")

        porte_counts = dict(
            connection.execute(
                "SELECT porte, COUNT(*) FROM empresas GROUP BY porte ORDER BY porte"
            ).fetchall()
        )
        check = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if check != "ok":
            raise RuntimeError(f"integrity_check falhou: {check}")
        print(f"Contagens finais: {counts}", flush=True)
        print(f"Porte oficial: {porte_counts}", flush=True)
        print(f"Integridade: {check}", flush=True)
        write_progress(
            stage_db,
            "concluido",
            "Carga validada com sucesso",
            counts=counts,
            porte_counts=porte_counts,
            integrity=check,
        )
    finally:
        connection.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Importa um release mensal da Receita em banco de staging.")
    parser.add_argument("--source-dir", type=Path, required=True)
    parser.add_argument("--active-db", type=Path, default=REPO_ROOT / "data" / "cnpj_database.db")
    parser.add_argument("--stage-db", type=Path, default=REPO_ROOT / "data" / "cnpj_database_staging.db")
    args = parser.parse_args()
    update_database(args.source_dir, args.active_db, args.stage_db)


if __name__ == "__main__":
    main()
