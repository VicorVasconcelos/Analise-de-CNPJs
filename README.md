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
data/               banco SQLite (não versionado)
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
| `GET /bairros?uf=` | bairros da UF (regra de negócio: só `DF`; o filtro de bairro também só vale para DF) |
| `POST /query` | consulta paginada com filtros; o total de uma busca fica em cache por 10 min |
| `POST /export-async` | inicia a exportação em segundo plano, retorna `job_id` |
| `GET /export-status/<job_id>` | fase, progresso e resultado do job |
| `POST /export` | exportação síncrona (aceita os filtros direto ou em `{"filtros": {...}}`) |
| `GET /download/<arquivo>` | baixa o CSV gerado e o remove do servidor |

## Exportação

- O CSV é gravado em streaming numa pasta temporária (`CNPJ_EXPORT_DIR`, padrão: `%TEMP%\cnpj_exports`) e inclui só os estabelecimentos que casam com o filtro (limite padrão de 100.000 linhas).
- O arquivo é removido do servidor após o download; exportações não baixadas expiram após 2 h.
- A leitura de estabelecimentos, empresas, simples e sócios é pré-carregada em paralelo para reduzir a leitura aleatória em disco.
- Telefones: vêm da view `vw_estabelecimentos_telefones` quando ela existe no banco; caso contrário, das colunas `ddd_1/telefone_1/ddd_2/telefone_2`.
- Variáveis de ambiente opcionais:

| Variável | Padrão | Função |
|---|---|---|
| `CNPJ_EXPORT_MAX_ROWS` | 100000 | limite de linhas |
| `CNPJ_EXPORT_JOB_TIMEOUT` | 3600 | timeout (s) do job assíncrono |
| `CNPJ_EXPORT_SQL_TIMEOUT` | 600 | timeout (s) do `/export` síncrono |
| `CNPJ_EXPORT_PREFETCH_THREADS` | 8 | threads de pré-carregamento (`0` desativa) |
| `CNPJ_EXPORT_MAX_JOBS` | 2 | jobs simultâneos |
| `CNPJ_EXPORT_DIR` | `%TEMP%\cnpj_exports` | pasta de saída |
| `CNPJ_EXPORT_FILE_TTL_SECONDS` | 7200 | tempo até apagar CSVs não baixados |

### Contrato do layout do CSV

Separador `;`, UTF-8 com BOM, 21 colunas, nesta ordem:

`CNPJ;RAZAO_SOCIAL;NOME_FANTASIA;SITUACAO_EMPRESA;DATA_SITUACAO;ENDERECO_COMPLETO;CEP;UF;NOME_MUNICIPIO;TELEFONE;TELEFONE 2;EMAIL;DESCRICAO_CNAE;BAIRRO;PORTE;CAPITAL_SOCIAL;MEI;MATRIZ_FILIAL;NOME_SOCIO;QUALIFICACAO_SOCIO;CPF_SOCIO`

Ordenação: empresas ativas primeiro, depois com telefone, depois com e-mail, depois razão social e CNPJ. Mudanças no layout exigem definir uma nova versão do CSV e registrar aqui.

## Testes

```powershell
python -m pytest tests -q
```

## Contato

Victor Vasconcelos
