"""Construção de filtros SQL compartilhada entre /query e /export.

Aliases usados nas cláusulas geradas:
    est -> estabelecimentos, e -> empresas, s -> simples
"""
import re

_EMPRESA_ALIAS = re.compile(r"\be\.")
_SIMPLES_ALIAS = re.compile(r"\bs\.")


def build_where_and_params(filtros):
    """Constrói where_clauses e params a partir do payload de filtros."""
    where_clauses = []
    params = []

    if filtros.get('razao_social'):
        where_clauses.append("(e.razao_social LIKE ? OR est.nome_fantasia LIKE ?)")
        termo = f"%{filtros['razao_social']}%"
        params.extend([termo, termo])

    if filtros.get('uf'):
        where_clauses.append("est.uf = ?")
        params.append(filtros['uf'])

    cnaes = filtros.get('cnae') or filtros.get('cnaes')
    if cnaes:
        if isinstance(cnaes, str):
            cnaes = cnaes.split(',')
        elif isinstance(cnaes, (list, tuple)):
            cnaes_flat = []
            for cnae in cnaes:
                if isinstance(cnae, (list, tuple)):
                    cnaes_flat.extend(cnae)
                elif cnae is not None:
                    cnaes_flat.append(cnae)
            cnaes = cnaes_flat
        cnaes = [str(cnae).strip() for cnae in cnaes if cnae is not None and str(cnae).strip()]
        cnaes = list(dict.fromkeys(cnaes))
        if cnaes:
            placeholders = ','.join('?' for _ in cnaes)
            where_clauses.append(f"est.cnae_fiscal_principal IN ({placeholders})")
            params.extend(cnaes)

    if filtros.get('natureza_juridica'):
        where_clauses.append("e.natureza_juridica = ?")
        params.append(filtros['natureza_juridica'])

    if filtros.get('porte'):
        porte_filtro = filtros['porte'].strip().upper()
        if porte_filtro in ('MEI', 'MICRO-ENTIDADE', 'MICROEMPREENDEDOR'):
            where_clauses.append("s.opcao_mei = 'S'")
        elif porte_filtro in ('MICRO', 'MICROEMPRESA', 'ME'):
            where_clauses.append("e.porte = '01'")
        elif porte_filtro in ('PEQUENO', 'PEQUENA', 'EPP', 'EMPRESA DE PEQUENO PORTE'):
            where_clauses.append("e.porte = '03'")
        elif porte_filtro in ('DEMAIS', 'DEMAIS PORTES', 'GRANDE', 'GRANDE EMPRESA', 'GRANDEEMPRESA'):
            where_clauses.append("e.porte = '05'")
        elif porte_filtro in ('NAO INFORMADO', 'NÃO INFORMADO'):
            where_clauses.append("e.porte = '00'")

    if filtros.get('situacao_cadastral'):
        where_clauses.append("est.situacao_cadastral = ?")
        params.append(filtros['situacao_cadastral'])

    if filtros.get('socios_present'):
        where_clauses.append("EXISTS (SELECT 1 FROM socios s2 WHERE s2.cnpj_basico = est.cnpj_basico)")

    if filtros.get('opcao_simples'):
        where_clauses.append("s.opcao_simples = ?")
        params.append(filtros['opcao_simples'])

    if filtros.get('municipio'):
        municipio = str(filtros['municipio']).strip()
        where_clauses.append("""
            est.municipio IN (
                SELECT municipio FROM municipios_por_uf
                WHERE TRIM(municipio) = ?
                   OR UPPER(nome_municipio) LIKE UPPER(?)
            )
        """)
        params.extend([municipio, f"%{municipio}%"])

    # Regra de negócio: o filtro de bairro só vale para DF, com igualdade exata (valores vêm de /bairros).
    if filtros.get('bairro') and str(filtros.get('uf') or '').strip().upper() == 'DF':
        where_clauses.append("est.bairro = ?")
        params.append(str(filtros['bairro']).strip())

    if filtros.get('matriz_filial'):
        where_clauses.append("est.identificador_matriz_filial = ?")
        params.append(filtros['matriz_filial'])

    return where_clauses, params


def required_joins(where_sql):
    """Indica quais tabelas auxiliares (empresas, simples) a cláusula WHERE referencia."""
    return bool(_EMPRESA_ALIAS.search(where_sql)), bool(_SIMPLES_ALIAS.search(where_sql))
