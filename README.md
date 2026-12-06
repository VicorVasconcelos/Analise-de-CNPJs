# Sistema de Análise de Dados do CNPJ

Backend Flask + frontend estático para consultar e exportar os dados abertos de CNPJ da Receita Federal, armazenados em SQLite.

- Backend: Python 3.13, Flask, SQLite
- Frontend: HTML/CSS/JS puro (`web/`)

## Estrutura

```
src/
  app.py            rotas da API (/health, /stats, /filters, /municipios, /query, /export, /download)
  filters.py        construção dos filtros SQL (compartilhada por /query e export)
  export_service.py geração do CSV (seleção, sócios, escrita em streaming, jobs em segundo plano)
  export_api.py     /export-async e /export-status/<job_id>
  database.py       acesso ao SQLite (uma conexão por thread) e criação do esquema
  cache.py          cache TTL em memória com execução única por chave
web/                interface (index.html, script.js, styles.css)
scripts/            importação, índices, agregados e manutenção do banco
tools/              utilitários (validação de export, sincronização com o Trello)
config/sql/         índices SQL
tests/              testes (pytest)
data/               banco SQLite e CSVs exportados (não versionados)
logs/               server.err (não versionado)
```

## Instalação (Windows / PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt          # só o necessário para rodar o servidor
pip install -r requirements-dev.txt      # + pytest e dependências dos scripts
```

## Preparação dos dados

O banco fica em `data/cnpj_database.db` (dezenas de GB; nunca versionar). Faça backup antes de alterações.

```powershell
python scripts\import_projeto_cnpj.py        # importa os dados
python scripts\import_estabelecimentos.py
sqlite3 data/cnpj_database.db ".read config/sql/create_indexes.sql"   # índices (uma vez)
python scripts\create_aggregates.py          # tabelas aggregates_* usadas por /filters e /stats
```

## Executar

```powershell
python src\app.py
```

Abra http://localhost:5000. O servidor escuta apenas em `127.0.0.1`; para expor na rede defina `CNPJ_HOST=0.0.0.0` (a API não tem autenticação e serve dados cadastrais).

## API

| Rota | Descrição |
|---|---|
| `GET /health` | status do banco e total de estabelecimentos (usa `aggregates_meta`) |
| `GET /stats`, `GET /filters`, `GET /municipios?uf=` | estatísticas e opções de filtros (cacheadas) |
| `POST /query` | consulta paginada com filtros; o total de uma busca fica em cache por 10 min |
| `POST /export-async` | inicia a exportação em segundo plano, retorna `job_id` |
| `GET /export-status/<job_id>` | fase, progresso e resultado do job |
| `POST /export` | exportação síncrona |
| `GET /download/<arquivo>` | baixa um CSV gerado em `data/exports/` |

## Exportação

- O CSV é gravado em streaming em `data/exports/` e inclui só os estabelecimentos que casam com o filtro (limite padrão de 100.000 linhas).
- A leitura de estabelecimentos, empresas, simples e sócios é pré-carregada em paralelo para reduzir a leitura aleatória em disco.
- Variáveis de ambiente opcionais:

| Variável | Padrão | Função |
|---|---|---|
| `CNPJ_EXPORT_MAX_ROWS` | 100000 | limite de linhas |
| `CNPJ_EXPORT_JOB_TIMEOUT` | 3600 | timeout (s) do job assíncrono |
| `CNPJ_EXPORT_SQL_TIMEOUT` | 600 | timeout (s) do `/export` síncrono |
| `CNPJ_EXPORT_PREFETCH_THREADS` | 8 | threads de pré-carregamento (`0` desativa) |
| `CNPJ_EXPORT_MAX_JOBS` | 2 | jobs simultâneos |
| `CNPJ_EXPORT_DIR` | `data/exports` | pasta de saída |

### Contrato do layout do CSV

O layout (22 colunas, ordem e nomes dos cabeçalhos, separador `;`, UTF-8 com BOM) é um contrato de saída. Mudanças exigem definir uma nova versão do CSV e registrar aqui.

## Testes

```powershell
python -m pytest tests -q
```

## Contato

Victor Vasconcelos
