"""Serviço de exportação CSV do Sistema CNPJ.

Principais decisões de desempenho (o banco tem dezenas de GB e as leituras são
majoritariamente aleatórias):
  * a seleção é feita por *estabelecimento* (não expande para todas as filiais);
  * a seleção é ordenada por cnpj_basico, o que torna os lookups em
    empresas/simples/socios quase sequenciais;
  * os dados de empresas/simples/socios são pré-carregados em paralelo para o cache
    do sistema operacional antes da consulta principal;
  * um único deadline cobre todas as etapas (seleção, sócios e escrita do CSV);
  * o CSV é gravado em streaming e só ganha o nome final ao terminar;
  * arquivos ficam em pasta temporária e são removidos após o download ou por TTL.

Layout do CSV: contrato canônico de 21 colunas (ver HEADERS). Ordenação: empresas ativas primeiro,
depois com telefone, depois com e-mail, depois razão social e CNPJ.
"""
import csv
import logging
import os
import re
import sqlite3
import tempfile
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

try:
    from .filters import build_where_and_params, required_joins
except ImportError:
    from src.filters import build_where_and_params, required_joins

logger = logging.getLogger(__name__)

EXPORT_DIR = os.environ.get('CNPJ_EXPORT_DIR') or os.path.join(tempfile.gettempdir(), 'cnpj_exports')
EXPORT_MAX_ROWS = int(os.environ.get('CNPJ_EXPORT_MAX_ROWS', '100000'))
EXPORT_FILE_TTL_SECONDS = int(os.environ.get('CNPJ_EXPORT_FILE_TTL_SECONDS', '7200'))
CSV_CHUNK_SIZE = 10000
PREFETCH_CHUNK_SIZE = 500
PREFETCH_MIN_KEYS = 1000
ESTAB_SLICE_ROWIDS = 1_000_000
FILENAME_RE = re.compile(r'^cnpj_exportacao_\d{8}_\d{6}(_\d+)?\.csv$')
PHONE_VIEW = 'vw_estabelecimentos_telefones'

HEADERS = [
    'CNPJ', 'RAZAO_SOCIAL', 'NOME_FANTASIA', 'SITUACAO_EMPRESA', 'DATA_SITUACAO',
    'ENDERECO_COMPLETO', 'CEP', 'UF', 'NOME_MUNICIPIO', 'TELEFONE', 'TELEFONE 2',
    'EMAIL', 'DESCRICAO_CNAE', 'BAIRRO', 'PORTE',
    'CAPITAL_SOCIAL', 'MEI', 'MATRIZ_FILIAL',
    'NOME_SOCIO', 'QUALIFICACAO_SOCIO', 'CPF_SOCIO',
]

_PREFETCH_SQL = {
    'empresas': "SELECT razao_social, natureza_juridica, porte, capital_social FROM empresas WHERE cnpj_basico IN ({})",
    'simples': "SELECT opcao_simples, opcao_mei FROM simples WHERE cnpj_basico IN ({})",
    'socios': "SELECT nome_socio, qualificacao_socio, cpf_cnpj_socio FROM socios WHERE cnpj_basico IN ({})",
}

# Um sócio por empresa: o primeiro com nome preenchido (ou o primeiro qualquer).
# CROSS JOIN fixa a ordem do plano: sonda o índice só para as empresas selecionadas, em vez de
# varrer o índice inteiro de sócios (o planner não conhece o tamanho de export_basicos).
_SOCIOS_SQL = """
    INSERT INTO export_socios (cnpj_basico, nome_socio, qualificacao_socio, cpf_socio)
    SELECT soc.cnpj_basico, soc.nome_socio, soc.qualificacao_socio, soc.cpf_cnpj_socio
    FROM (
        SELECT eb.cnpj_basico AS cnpj_basico,
               COALESCE(MIN(CASE WHEN TRIM(COALESCE(s2.nome_socio,'')) != '' THEN s2.rowid END), MIN(s2.rowid)) AS min_rowid
        FROM export_basicos eb
        CROSS JOIN socios s2 ON s2.cnpj_basico = eb.cnpj_basico
        GROUP BY eb.cnpj_basico
    ) f
    CROSS JOIN socios soc ON soc.rowid = f.min_rowid
"""

_EXPORT_SQL = """
    SELECT
        CASE WHEN est.cnpj_basico IS NOT NULL AND est.cnpj_ordem IS NOT NULL AND est.cnpj_dv IS NOT NULL
            THEN SUBSTR(est.cnpj_basico,1,2) || '.' || SUBSTR(est.cnpj_basico,3,3) || '.' || SUBSTR(est.cnpj_basico,6,3) || '/' || est.cnpj_ordem || '-' || est.cnpj_dv
            ELSE est.cnpj_basico
        END AS cnpj,
        COALESCE(e.razao_social, '') AS razao_social,
        COALESCE(est.nome_fantasia, '') AS nome_fantasia,
        CASE
            WHEN est.situacao_cadastral = '02' THEN 'ATIVA'
            WHEN est.situacao_cadastral = '03' THEN 'SUSPENSA'
            WHEN est.situacao_cadastral = '04' THEN 'INAPTA'
            WHEN est.situacao_cadastral = '08' THEN 'BAIXADA'
            ELSE 'NÃO INFORMADO'
        END AS situacao_empresa,
        CASE
            WHEN LENGTH(est.data_situacao_cadastral) = 8 THEN
                SUBSTR(est.data_situacao_cadastral, 7, 2) || '/' ||
                SUBSTR(est.data_situacao_cadastral, 5, 2) || '/' ||
                SUBSTR(est.data_situacao_cadastral, 1, 4)
            ELSE COALESCE(est.data_situacao_cadastral, '')
        END AS data_situacao,
        TRIM(
            COALESCE(est.tipo_logradouro || ' ', '') ||
            COALESCE(est.logradouro, '') ||
            CASE WHEN est.numero IS NOT NULL AND est.numero != '' THEN ', nº ' || est.numero ELSE '' END ||
            CASE WHEN est.complemento IS NOT NULL AND est.complemento != '' THEN ' (' || est.complemento || ')' ELSE '' END
        ) AS endereco_completo,
        CASE
            WHEN LENGTH(est.cep) >= 8 THEN SUBSTR(est.cep, 1, 5) || '-' || SUBSTR(est.cep, 6, 3)
            ELSE COALESCE(est.cep, '')
        END AS cep,
        est.uf,
        COALESCE(m.nome_municipio, '') AS nome_municipio,
        {telefone_cols},
        COALESCE(est.correio_eletronico, '') AS email,
        COALESCE(c.descricao_cnae, '') AS descricao_cnae,
        COALESCE(est.bairro, '') AS bairro,
        CASE WHEN s.opcao_mei = 'S' THEN 'Microempreendedor Individual (MEI)'
             WHEN e.porte = '01' THEN 'Microempresa (ME)'
             WHEN e.porte = '03' THEN 'Empresa de Pequeno Porte (EPP)'
             WHEN e.porte = '05' THEN 'Demais portes'
             ELSE 'Não Informado' END AS porte,
        CASE
            WHEN e.capital_social IS NOT NULL AND e.capital_social != '' AND e.capital_social != '0' THEN
                'R$ ' || REPLACE(printf('%.2f', CAST(REPLACE(e.capital_social, ',', '.') AS REAL)), '.', ',')
            ELSE 'Não Informado'
        END AS capital_social,
        CASE WHEN s.opcao_mei = 'S' THEN 'MEI' ELSE '' END AS mei,
        CASE WHEN est.identificador_matriz_filial = '1' THEN 'Matriz'
             WHEN est.identificador_matriz_filial = '2' THEN 'Filial'
             ELSE 'N/A' END AS matriz_filial,
        COALESCE(NULLIF(TRIM(sa.nome_socio), ''), 'Não Informado') AS nome_socio,
        CASE WHEN NULLIF(TRIM(sa.qualificacao_socio), '') IS NOT NULL
            THEN NULLIF(TRIM(sa.qualificacao_socio), '') ||
                 CASE WHEN q_map.descricao_qualificacao IS NOT NULL AND q_map.descricao_qualificacao != ''
                      THEN ' - ' || q_map.descricao_qualificacao ELSE '' END
            ELSE 'Não Informado' END AS qualificacao_socio,
        CASE WHEN sa.cpf_socio IS NULL OR TRIM(sa.cpf_socio) = '' THEN 'Não Informado'
             WHEN instr(sa.cpf_socio, '*') > 0 THEN sa.cpf_socio
             WHEN LENGTH(TRIM(sa.cpf_socio)) >= 11 THEN '***' || SUBSTR(sa.cpf_socio, 4, 6) || '**'
             ELSE sa.cpf_socio END AS cpf_socio
    FROM export_estab est
    LEFT JOIN empresas e ON est.cnpj_basico = e.cnpj_basico
    LEFT JOIN simples s ON est.cnpj_basico = s.cnpj_basico
    LEFT JOIN cnaes c ON est.cnae_fiscal_principal = c.codigo_cnae
    LEFT JOIN municipios m ON est.municipio = m.codigo_municipio
    LEFT JOIN export_socios sa ON sa.cnpj_basico = est.cnpj_basico
    LEFT JOIN qualificacoes q_map ON q_map.codigo_qualificacao = NULLIF(TRIM(sa.qualificacao_socio), ''){telefone_join}
    ORDER BY
        CASE WHEN est.situacao_cadastral = '02' THEN 0 ELSE 1 END,
        CASE WHEN {telefone_any} THEN 0 ELSE 1 END,
        CASE WHEN COALESCE(est.correio_eletronico, '') <> '' THEN 0 ELSE 1 END,
        COALESCE(e.razao_social, '') ASC,
        est.cnpj_basico ASC,
        est.cnpj_ordem ASC,
        est.cnpj_dv ASC
"""


def _phone_sql(ddd, number):
    """Telefone formatado a partir das colunas da própria tabela de estabelecimentos."""
    return (
        f"CASE WHEN COALESCE({ddd}, '') != '' AND COALESCE({number}, '') != '' THEN "
        f"'(' || {ddd} || ') ' || CASE "
        f"WHEN LENGTH({number}) = 9 THEN SUBSTR({number}, 1, 5) || '-' || SUBSTR({number}, 6, 4) "
        f"WHEN LENGTH({number}) = 8 THEN SUBSTR({number}, 1, 4) || '-' || SUBSTR({number}, 5, 4) "
        f"ELSE {number} END ELSE '' END"
    )


def _export_sql(has_phone_view):
    """SQL final do export. Usa a view de telefones quando existir; senão, as colunas de estabelecimentos."""
    if has_phone_view:
        cols = "COALESCE(vt.telefone, '') AS telefone, COALESCE(vt.telefone_2, '') AS telefone_2"
        join = (
            f"\n    LEFT JOIN {PHONE_VIEW} vt ON vt.cnpj_basico = est.cnpj_basico "
            "AND vt.cnpj_ordem = est.cnpj_ordem AND vt.cnpj_dv = est.cnpj_dv"
        )
        any_phone = "COALESCE(vt.telefone, '') <> '' OR COALESCE(vt.telefone_2, '') <> ''"
    else:
        phone_1 = _phone_sql('est.ddd_1', 'est.telefone_1')
        phone_2 = _phone_sql('est.ddd_2', 'est.telefone_2')
        cols = f"{phone_1} AS telefone, {phone_2} AS telefone_2"
        join = ''
        any_phone = (
            "(COALESCE(est.telefone_1, '') <> '' AND COALESCE(est.ddd_1, '') <> '') "
            "OR (COALESCE(est.telefone_2, '') <> '' AND COALESCE(est.ddd_2, '') <> '')"
        )
    return _EXPORT_SQL.format(telefone_cols=cols, telefone_join=join, telefone_any=any_phone)


class ExportError(Exception):
    """Erro de exportação com código estável e status HTTP sugerido."""

    def __init__(self, code, message, status=500, details=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.details = details


def _fmt(number):
    return f'{number:,}'.replace(',', '.')


def _env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def sync_timeout():
    return _env_int('CNPJ_EXPORT_SQL_TIMEOUT', 600)


def job_timeout():
    return _env_int('CNPJ_EXPORT_JOB_TIMEOUT', 3600)


def is_valid_export_filename(filename):
    return bool(FILENAME_RE.match(filename or ''))


def clean_cnpj_basicos(raw):
    """Normaliza a lista opcional de cnpj_basicos (8 dígitos, sem duplicatas)."""
    if not isinstance(raw, list) or not raw:
        return None
    cleaned = []
    for item in raw:
        digits = ''.join(ch for ch in str(item or '') if ch.isdigit())
        if len(digits) >= 8:
            cleaned.append(digits[:8])
    if not cleaned:
        raise ExportError('invalid_cnpj_basicos', 'Nenhum cnpj_basico válido foi informado para exportação.', 400)
    return list(dict.fromkeys(cleaned))[:EXPORT_MAX_ROWS]


def cleanup_old_exports(export_dir, ttl_seconds=None):
    """Remove CSVs (e parciais) de exportações antigas; o arquivo final fica com o usuário."""
    ttl = EXPORT_FILE_TTL_SECONDS if ttl_seconds is None else ttl_seconds
    try:
        entries = list(os.scandir(export_dir))
    except OSError:
        return
    now = time.time()
    for entry in entries:
        name = entry.name
        if not (name.startswith('cnpj_exportacao_') and name.endswith(('.csv', '.part'))):
            continue
        try:
            if entry.is_file() and now - entry.stat().st_mtime > ttl:
                os.remove(entry.path)
        except OSError:
            pass


def _reserve_filename(export_dir):
    """Reserva atomicamente um nome de arquivo único para o CSV final."""
    os.makedirs(export_dir, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    suffix = 0
    while True:
        name = f'cnpj_exportacao_{stamp}.csv' if suffix == 0 else f'cnpj_exportacao_{stamp}_{suffix}.csv'
        try:
            os.close(os.open(os.path.join(export_dir, name), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return name
        except FileExistsError:
            suffix += 1


def _check_socios(conn):
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='socios'")
    if cur.fetchone() is None:
        raise ExportError('socios_required', "A exportação exige os campos de sócio. Tabela 'socios' não encontrada.", 503)
    cur.execute('SELECT 1 FROM socios LIMIT 1')
    if cur.fetchone() is None:
        raise ExportError('socios_required', "A exportação exige os campos de sócio. A tabela 'socios' está vazia.", 503)
    cur.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_socios_cnpj_basico'")
    return cur.fetchone() is not None


def _has_indexed_filter(where_sql):
    """True quando o WHERE usa um índice de estabelecimentos (uf, cnae ou município)."""
    return any(token in where_sql for token in ('est.uf =', 'est.cnae_fiscal_principal IN', 'est.municipio IN'))


def _select_establishments(conn, filtros, cnpj_basicos, warm=None):
    """Materializa em temp.export_estab somente os estabelecimentos que casam com o filtro."""
    where_clauses, params = build_where_and_params(filtros)
    where_sql = ' AND '.join(where_clauses) if where_clauses else '1=1'
    need_empresas, need_simples = required_joins(where_sql)

    cur = conn.cursor()
    cur.execute('DROP TABLE IF EXISTS temp.export_estab')
    rowid_limit = None
    joins = ''
    if need_empresas:
        joins += ' INNER JOIN empresas e ON e.cnpj_basico = est.cnpj_basico'
    if need_simples:
        joins += ' INNER JOIN simples s ON s.cnpj_basico = est.cnpj_basico'
    if cnpj_basicos:
        cur.execute('DROP TABLE IF EXISTS temp.export_basicos_input')
        cur.execute('CREATE TEMP TABLE export_basicos_input (cnpj_basico TEXT PRIMARY KEY)')
        cur.executemany('INSERT OR IGNORE INTO export_basicos_input (cnpj_basico) VALUES (?)', [(b,) for b in cnpj_basicos])
        joins = ' INNER JOIN export_basicos_input bi ON bi.cnpj_basico = est.cnpj_basico' + joins
    elif warm is not None and _has_indexed_filter(where_sql):
        rowid_limit = warm(joins, where_sql, params)

    # Com o cache aquecido por faixas de rowid, a consulta principal usa a mesma faixa (e portanto
    # o mesmo índice/páginas), o que também torna determinística a escolha das linhas.
    table, bound = 'estabelecimentos', ''
    if rowid_limit is not None:
        table, bound = 'estabelecimentos', ' AND est.rowid < ?'
        params = [*params, rowid_limit]

    # O LIMIT fica na subconsulta (para parar cedo em filtros amplos); a ordenação por
    # cnpj_basico só acontece sobre as linhas já limitadas.
    cur.execute(
        f"""
        CREATE TEMP TABLE export_estab AS
        SELECT * FROM (
            SELECT est.*
            FROM {table} est{joins}
            WHERE {where_sql}{bound}
            LIMIT {int(EXPORT_MAX_ROWS)}
        )
        ORDER BY cnpj_basico, cnpj_ordem
        """,
        params,
    )
    cur.execute('SELECT COUNT(*) FROM export_estab')
    return cur.fetchone()[0]


class _ReaderPool:
    """Conexões somente leitura (uma por thread) usadas para aquecer o cache do SO em paralelo."""

    def __init__(self, db_path, deadline):
        self._uri = Path(db_path).resolve().as_uri() + '?mode=ro'
        self._deadline = deadline
        self._local = threading.local()
        self._conns = []
        self._lock = threading.Lock()

    def get(self):
        conn = getattr(self._local, 'conn', None)
        if conn is None:
            conn = sqlite3.connect(self._uri, uri=True, timeout=30, check_same_thread=False)
            conn.set_progress_handler(lambda: 1 if time.monotonic() > self._deadline else 0, 10000)
            self._local.conn = conn
            with self._lock:
                self._conns.append(conn)
        return conn

    def close(self):
        for conn in self._conns:
            try:
                conn.close()
            except Exception:
                pass


def _warm_establishments(readers, max_rowid, joins, where_sql, params, threads, report):
    """Lê o heap de estabelecimentos em faixas de rowid, em paralelo, até cobrir o LIMIT do export."""
    sql = (
        f'SELECT est.* FROM estabelecimentos est{joins} '
        f'WHERE {where_sql} AND est.rowid >= ? AND est.rowid < ? LIMIT {int(EXPORT_MAX_ROWS)}'
    )

    def scan(bounds):
        cur = readers.get().execute(sql, [*params, *bounds])
        count = 0
        while True:
            rows = cur.fetchmany(5000)
            if not rows:
                return count
            count += len(rows)

    ranges = [(lo, lo + ESTAB_SLICE_ROWIDS) for lo in range(0, max_rowid + 1, ESTAB_SLICE_ROWIDS)]
    matched = 0
    covered_until = 0
    with ThreadPoolExecutor(max_workers=threads) as pool:
        for start in range(0, len(ranges), threads):
            batch = ranges[start:start + threads]
            matched += sum(pool.map(scan, batch))
            covered_until = batch[-1][1]
            done = min(start + threads, len(ranges))
            report(phase='selecionando', processed=done, total=len(ranges),
                   message=f'Lendo estabelecimentos ({done}/{len(ranges)} faixas)...')
            if matched >= EXPORT_MAX_ROWS:
                break
    return covered_until


def _prefetch(readers, keys, threads, report):
    """Aquece o cache do SO lendo empresas/simples/socios em paralelo."""
    chunks = [keys[i:i + PREFETCH_CHUNK_SIZE] for i in range(0, len(keys), PREFETCH_CHUNK_SIZE)]
    tasks = [(table, chunk) for chunk in chunks for table in _PREFETCH_SQL]

    def work(task):
        table, chunk = task
        sql = _PREFETCH_SQL[table].format(','.join('?' * len(chunk)))
        readers.get().execute(sql, chunk).fetchall()

    done = 0
    with ThreadPoolExecutor(max_workers=threads) as pool:
        for _ in pool.map(work, tasks):
            done += 1
            if done % 10 == 0 or done == len(tasks):
                report(phase='preparando', processed=done, total=len(tasks),
                       message=f'Pré-carregando dados ({done}/{len(tasks)})...')


def _build_socios(conn):
    cur = conn.cursor()
    for table in ('export_basicos', 'export_socios'):
        cur.execute(f'DROP TABLE IF EXISTS temp.{table}')
    cur.execute('CREATE TEMP TABLE export_basicos (cnpj_basico TEXT PRIMARY KEY)')
    cur.execute(
        """
        INSERT OR IGNORE INTO export_basicos (cnpj_basico)
        SELECT cnpj_basico FROM export_estab
        WHERE cnpj_basico IS NOT NULL AND TRIM(cnpj_basico) != ''
        """
    )
    cur.execute(
        'CREATE TEMP TABLE export_socios (cnpj_basico TEXT PRIMARY KEY, nome_socio TEXT, qualificacao_socio TEXT, cpf_socio TEXT)'
    )
    cur.execute(_SOCIOS_SQL)


def _write_csv(conn, export_dir, total, report):
    has_phone_view = conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (PHONE_VIEW,)).fetchone() is not None
    filename = _reserve_filename(export_dir)
    final_path = os.path.join(export_dir, filename)
    partial_path = final_path + '.part'
    written = 0
    try:
        with open(partial_path, 'w', newline='', encoding='utf-8-sig') as fh:
            writer = csv.writer(fh, delimiter=';', quoting=csv.QUOTE_ALL, lineterminator='\n')
            writer.writerow(HEADERS)
            cur = conn.cursor()
            cur.execute(_export_sql(has_phone_view))
            while True:
                rows = cur.fetchmany(CSV_CHUNK_SIZE)
                if not rows:
                    break
                writer.writerows(rows)
                written += len(rows)
                report(phase='gerando_csv', processed=written, total=total,
                       message=f'Gerando CSV ({_fmt(written)}/{_fmt(total)})...')
        os.replace(partial_path, final_path)
    except BaseException:
        for path in (partial_path, final_path):
            try:
                os.remove(path)
            except OSError:
                pass
        raise
    return filename, written


def run_export(db_path, filtros, timeout=None, progress=None, export_dir=None):
    """Executa a exportação e devolve o dicionário de resultado.

    Levanta ExportError para falhas esperadas (sócios ausentes, timeout, filtros inválidos).
    """
    timeout = timeout or sync_timeout()
    export_dir = export_dir or EXPORT_DIR
    cleanup_old_exports(export_dir)
    report = progress or (lambda **_: None)
    cnpj_basicos = clean_cnpj_basicos(filtros.get('cnpj_basicos'))
    started = time.time()
    deadline = time.monotonic() + timeout

    conn = sqlite3.connect(db_path, timeout=60, check_same_thread=False, isolation_level=None)
    threads = _env_int('CNPJ_EXPORT_PREFETCH_THREADS', 8)
    readers = _ReaderPool(db_path, deadline) if threads > 0 else None

    def best_effort(label, func, *args):
        # O aquecimento de cache só acelera a exportação; uma falha nele não deve derrubá-la.
        try:
            return func(*args)
        except Exception:
            logger.warning('%s falhou (ignorado): %s', label, traceback.format_exc())
            return None

    try:
        conn.execute('PRAGMA temp_store = MEMORY')
        conn.execute('PRAGMA cache_size = -262144')
        # Um único handler cobre seleção, sócios e escrita do CSV.
        conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10000)
        try:
            has_socios_index = _check_socios(conn)
            if not has_socios_index:
                report(phase='preparando', message='Criando índice de sócios (uma única vez)...')
                conn.execute('CREATE INDEX IF NOT EXISTS idx_socios_cnpj_basico ON socios(cnpj_basico)')

            report(phase='selecionando', message='Selecionando estabelecimentos...')

            def warm(joins, where_sql, params):
                max_rowid = conn.execute('SELECT MAX(rowid) FROM estabelecimentos').fetchone()[0] or 0
                return best_effort('Pré-carregamento de estabelecimentos', _warm_establishments,
                                   readers, max_rowid, joins, where_sql, params, threads, report)

            total = _select_establishments(conn, filtros, cnpj_basicos, warm if readers else None)
            report(phase='selecionando', processed=0, total=total,
                   message=f'{_fmt(total)} estabelecimentos selecionados.')

            if readers and total >= PREFETCH_MIN_KEYS:
                keys = [r[0] for r in conn.execute(
                    'SELECT DISTINCT cnpj_basico FROM export_estab WHERE cnpj_basico IS NOT NULL ORDER BY cnpj_basico')]
                best_effort('Pré-carregamento de empresas/sócios', _prefetch, readers, keys, threads, report)

            report(phase='socios', message='Localizando sócios...')
            _build_socios(conn)
            filename, written = _write_csv(conn, export_dir, total, report)
        except sqlite3.OperationalError as exc:
            if 'interrupted' in str(exc).lower():
                raise ExportError(
                    'export_timeout',
                    f'Export excedeu {timeout}s. Aplique filtros mais específicos.',
                    503,
                    str(exc),
                ) from exc
            raise
    finally:
        if readers:
            readers.close()
        try:
            conn.set_progress_handler(None, 0)
            conn.close()
        except Exception:
            pass

    result = {
        'success': True,
        'filename': filename,
        'total_registros': written,
        'execution_time': round(time.time() - started, 3),
        'filters_applied': {k: v for k, v in filtros.items() if k != 'cnpj_basicos'},
        'download_url': f'/download/{filename}',
        'timestamp': datetime.now().isoformat(),
    }
    if written >= EXPORT_MAX_ROWS:
        result['warning'] = (
            f'Exportação limitada a {_fmt(EXPORT_MAX_ROWS)} registros. '
            'Aplique filtros mais específicos para obter resultados menores.'
        )
    return result


class ExportJobManager:
    """Executa exportações em threads de segundo plano e expõe o progresso em memória."""

    def __init__(self, db_path, max_concurrent=None, retention_seconds=3600):
        self.db_path = db_path
        self.retention_seconds = retention_seconds
        self._jobs = {}
        self._lock = threading.Lock()
        slots = max_concurrent or _env_int('CNPJ_EXPORT_MAX_JOBS', 2)
        self._slots = threading.BoundedSemaphore(slots)

    def submit(self, filtros):
        clean_cnpj_basicos(filtros.get('cnpj_basicos'))  # valida antes de aceitar o job
        job_id = uuid.uuid4().hex[:12]
        now = time.time()
        with self._lock:
            self._prune(now)
            self._jobs[job_id] = {
                'id': job_id, 'status': 'queued', 'phase': 'na_fila', 'message': 'Na fila...',
                'processed': 0, 'total': None, 'created_at': now, 'started_at': None, 'finished_at': None,
            }
        threading.Thread(target=self._run, args=(job_id, filtros), daemon=True).start()
        return self.get(job_id)

    def get(self, job_id):
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job) if job else None

    def _update(self, job_id, **fields):
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job.update(fields)

    def _prune(self, now):
        expired = [jid for jid, job in self._jobs.items()
                   if job['finished_at'] and now - job['finished_at'] > self.retention_seconds]
        for jid in expired:
            del self._jobs[jid]

    def _run(self, job_id, filtros):
        with self._slots:
            self._update(job_id, status='running', started_at=time.time(), phase='iniciando', message='Iniciando...')
            try:
                result = run_export(
                    self.db_path, filtros, timeout=job_timeout(),
                    progress=lambda **fields: self._update(job_id, **fields),
                )
                self._update(
                    job_id, status='done', phase='concluido', message='Exportação concluída.',
                    finished_at=time.time(), processed=result['total_registros'],
                    filename=result['filename'], download_url=result['download_url'],
                    total_registros=result['total_registros'], execution_time=result['execution_time'],
                    warning=result.get('warning'),
                )
            except ExportError as exc:
                self._update(job_id, status='error', finished_at=time.time(), error=exc.code, message=exc.message)
            except Exception as exc:
                logger.error('Falha no job de export %s: %s', job_id, traceback.format_exc())
                self._update(job_id, status='error', finished_at=time.time(), error='internal_error', message=str(exc))
