from flask import Flask, Response, request, jsonify
from flask_cors import CORS
import sqlite3
import time
import os
import sys
from datetime import datetime
import logging
import traceback
from werkzeug.exceptions import HTTPException

# Importação relativa quando usado como pacote; recua para import absoluto quando o arquivo é
# executado diretamente (python src/app.py).
try:
    from .cache import TTLCache
    from .database import CNPJDatabase
    from .filters import build_where_and_params
    from .export_service import ExportError, ExportJobManager, EXPORT_DIR, is_valid_export_filename, run_export
    from .export_api import bp as export_bp
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from src.cache import TTLCache
    from src.database import CNPJDatabase
    from src.filters import build_where_and_params
    from src.export_service import ExportError, ExportJobManager, EXPORT_DIR, is_valid_export_filename, run_export
    from src.export_api import bp as export_bp

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_DIR = os.path.join(REPO_ROOT, 'logs')
COUNT_CACHE_TTL = 600
COUNT_TIMEOUT = 600  # segundos; o total exato é necessário para a paginação da interface
FETCH_ALL_MAX_FOR_JSON = 100000  # Limite prático para serialização JSON


def _deadline_handler(max_seconds):
    """Progress handler do SQLite que aborta a consulta após max_seconds."""
    start = time.monotonic()
    return lambda: 1 if (time.monotonic() - start) > max_seconds else 0


class CNPJApp:
    """
    Backend Flask para o Sistema de Análise de Dados CNPJ
    Provides APIs for filtering and exporting CNPJ data
    """

    def __init__(self, db_path="data/cnpj_database.db"):
        # Registrar a pasta web como pasta estática para servir index.html, JS, CSS diretamente
        web_dir = os.path.join(REPO_ROOT, 'web')
        self.web_dir = web_dir
        self.app = Flask(__name__, static_folder=web_dir, static_url_path='')
        CORS(self.app)  # Permitir requisições do frontend
        # Erros vão para logs/server.err (caminho fixo, independente do diretório de execução)
        os.makedirs(LOG_DIR, exist_ok=True)
        log_handler = logging.FileHandler(os.path.join(LOG_DIR, 'server.err'), encoding='utf-8')
        log_handler.setLevel(logging.ERROR)
        log_handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        self.app.logger.addHandler(log_handler)
        self.db_path = db_path
        self.db = CNPJDatabase(db_path)
        self.cache = TTLCache()

        # Exportação assíncrona (jobs em segundo plano com progresso)
        self.app.extensions['export_jobs'] = ExportJobManager(db_path)
        self.app.register_blueprint(export_bp)

        # Fecha a conexão SQLite da thread ao fim de cada requisição
        self.app.teardown_request(lambda _exc: self.db.disconnect(quiet=True))

        # Configurar rotas
        self.setup_routes()

    def setup_routes(self):
        """Configura todas as rotas da API"""
        cache = self.cache

        def ttl_cache(ttl=60):
            """Cache de respostas por rota (só respostas 200 são guardadas)."""
            def decorator(fn):
                def wrapper(*args, **kwargs):
                    computed = []

                    def compute():
                        result = fn(*args, **kwargs)
                        computed.append(result)
                        status = result[1] if isinstance(result, tuple) else result.status_code
                        return result if status == 200 else None

                    cached = cache.get_or_compute(('route', fn.__name__), compute, ttl)
                    if cached is not None:
                        return cached
                    return computed[0] if computed else fn(*args, **kwargs)
                wrapper.__name__ = fn.__name__
                return wrapper
            return decorator

        # Registrar um handler global para exceptions não tratadas
        @self.app.errorhandler(Exception)
        def _log_unhandled_exception(e):
            # Do not convert HTTP exceptions (404, 403, etc.) into 500
            if isinstance(e, HTTPException):
                return e
            self.app.logger.error("Unhandled exception: %s", traceback.format_exc())
            return jsonify({"error": str(e)}), 500

        @self.app.route('/')
        def home():
            """Servir a interface web do sistema a partir da pasta web/ (static_folder)."""
            try:
                return self.app.send_static_file('index.html')
            except Exception:
                self.app.logger.exception('Erro ao enviar index.html')
            return jsonify({
                "message": "🚀 API Sistema CNPJ - Dados Abertos da Receita Federal",
                "version": "1.0.0",
                "error": "Interface web (index.html) não encontrada",
                "timestamp": datetime.now().isoformat()
            }), 200

        @self.app.route('/api')
        def api_info():
            """Informações da API em formato JSON"""
            return jsonify({
                "message": "🚀 API Sistema CNPJ - Dados Abertos da Receita Federal",
                "version": "1.0.0",
                "endpoints": {
                    "GET /": "Interface web do sistema",
                    "GET /api": "Esta página",
                    "GET /health": "Status do sistema",
                    "GET /stats": "Estatísticas do banco de dados",
                    "GET /filters": "Opções disponíveis para filtros",
                    "POST /query": "Consultar dados com filtros",
                    "POST /export": "Exportar dados filtrados em CSV (síncrono)",
                    "POST /export-async": "Iniciar exportação em segundo plano (retorna job_id)",
                    "GET /export-status/<job_id>": "Progresso/resultado da exportação assíncrona"
                },
                "timestamp": datetime.now().isoformat()
            })

        @self.app.route('/health')
        def health_check():
            """Verifica status do sistema"""
            # Check DB file existence first
            try:
                if not os.path.exists(self.db_path):
                    return jsonify({
                        "status": "no-db",
                        "database": "missing",
                        "db_path": self.db_path,
                        "timestamp": datetime.now().isoformat()
                    }), 200

                connected = self.db.connect()
                if not connected:
                    return jsonify({
                        "status": "disconnected",
                        "database": "cannot_connect",
                        "db_path": self.db_path,
                        "timestamp": datetime.now().isoformat()
                    }), 200

                cursor = self.db.connection.cursor()
                # Check if expected table/view exists (accept both table and view)
                cursor.execute("SELECT name FROM sqlite_master WHERE (type='table' OR type='view') AND name='estabelecimentos_completos'")
                if cursor.fetchone():
                    # Total de estabelecimentos ("empresas" na interface): COUNT(*) na view varre a base inteira
                    # (dezenas de segundos em cache frio), então usa o agregado pré-computado e cacheia o fallback.
                    def count_estabelecimentos():
                        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='aggregates_meta'")
                        if cursor.fetchone():
                            cursor.execute("SELECT total_estabelecimentos FROM aggregates_meta LIMIT 1")
                            row = cursor.fetchone()
                            if row:
                                return row[0]
                        cursor.execute("SELECT COUNT(*) FROM estabelecimentos_completos")
                        return cursor.fetchone()[0]

                    try:
                        total_empresas = self.cache.get_or_compute(('health_total',), count_estabelecimentos, 3600)
                    except Exception:
                        total_empresas = None

                    return jsonify({
                        "status": "healthy",
                        "database": "connected",
                        "total_empresas": total_empresas,
                        "db_path": self.db_path,
                        "timestamp": datetime.now().isoformat()
                    }), 200
                else:
                    return jsonify({
                        "status": "uninitialized",
                        "database": "connected",
                        "message": "Tabelas esperadas não encontradas (ex: estabelecimentos_completos)",
                        "db_path": self.db_path,
                        "timestamp": datetime.now().isoformat()
                    }), 200
            except Exception as e:
                return jsonify({
                    "status": "error",
                    "database": "error",
                    "message": str(e),
                    "db_path": self.db_path,
                    "timestamp": datetime.now().isoformat()
                }), 500

        @self.app.route('/stats')
        @ttl_cache(ttl=120)
        def get_stats():
            """Retorna estatísticas do banco de dados"""
            try:
                if not self.db.connect():
                    return jsonify({"error": "Database connection failed"}), 500

                cursor = self.db.connection.cursor()

                # Prefer aggregated meta table when available (much faster)
                cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='aggregates_meta'")
                has_aggregates_meta = cursor.fetchone() is not None
                if has_aggregates_meta:
                    cursor.execute("SELECT total_empresas, total_estabelecimentos, total_simples, total_cnaes FROM aggregates_meta LIMIT 1")
                    row = cursor.fetchone()
                    if row:
                        total_empresas, total_estabelecimentos, total_simples, total_cnaes = row
                    else:
                        total_empresas = total_estabelecimentos = total_simples = total_cnaes = 0
                else:
                    # Fallback to direct counts (slower)
                    cursor.execute("SELECT COUNT(*) FROM empresas_completas")
                    total_empresas = cursor.fetchone()[0]
                    cursor.execute("SELECT COUNT(*) FROM estabelecimentos_completos")
                    total_estabelecimentos = cursor.fetchone()[0]
                    cursor.execute("SELECT COUNT(*) FROM simples")
                    total_simples = cursor.fetchone()[0]
                    cursor.execute("SELECT COUNT(*) FROM cnaes")
                    total_cnaes = cursor.fetchone()[0]

                # Top UFs - use aggregates_ufs if present
                cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='aggregates_ufs'")
                has_aggregates_ufs = cursor.fetchone() is not None
                if has_aggregates_ufs:
                    cursor.execute("SELECT uf, total_estabelecimentos as total FROM aggregates_ufs ORDER BY total DESC LIMIT 5")
                    top_ufs = [{"uf": uf, "total": total} for uf, total in cursor.fetchall()]
                else:
                    cursor.execute("""
                        SELECT uf, COUNT(*) as total
                        FROM estabelecimentos_completos
                        WHERE uf IS NOT NULL AND uf != ''
                        GROUP BY uf
                        ORDER BY total DESC
                        LIMIT 5
                    """)
                    top_ufs = [{"uf": uf, "total": total} for uf, total in cursor.fetchall()]

                # Top Naturezas - use aggregates_naturezas if present
                cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='aggregates_naturezas'")
                has_aggregates_naturezas = cursor.fetchone() is not None
                if has_aggregates_naturezas:
                    cursor.execute("SELECT codigo_natureza, descricao_natureza, total FROM aggregates_naturezas ORDER BY total DESC LIMIT 10")
                    top_naturezas = [{"natureza": descricao or "N/A", "total": total} for _, descricao, total in cursor.fetchall()]
                else:
                    cursor.execute("""
                        SELECT n.descricao_natureza, COUNT(*) as total
                        FROM empresas_completas e
                        LEFT JOIN naturezas n ON e.natureza_juridica = n.codigo_natureza
                        GROUP BY e.natureza_juridica
                        ORDER BY total DESC
                        LIMIT 10
                    """)
                    top_naturezas = [{"natureza": natureza or "N/A", "total": total} for natureza, total in cursor.fetchall()]

                return jsonify({
                    "tabelas": {
                        "empresas": total_empresas,
                        "estabelecimentos": total_estabelecimentos,
                        "simples": total_simples,
                        "cnaes": total_cnaes,
                        "naturezas": 91,
                        "qualificacoes": 68,
                        "motivos": 63
                    },
                    "top_ufs": top_ufs,
                    "top_naturezas": top_naturezas,
                    "timestamp": datetime.now().isoformat()
                })

            except Exception as e:
                self.app.logger.error("Exception in /stats: %s", traceback.format_exc())
                return jsonify({"error": str(e)}), 500

        @self.app.route('/municipios')
        def get_municipios():
            """Retorna cidades disponíveis para uma UF selecionada."""
            uf = (request.args.get('uf') or '').strip().upper()
            if not uf:
                return jsonify([])

            try:
                connection = sqlite3.connect(self.db_path, timeout=30)
                cursor = connection.cursor()
                cursor.execute("""
                    SELECT municipio, nome_municipio
                    FROM municipios_por_uf
                    WHERE uf = ?
                      AND nome_municipio IS NOT NULL AND nome_municipio != ''
                    ORDER BY nome_municipio ASC
                """, (uf,))
                municipios = [
                    {"value": codigo, "label": nome}
                    for codigo, nome in cursor.fetchall()
                ]
                connection.close()
                return jsonify(municipios)
            except Exception as e:
                return jsonify({"error": str(e)}), 500

        @self.app.route('/bairros')
        def get_bairros():
            """Retorna os bairros de uma UF. Regra de negócio: bairro só está disponível para DF."""
            uf = (request.args.get('uf') or '').strip().upper()
            if uf != 'DF':
                return jsonify({"uf": uf, "bairros": [], "timestamp": datetime.now().isoformat()})

            def load_bairros():
                connection = sqlite3.connect(self.db_path, timeout=30)
                try:
                    rows = connection.execute(
                        """
                        SELECT DISTINCT TRIM(bairro) FROM estabelecimentos
                        WHERE uf = ? AND bairro IS NOT NULL AND TRIM(bairro) != ''
                        ORDER BY 1 ASC
                        """,
                        (uf,),
                    ).fetchall()
                finally:
                    connection.close()
                return [{"value": nome, "label": nome, "uf": uf} for (nome,) in rows]

            try:
                bairros = self.cache.get_or_compute(('bairros', uf), load_bairros, 3600)
                return jsonify({"uf": uf, "bairros": bairros, "timestamp": datetime.now().isoformat()})
            except Exception as e:
                self.app.logger.error("Exception in /bairros: %s", traceback.format_exc())
                return jsonify({"error": str(e)}), 500

        @self.app.route('/filters')
        @ttl_cache(ttl=1800)  # Cache por 30 minutos (era 5 minutos)
        def get_filter_options():
            """Retorna opções disponíveis para cada filtro"""
            try:
                start_total = time.time()
                if not self.db.connect():
                    return jsonify({"error": "Database connection failed"}), 500

                cursor = self.db.connection.cursor()

                # Verificar se temos dados de estabelecimentos (fast check)
                cursor.execute("SELECT 1 FROM estabelecimentos_completos LIMIT 1")
                has_estabelecimentos = cursor.fetchone() is not None

                # Preferir tabelas de aggregates (pré-computadas) se existirem
                cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='aggregates_ufs'")
                if cursor.fetchone():
                    # aggregates_ufs existe - usamos os dados, ordenando por uf ASC para o dropdown
                    cursor.execute("SELECT uf, total_estabelecimentos as total FROM aggregates_ufs ORDER BY uf ASC")
                    ufs = [{"value": uf, "label": (uf or ''), "count": total} for uf, total in cursor.fetchall()]
                else:
                    # Sem agregados: UFs sem contagem (GROUP BY na base inteira travaria o servidor)
                    cursor.execute("SELECT DISTINCT uf FROM municipios_por_uf WHERE uf IS NOT NULL AND uf != '' ORDER BY uf ASC")
                    ufs = [{"value": uf, "label": uf, "count": None} for (uf,) in cursor.fetchall()]

                # CNAEs disponíveis - retornar TODOS os CNAEs para o usuário
                cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='aggregates_cnaes'")
                if cursor.fetchone():
                    # Aggregates já traz os códigos com contagem; ordenar por código para UX consistente
                    cursor.execute("SELECT codigo_cnae, descricao_cnae, total FROM aggregates_cnaes ORDER BY codigo_cnae ASC")
                    cnaes = [{"value": codigo, "label": f"{codigo} - {(descricao or 'Descrição não disponível')}", "count": total} for codigo, descricao, total in cursor.fetchall()]
                else:
                    # Fallback leve: usar tabela cnaes (lista completa) sem agregação pesada em estabelecimentos
                    cursor.execute("""
                        SELECT codigo_cnae, descricao_cnae
                        FROM cnaes
                        WHERE codigo_cnae IS NOT NULL AND codigo_cnae != ''
                        ORDER BY codigo_cnae ASC
                    """)
                    cnaes = [{"value": codigo, "label": f"{codigo} - {(descricao or 'Descrição não disponível')}", "count": None} for codigo, descricao in cursor.fetchall()]

                # Naturezas Jurídicas disponíveis - prefer aggregates if present
                cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='aggregates_naturezas'")
                if cursor.fetchone():
                    cursor.execute("SELECT codigo_natureza, descricao_natureza, total FROM aggregates_naturezas ORDER BY total DESC LIMIT 50")
                    naturezas_juridicas = [{"value": codigo, "label": (descricao or ''), "count": total}
                               for codigo, descricao, total in cursor.fetchall()]
                else:
                    # Fallback rápido: evita JOIN+GROUP pesado em empresas_completas.
                    # Para o filtro, a lista de naturezas é suficiente mesmo sem contagem exata.
                    cursor.execute("""
                        SELECT codigo_natureza, descricao_natureza
                        FROM naturezas
                        ORDER BY descricao_natureza ASC
                    """)
                    naturezas_juridicas = [{"value": codigo, "label": (descricao or ''), "count": None}
                               for codigo, descricao in cursor.fetchall()]

                # Portes de Empresa disponíveis - use aggregates_portes if present
                cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='aggregates_portes'")
                portes = []
                if cursor.fetchone():
                    cursor.execute("SELECT porte_key, total FROM aggregates_portes ORDER BY total DESC")
                    for porte_key, total in cursor.fetchall():
                        label = {
                            'MEI': 'Microempreendedor Individual (MEI)',
                            'MICRO': 'Microempresa (ME)',
                            'PEQUENO': 'Empresa de Pequeno Porte (EPP)',
                            'DEMAIS': 'Demais portes',
                            'NAO_INFORMADO': 'Não Informado'
                        }.get(porte_key, porte_key)
                        portes.append({"value": porte_key, "label": label, "count": total})
                else:
                    # Sem agregados: portes sem contagem (COUNT(*) em empresas/simples varre dezenas de milhões de linhas)
                    portes = [
                        {"value": "MEI", "label": "Microempreendedor Individual (MEI)", "count": None},
                        {"value": "MICRO", "label": "Microempresa (ME)", "count": None},
                        {"value": "PEQUENO", "label": "Empresa de Pequeno Porte (EPP)", "count": None},
                        {"value": "DEMAIS", "label": "Demais portes", "count": None},
                        {"value": "NAO_INFORMADO", "label": "Não Informado", "count": None},
                    ]

                # Status Simples Nacional - use aggregates_simples if present
                cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='aggregates_simples'")
                simples_opcoes = []
                if cursor.fetchone():
                    cursor.execute("SELECT opcao, total FROM aggregates_simples ORDER BY total DESC")
                    for opcao, total in cursor.fetchall():
                        descricao = 'Optante pelo Simples' if opcao == 'S' else ('Não Optante' if opcao == 'N' else 'Não Informado')
                        simples_opcoes.append({"value": opcao, "label": descricao, "count": total})
                else:
                    simples_opcoes = [
                        {"value": "S", "label": "Optante pelo Simples", "count": None},
                        {"value": "N", "label": "Não Optante", "count": None},
                    ]

                # Situações Cadastrais disponíveis
                situacoes_cadastrais = [
                    {"value": "01", "label": "Nulo"},
                    {"value": "02", "label": "Ativa"},
                    {"value": "03", "label": "Suspensa"},
                    {"value": "04", "label": "Inapta"},
                    {"value": "08", "label": "Baixada"}
                ]

                # Montar resposta
                response_obj = {
                    "ufs": ufs,
                    "cnaes": cnaes,
                    "naturezas_juridicas": naturezas_juridicas,
                    "portes": portes,
                    "simples_opcoes": simples_opcoes,
                    "situacoes_cadastrais": situacoes_cadastrais,
                    "has_estabelecimentos": has_estabelecimentos,
                    "timestamp": datetime.now().isoformat()
                }

                self.app.logger.info("/filters montado em %.3fs", time.time() - start_total)
                return jsonify(response_obj)

            except Exception as e:
                self.app.logger.error("Exception in /filters: %s", traceback.format_exc())
                return jsonify({"error": str(e)}), 500

        @self.app.route('/query', methods=['POST'])
        def query_data():
            """Consulta dados com filtros aplicados"""
            try:
                payload = request.get_json() or {}
                # suportar dois formatos: { ...filtros... } ou {"filtros": {...} }
                if isinstance(payload, dict) and 'filtros' in payload and isinstance(payload['filtros'], dict):
                    filtros = payload['filtros']
                    # permitir paginação no topo junto com filtros: suportar payload{"page":.., "per_page":.., "filtros":{}}
                    # caso page/per_page estejam no payload raiz, copie-os para filtros esperados
                    if 'page' in payload and 'page' not in filtros:
                        filtros['page'] = payload.get('page')
                    if 'per_page' in payload and 'per_page' not in filtros:
                        filtros['per_page'] = payload.get('per_page')
                else:
                    filtros = payload

                # Buscar todos os resultados quando solicitado pelo frontend.
                fetch_all = filtros.get('fetch_all', False)
                if isinstance(fetch_all, str):
                    fetch_all = fetch_all.strip().lower() in ('1', 'true', 'yes', 'sim', 's')
                else:
                    fetch_all = bool(fetch_all)

                # Normalizar paginação para evitar erros quando o frontend envia strings
                try:
                    page = int(filtros.get('page', 1))
                except (TypeError, ValueError):
                    page = 1
                page = max(page, 1)

                try:
                    per_page_raw = int(filtros.get('per_page', 50))
                except (TypeError, ValueError):
                    per_page_raw = 50
                per_page = max(1, min(per_page_raw, 1000))  # Máximo 1000 por página

                if fetch_all:
                    page = 1

                if not self.db.connect():
                    return jsonify({"error": "Database connection failed"}), 500

                # Construir consulta dinâmica - usando a função centralizada para consistência com /export
                where_clauses, params = build_where_and_params(filtros)
                where_sql = " AND ".join(where_clauses) if where_clauses else "1=1"

                if fetch_all and not where_clauses:
                    return jsonify({
                        "error": "missing_filters_for_fetch_all",
                        "message": "Para evitar sobrecarga, fetch_all exige ao menos um filtro"
                    }), 400

                # Detectar se podemos usar um caminho rápido (fast path) que evita JOINs pesados.
                # Fast path when filters do NOT reference empresa-level columns or socios/simples
                expensive_keys = {'razao_social', 'natureza_juridica', 'porte', 'opcao_simples', 'socios_present'}
                use_fast_path = not any(k in filtros for k in expensive_keys)

                # Em fetch_all: retornar TODOS os resultados sem limite (para buscas/consultas)
                # Em paginação normal: usar agregates se disponível, senão fazer COUNT rápido.
                cursor = self.db.connection.cursor()
                total = None
                inicio = time.time()
                
                if not fetch_all:
                    # Tentar aggregates para não fazer COUNT em paginação normal
                    if not where_clauses:
                        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='aggregates_meta'")
                        if cursor.fetchone():
                            cursor.execute("SELECT total_estabelecimentos FROM aggregates_meta LIMIT 1")
                            row = cursor.fetchone()
                            if row:
                                total = row[0]
                    # COUNT sem JOINs no fast path. O frontend pede várias páginas da mesma busca em sequência,
                    # então o total fica em cache (e é calculado uma única vez mesmo com requisições concorrentes).
                    if total is None and use_fast_path:
                        def count_rows():
                            # where_sql referencia est.*, então o COUNT também precisa do alias est.
                            count_cursor = self.db.connection.cursor()
                            try:
                                self.db.connection.set_progress_handler(_deadline_handler(COUNT_TIMEOUT), 1000)
                                count_cursor.execute(f"SELECT COUNT(*) FROM estabelecimentos_completos est WHERE {where_sql}", params)
                                return count_cursor.fetchone()[0]
                            except sqlite3.OperationalError:
                                return None
                            finally:
                                self.db.connection.set_progress_handler(None, 0)

                        total = self.cache.get_or_compute(('count', where_sql, tuple(params)), count_rows, COUNT_CACHE_TTL)

                # Buscar dados paginados - baseado nos dados dos estabelecimentos
                offset = (page - 1) * per_page
                # Em fetch_all: sem LIMIT SQL para retornar tudo, MAS avisar que há limite prático (~100K)
                # para evitar serialização JSON lenta. Para obter > 100K, usar paginação.
                # Em paginação: aplicar LIMIT e OFFSET para browsing
                if fetch_all:
                    limit_offset_sql = f"LIMIT {FETCH_ALL_MAX_FOR_JSON}"  # Limite de segurança para JSON
                else:
                    limit_offset_sql = "LIMIT ? OFFSET ?"

                if use_fast_path:
                    # Fast path optimizado: sem LEFT JOIN a municipios (muito lento)
                    # Em fetch_all sem ORDER BY: máxima velocidade
                    order_clause_fast = ""
                    if not fetch_all and not where_clauses:
                        order_clause_fast = "ORDER BY est.cnpj_basico"
                    
                    sql_data = f"""
                        SELECT
                            SUBSTR(est.cnpj_basico || est.cnpj_ordem || est.cnpj_dv, 1, 2) || '.' ||
                            SUBSTR(est.cnpj_basico || est.cnpj_ordem || est.cnpj_dv, 3, 3) || '.' ||
                            SUBSTR(est.cnpj_basico || est.cnpj_ordem || est.cnpj_dv, 6, 3) || '/' ||
                            SUBSTR(est.cnpj_basico || est.cnpj_ordem || est.cnpj_dv, 9, 4) || '-' ||
                            SUBSTR(est.cnpj_basico || est.cnpj_ordem || est.cnpj_dv, 13, 2) as cnpj_formatado,
                            '' as razao_social,
                            COALESCE(est.nome_fantasia, 'N/A') as nome_fantasia,
                            CASE WHEN est.situacao_cadastral = '02' THEN 'ATIVA'
                                 WHEN est.situacao_cadastral = '03' THEN 'SUSPENSA'
                                 WHEN est.situacao_cadastral = '04' THEN 'INAPTA'
                                 WHEN est.situacao_cadastral = '08' THEN 'BAIXADA'
                                 ELSE 'NÃO INFORMADO' END as situacao,
                            est.uf,
                            '' as municipio,
                            '' as porte,
                            '' as natureza_juridica
                        FROM estabelecimentos_completos est
                        WHERE {where_sql}
                        {order_clause_fast}
                        {limit_offset_sql}
                    """
                else:
                    # for heavy path, avoid ordering by empresa fields when no filters are applied
                    # Ordenar por chave primária do estabelecimento para reduzir custo de sort.
                    order_clause = 'est.cnpj_basico, est.cnpj_ordem'
                    sql_data = f"""
                        SELECT
                            SUBSTR(est.cnpj_basico || est.cnpj_ordem || est.cnpj_dv, 1, 2) || '.' ||
                            SUBSTR(est.cnpj_basico || est.cnpj_ordem || est.cnpj_dv, 3, 3) || '.' ||
                            SUBSTR(est.cnpj_basico || est.cnpj_ordem || est.cnpj_dv, 6, 3) || '/' ||
                            SUBSTR(est.cnpj_basico || est.cnpj_ordem || est.cnpj_dv, 9, 4) || '-' ||
                            SUBSTR(est.cnpj_basico || est.cnpj_ordem || est.cnpj_dv, 13, 2) as cnpj_formatado,
                            COALESCE(e.razao_social, 'N/A') as razao_social,
                            COALESCE(est.nome_fantasia, 'N/A') as nome_fantasia,
                            CASE WHEN est.situacao_cadastral = '02' THEN 'ATIVA'
                                 WHEN est.situacao_cadastral = '03' THEN 'SUSPENSA'
                                 WHEN est.situacao_cadastral = '04' THEN 'INAPTA'
                                 WHEN est.situacao_cadastral = '08' THEN 'BAIXADA'
                                 ELSE 'NÃO INFORMADO' END as situacao,
                            est.uf,
                            COALESCE(m.nome_municipio, 'N/A') as municipio,
                            CASE WHEN s.opcao_mei = 'S' THEN 'Microempreendedor Individual (MEI)'
                                   WHEN e.porte = '01' THEN 'Microempresa (ME)'
                                   WHEN e.porte = '03' THEN 'Empresa de Pequeno Porte (EPP)'
                                   WHEN e.porte = '05' THEN 'Demais portes'
                                 ELSE 'Não Informado' END as porte,
                            COALESCE(n.descricao_natureza, 'N/A') as natureza_juridica
                        FROM estabelecimentos_completos est
                        LEFT JOIN empresas_completas e ON est.cnpj_basico = e.cnpj_basico
                        LEFT JOIN naturezas n ON e.natureza_juridica = n.codigo_natureza
                        LEFT JOIN simples s ON est.cnpj_basico = s.cnpj_basico
                        LEFT JOIN cnaes c ON est.cnae_fiscal_principal = c.codigo_cnae
                        LEFT JOIN municipios m ON est.municipio = m.codigo_municipio
                        WHERE {where_sql}
                        ORDER BY {order_clause}
                        {limit_offset_sql}
                    """

                try:
                    # Em fetch_all sem ORDER: 10s timeout. Com ORDER ou paginação: 60s
                    data_timeout = 10 if (fetch_all and not order_clause_fast) else 60
                    self.db.connection.set_progress_handler(_deadline_handler(data_timeout), 1000)
                    sql_params = params if fetch_all else (params + [per_page, offset])
                    cursor.execute(sql_data, sql_params)
                except sqlite3.OperationalError as oe:
                    return jsonify({"error": "query_timeout", "message": "Data query timed out after 10s (verifique se filtros estão muito genéricos)", "details": str(oe)}), 503
                finally:
                    try:
                        self.db.connection.set_progress_handler(None, 0)
                    except Exception:
                        pass
                resultados = cursor.fetchall()
                tempo = time.time() - inicio

                # Formatar resultados
                dados = []
                fetch_all_limit_reached = False
                for i, row in enumerate(resultados):
                    if fetch_all and i >= FETCH_ALL_MAX_FOR_JSON:
                        # SQL LIMIT já força isso, mas marcar por segurança
                        fetch_all_limit_reached = True
                        break
                    dados.append({
                        "cnpj_formatado": row[0],
                        "razao_social": row[1],
                        "nome_fantasia": row[2],
                        "situacao": row[3],
                        "uf": row[4],
                        "municipio": row[5],
                        "porte": row[6],
                        "natureza_juridica": row[7]
                    })

                # Se fetch_all, usar o total do COUNT; senão, contar os dados retornados
                if fetch_all:
                    # total já tem o valor do COUNT se use_fast_path; senão usar len(dados)
                    if total is None:
                        total = len(dados)
                    per_page = len(dados)
                elif total is None:
                    # Total aproximado para manter paginação funcional quando COUNT expira.
                    total = offset + len(dados)

                response_obj = {
                    "success": True,
                    "data": dados,
                    "pagination": {
                        "page": page,
                        "per_page": per_page,
                        "total": total,
                        "pages": (total + per_page - 1) // per_page if per_page else 1
                    },
                    "query_info": {
                        "filters_applied": len(where_clauses),
                        "execution_time": round(tempo, 3)
                    },
                    "timestamp": datetime.now().isoformat()
                }
                
                # Se fetch_all atingiu limite de 100K, avisar cliente
                if fetch_all and (fetch_all_limit_reached or len(dados) >= FETCH_ALL_MAX_FOR_JSON):
                    response_obj["warning"] = f"Resultado limitado a {FETCH_ALL_MAX_FOR_JSON:,} registros (limite de segurança JSON). Use paginação (page/per_page) para visualizar mais dados."
                
                return jsonify(response_obj)

            except Exception as e:
                return jsonify({"error": str(e)}), 500

        @self.app.route('/export', methods=['POST'])
        def export_data():
            """Exporta dados filtrados em CSV (síncrono). Para exportações grandes, prefira /export-async."""
            try:
                payload = request.get_json(silent=True) or {}
                filtros = payload['filtros'] if isinstance(payload.get('filtros'), dict) else payload
                return jsonify(run_export(self.db_path, filtros))
            except ExportError as e:
                body = {"error": e.code, "message": e.message}
                if e.details:
                    body["details"] = e.details
                return jsonify(body), e.status
            except Exception as e:
                self.app.logger.error("Exception in /export: %s", traceback.format_exc())
                return jsonify({"error": str(e)}), 500

        @self.app.route('/download/<filename>')
        def download_file(filename):
            """Entrega o CSV gerado e o remove do servidor ao fim do download (o arquivo final fica com o usuário)."""
            target = os.path.join(EXPORT_DIR, filename)
            if not is_valid_export_filename(filename) or not os.path.isfile(target):
                return jsonify({"error": "File not found"}), 404

            def stream_and_remove():
                # Streaming com finally: send_file não executa callbacks de fechamento (direct_passthrough).
                try:
                    with open(target, 'rb') as fh:
                        while chunk := fh.read(1 << 16):
                            yield chunk
                finally:
                    try:
                        os.remove(target)
                    except OSError:
                        pass

            return Response(stream_and_remove(), mimetype='text/csv', headers={
                'Content-Disposition': f'attachment; filename="{filename}"',
                'Content-Length': str(os.path.getsize(target)),
            })

def create_app(db_path="data/cnpj_database.db"):
    """Factory function para criar a aplicação Flask"""
    cnpj_app = CNPJApp(db_path=db_path)
    return cnpj_app.app

def main():
    """Executa o servidor Flask"""
    print("INICIANDO SERVIDOR FLASK - SISTEMA CNPJ")
    print("=" * 60)
    # Calcular caminho do DB relativo ao diretório raiz do projeto (pai da pasta src)
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
    db_path = os.path.join(repo_root, 'data', 'cnpj_database.db')
    if not os.path.exists(db_path):
        print(f"ERROR: Banco de dados não encontrado em {db_path}!")
        print("TIP: Coloque o arquivo data/cnpj_database.db ou execute import_data.py para gerar o DB")
        return

    # Criar aplicação apontando para o DB em data/
    app = create_app(db_path=db_path)

    print("Servidor configurado com sucesso!")
    print("Endpoints disponíveis:")
    print("   http://localhost:5000/          - Página inicial")
    print("   http://localhost:5000/health    - Status do sistema")
    print("   http://localhost:5000/stats     - Estatísticas")
    print("   http://localhost:5000/filters   - Opções de filtros")
    print("   http://localhost:5000/query     - Consultar dados (POST)")
    print("   http://localhost:5000/export    - Exportar CSV (POST, síncrono)")
    print("   http://localhost:5000/export-async - Exportar CSV em segundo plano (POST)")

    print("\nINICIANDO SERVIDOR NA PORTA 5000...")
    print("   Para parar: Ctrl+C")

    # Escuta só em localhost por padrão (os dados são pessoais e a API não tem autenticação).
    # Para expor na rede: CNPJ_HOST=0.0.0.0
    host = os.environ.get('CNPJ_HOST', '127.0.0.1')
    # Executar servidor (debug desabilitado para evitar restarts durante operações longas)
    app.run(host=host, port=5000, debug=False, use_reloader=False, threaded=True)

if __name__ == "__main__":
    main()