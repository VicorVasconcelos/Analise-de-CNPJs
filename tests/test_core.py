import sqlite3
import threading
import time

import pytest

from src.app import create_app
from src.cache import TTLCache
from src.database import CNPJDatabase


@pytest.fixture
def small_db(tmp_path):
    path = tmp_path / 'small.db'
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE estabelecimentos (
            cnpj_basico TEXT, cnpj_ordem TEXT, cnpj_dv TEXT, nome_fantasia TEXT,
            situacao_cadastral TEXT, uf TEXT, municipio TEXT, cnae_fiscal_principal TEXT,
            identificador_matriz_filial TEXT, bairro TEXT);
        CREATE VIEW estabelecimentos_completos AS SELECT * FROM estabelecimentos;
        CREATE TABLE aggregates_meta (total_empresas INT, total_estabelecimentos INT, total_simples INT, total_cnaes INT);
        INSERT INTO aggregates_meta VALUES (10, 12345, 5, 3);
        """
    )
    conn.executemany(
        'INSERT INTO estabelecimentos VALUES (?,?,?,?,?,?,?,?,?,?)',
        [(f'{i:08d}', '0001', '00', f'FANTASIA {i}', '02', 'SE' if i % 2 else 'SP', '1', '4711302', '1', 'Centro')
         for i in range(1, 61)],
    )
    conn.commit()
    conn.close()
    return str(path)


def test_ttl_cache_computes_once_under_concurrency():
    cache = TTLCache()
    calls = []

    def compute():
        calls.append(1)
        time.sleep(0.2)
        return 42

    results = []
    threads = [threading.Thread(target=lambda: results.append(cache.get_or_compute('k', compute, 60))) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results == [42] * 8 and len(calls) == 1


def test_ttl_cache_does_not_store_none():
    cache = TTLCache()
    assert cache.get_or_compute('k', lambda: None, 60) is None
    assert cache.get_or_compute('k', lambda: 7, 60) == 7


def test_ttl_cache_evicts_when_full():
    cache = TTLCache(max_entries=2)
    for key in ('a', 'b', 'c'):
        cache.get_or_compute(key, lambda k=key: k, 60)
    assert len(cache._data) <= 2


def test_database_connection_is_per_thread(small_db):
    db = CNPJDatabase(small_db)
    assert db.connect()
    main_conn = db.connection
    seen = []
    thread = threading.Thread(target=lambda: seen.append(db.connection))
    thread.start()
    thread.join()
    assert seen == [None] and db.connection is main_conn
    db.disconnect(quiet=True)
    assert db.connection is None


def test_health_uses_aggregate_total_instead_of_full_count(small_db):
    client = create_app(db_path=small_db).test_client()
    body = client.get('/health').get_json()
    assert body['status'] == 'healthy'
    assert body['total_empresas'] == 12345


def test_static_assets_and_removed_routes(small_db):
    client = create_app(db_path=small_db).test_client()
    assert client.get('/script.js').status_code == 200
    assert client.get('/styles.css').status_code == 200
    assert client.get('/script-react.js').status_code == 404


def test_query_total_is_cached_across_pages(small_db, monkeypatch):
    app = create_app(db_path=small_db)
    client = app.test_client()
    payload = {'uf': 'SE', 'per_page': 10}
    first = client.post('/query', json={**payload, 'page': 1}).get_json()
    assert first['pagination']['total'] == 30 and len(first['data']) == 10

    # Se o COUNT fosse refeito, a tabela vazia mudaria o total; com cache a página 2 mantém 30.
    conn = sqlite3.connect(small_db)
    conn.execute("DELETE FROM estabelecimentos WHERE uf = 'SE' AND cnpj_basico > '00000030'")
    conn.commit()
    conn.close()
    second = client.post('/query', json={**payload, 'page': 2}).get_json()
    assert second['pagination']['total'] == 30
    assert second['pagination']['page'] == 2


def test_query_fetch_all_requires_a_filter(small_db):
    client = create_app(db_path=small_db).test_client()
    res = client.post('/query', json={'fetch_all': True})
    assert res.status_code == 400


def test_bairro_filter_only_applies_to_df():
    from src.filters import build_where_and_params
    assert build_where_and_params({'uf': 'DF', 'bairro': ' ASA SUL '}) == (
        ['est.uf = ?', 'est.bairro = ?'], ['DF', 'ASA SUL'])
    assert build_where_and_params({'uf': 'SP', 'bairro': 'Centro'}) == (['est.uf = ?'], ['SP'])


def test_bairros_route_lists_only_df(small_db):
    conn = sqlite3.connect(small_db)
    conn.execute("INSERT INTO estabelecimentos VALUES ('90000001','0001','00','X','02','DF','1','4711302','1','ASA SUL')")
    conn.commit()
    conn.close()
    client = create_app(db_path=small_db).test_client()
    assert client.get('/bairros?uf=DF').get_json()['bairros'] == [{'value': 'ASA SUL', 'label': 'ASA SUL', 'uf': 'DF'}]
    assert client.get('/bairros?uf=SP').get_json()['bairros'] == []


def test_download_serves_then_removes_export_file(small_db, tmp_path, monkeypatch):
    import src.app as app_module
    monkeypatch.setattr(app_module, 'EXPORT_DIR', str(tmp_path))
    name = 'cnpj_exportacao_20261206_120000.csv'
    (tmp_path / name).write_bytes(b'a;b\n')
    client = create_app(db_path=small_db).test_client()
    res = client.get(f'/download/{name}')
    assert res.status_code == 200 and res.data == b'a;b\n'
    res.close()
    assert not (tmp_path / name).exists()
    assert client.get(f'/download/{name}').status_code == 404
    assert client.get('/download/..%5Capp.py').status_code == 404
