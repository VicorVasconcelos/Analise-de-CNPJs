import csv
import os
import sqlite3
import time

import pytest

from src.export_service import ExportError, HEADERS, cleanup_old_exports, is_valid_export_filename, run_export
from src.filters import required_joins


@pytest.fixture
def tiny_db(tmp_path):
    path = tmp_path / 'tiny.db'
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE estabelecimentos (
            cnpj_basico TEXT, cnpj_ordem TEXT, cnpj_dv TEXT, identificador_matriz_filial TEXT,
            nome_fantasia TEXT, situacao_cadastral TEXT, data_situacao_cadastral TEXT,
            cnae_fiscal_principal TEXT, tipo_logradouro TEXT, logradouro TEXT, numero TEXT,
            complemento TEXT, bairro TEXT, cep TEXT, uf TEXT, municipio TEXT,
            ddd_1 TEXT, telefone_1 TEXT, ddd_2 TEXT, telefone_2 TEXT, correio_eletronico TEXT);
        CREATE INDEX idx_estabelecimentos_uf ON estabelecimentos(uf);
        CREATE TABLE empresas (cnpj_basico TEXT, razao_social TEXT, natureza_juridica TEXT, porte TEXT, capital_social TEXT);
        CREATE TABLE simples (cnpj_basico TEXT, opcao_simples TEXT, opcao_mei TEXT);
        CREATE TABLE socios (cnpj_basico TEXT, nome_socio TEXT, cpf_cnpj_socio TEXT, qualificacao_socio TEXT);
        CREATE INDEX idx_socios_cnpj_basico ON socios(cnpj_basico);
        CREATE TABLE cnaes (codigo_cnae TEXT, descricao_cnae TEXT);
        CREATE TABLE naturezas (codigo_natureza TEXT, descricao_natureza TEXT);
        CREATE TABLE municipios (codigo_municipio TEXT, nome_municipio TEXT);
        CREATE TABLE qualificacoes (codigo_qualificacao TEXT, descricao_qualificacao TEXT);
        CREATE VIEW estabelecimentos_completos AS SELECT * FROM estabelecimentos;
        CREATE VIEW empresas_completas AS SELECT * FROM empresas;

        -- Empresa A: matriz em SE e filial em SP. Empresa B: só SP.
        INSERT INTO estabelecimentos VALUES
          ('11111111','0001','91','1','LOJA A','02','20200115','4711302','RUA','das Flores','10','','Centro','49000000','SE','1','79','999998888','79','32221111','a@a.com'),
          ('11111111','0002','72','2','LOJA A SP','02','20200115','4711302','AV','Paulista','1','','Bela Vista','01310000','SP','2','11','33334444','','','sp@a.com'),
          ('22222222','0001','55','1','LOJA B','02','20210210','4711302','RUA','X','5','','Centro','01000000','SP','2','','','','',''),
          ('33333333','0001','10','1','LOJA C BAIXADA','08','20190101','4711302','RUA','Y','7','','Centro','01000000','SP','2','11','55556666','','','c@c.com');
        INSERT INTO empresas VALUES ('11111111','EMPRESA A LTDA','2062','01','5000,5'), ('22222222','EMPRESA B LTDA','2062','03','0'), ('33333333','EMPRESA C LTDA','2062','01','1');
        INSERT INTO simples VALUES ('11111111','S','N'), ('22222222','N','N');
        INSERT INTO socios VALUES ('11111111','','00000000000','49'), ('11111111','JOAO SOCIO','12345678901','49');
        INSERT INTO cnaes VALUES ('4711302','Comércio varejista');
        INSERT INTO naturezas VALUES ('2062','Sociedade Empresária Limitada');
        INSERT INTO municipios VALUES ('1','ARACAJU'), ('2','SAO PAULO');
        INSERT INTO qualificacoes VALUES ('49','Sócio-Administrador');
        """
    )
    conn.commit()
    conn.close()
    return str(path)


def _read(export_dir, filename):
    with open(export_dir / filename, encoding='utf-8-sig', newline='') as fh:
        return list(csv.reader(fh, delimiter=';'))


def test_export_only_matching_establishments(tiny_db, tmp_path):
    out = tmp_path / 'out'
    result = run_export(tiny_db, {'uf': 'SE'}, export_dir=str(out))
    rows = _read(out, result['filename'])
    assert rows[0] == HEADERS
    assert result['total_registros'] == 1 and len(rows) == 2
    row = dict(zip(HEADERS, rows[1]))
    assert row['CNPJ'] == '11.111.111/0001-91'
    assert row['RAZAO_SOCIAL'] == 'EMPRESA A LTDA'
    assert row['NOME_MUNICIPIO'] == 'ARACAJU'
    assert row['NOME_SOCIO'] == 'JOAO SOCIO'
    assert row['QUALIFICACAO_SOCIO'] == '49 - Sócio-Administrador'
    assert row['CPF_SOCIO'] == '***456789**'
    assert row['CAPITAL_SOCIAL'] == 'R$ 5000,50'
    assert len(rows[0]) == 21
    assert row['TELEFONE'] == '(79) 99999-8888'
    assert row['TELEFONE 2'] == '(79) 3222-1111'
    assert row['MEI'] == ''


def test_export_order_active_then_phone_then_email(tiny_db, tmp_path):
    out = tmp_path / 'out'
    result = run_export(tiny_db, {'cnpj_basicos': ['33333333', '22222222', '11111111']}, export_dir=str(out))
    rows = _read(out, result['filename'])
    assert [r[0] for r in rows[1:]] == [
        '11.111.111/0001-91', '11.111.111/0002-72', '22.222.222/0001-55', '33.333.333/0001-10',
    ]


def test_export_uses_phone_view_when_present(tiny_db, tmp_path):
    conn = sqlite3.connect(tiny_db)
    conn.execute(
        "CREATE VIEW vw_estabelecimentos_telefones AS "
        "SELECT cnpj_basico, cnpj_ordem, cnpj_dv, 'VIEW-TEL' AS telefone, 'VIEW-TEL2' AS telefone_2 FROM estabelecimentos"
    )
    conn.commit()
    conn.close()
    out = tmp_path / 'out'
    result = run_export(tiny_db, {'uf': 'SE'}, export_dir=str(out))
    row = dict(zip(HEADERS, _read(out, result['filename'])[1]))
    assert (row['TELEFONE'], row['TELEFONE 2']) == ('VIEW-TEL', 'VIEW-TEL2')


def test_cleanup_old_exports_removes_only_expired_export_files(tmp_path):
    old, fresh, other = (tmp_path / n for n in ('cnpj_exportacao_20200101_000000.csv', 'cnpj_exportacao_20991231_000000.csv', 'notas.csv'))
    for f in (old, fresh, other):
        f.write_text('x')
    past = time.time() - 10_000
    os.utime(old, (past, past))
    os.utime(other, (past, past))
    cleanup_old_exports(str(tmp_path), ttl_seconds=7200)
    assert not old.exists() and fresh.exists() and other.exists()


def test_export_filters_on_empresa_and_simples_columns(tiny_db, tmp_path):
    out = tmp_path / 'out'
    result = run_export(tiny_db, {'porte': 'EPP', 'opcao_simples': 'N'}, export_dir=str(out))
    rows = _read(out, result['filename'])
    assert [r[0] for r in rows[1:]] == ['22.222.222/0001-55']


def test_export_by_cnpj_basicos_keeps_legacy_behaviour(tiny_db, tmp_path):
    out = tmp_path / 'out'
    result = run_export(tiny_db, {'cnpj_basicos': ['11.111.111']}, export_dir=str(out))
    assert result['total_registros'] == 2


def test_export_timeout_leaves_no_partial_files(tiny_db, tmp_path, monkeypatch):
    import src.export_service as service

    def slow_socios(conn):
        raise sqlite3.OperationalError('interrupted')

    monkeypatch.setattr(service, '_build_socios', slow_socios)
    out = tmp_path / 'out'
    with pytest.raises(ExportError) as exc:
        run_export(tiny_db, {'uf': 'SE'}, timeout=5, export_dir=str(out))
    assert exc.value.code == 'export_timeout' and exc.value.status == 503
    assert not out.exists() or not list(out.iterdir())


def test_export_requires_socios(tiny_db, tmp_path):
    conn = sqlite3.connect(tiny_db)
    conn.execute('DELETE FROM socios')
    conn.commit()
    conn.close()
    with pytest.raises(ExportError) as exc:
        run_export(tiny_db, {'uf': 'SE'}, export_dir=str(tmp_path))
    assert exc.value.code == 'socios_required'


def test_required_joins_detects_aliases():
    assert required_joins('est.uf = ?') == (False, False)
    assert required_joins('est.uf = ? AND e.porte = ?') == (True, False)
    assert required_joins("s.opcao_mei = 'S' AND EXISTS (SELECT 1 FROM socios s2 WHERE s2.cnpj_basico = est.cnpj_basico)") == (False, True)


@pytest.mark.parametrize('name,valid', [
    ('cnpj_exportacao_20261206_120923.csv', True),
    ('cnpj_exportacao_20261206_120923_2.csv', True),
    ('..\\app.py', False),
    ('../data/cnpj_database.db', False),
    ('cnpj_exportacao_x.csv', False),
])
def test_is_valid_export_filename(name, valid):
    assert is_valid_export_filename(name) is valid
