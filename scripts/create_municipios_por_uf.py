import sqlite3
from pathlib import Path

root = Path(__file__).resolve().parents[1]
database = root / "data" / "cnpj_database.db"

connection = sqlite3.connect(database, timeout=3600)
connection.execute("PRAGMA journal_mode=OFF")
connection.execute("PRAGMA synchronous=OFF")
connection.execute("DROP TABLE IF EXISTS municipios_por_uf")
connection.execute("""
    CREATE TABLE municipios_por_uf AS
    SELECT DISTINCT
        est.uf,
        est.municipio,
        m.nome_municipio
    FROM estabelecimentos est
    JOIN municipios m ON m.codigo_municipio = est.municipio
    WHERE est.uf IS NOT NULL AND TRIM(est.uf) != ''
      AND est.municipio IS NOT NULL AND TRIM(est.municipio) != ''
      AND m.nome_municipio IS NOT NULL AND TRIM(m.nome_municipio) != ''
""")
connection.execute("CREATE INDEX IF NOT EXISTS idx_municipios_por_uf ON municipios_por_uf(uf, nome_municipio)")
connection.commit()
count = connection.execute("SELECT COUNT(*) FROM municipios_por_uf").fetchone()[0]
print("municipios_por_uf_created", count)
connection.close()
