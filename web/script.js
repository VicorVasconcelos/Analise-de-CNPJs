// Configuração da API
const API_BASE_URL = 'http://localhost:5000';

// Estado da aplicação
let currentPage = 1;
let currentFilters = {};
let totalResults = 0;
let resultsPerPage = 50;
let useFetchAll = false;
let cnaeOptions = [];
const selectedCnaes = new Map();

// Estratégia de pré-carregamento paginado
const PREFETCH_INITIAL_PAGES = 3;
const PREFETCH_CONCURRENCY = 3;
const pageCache = new Map();
let currentSearchToken = 0;
const activeQueryControllers = new Set();

// Elementos DOM
const statusCard = document.getElementById('statusCard');
const filtersForm = document.getElementById('filtersForm');
const resultsSection = document.getElementById('resultsSection');
const resultsTable = document.getElementById('resultsTable');
const resultsBody = document.getElementById('resultsBody');
const resultsCount = document.getElementById('resultsCount');
const pagination = document.getElementById('pagination');
const loadingOverlay = document.getElementById('loadingOverlay');
const searchBtn = document.getElementById('searchBtn');
const exportBtn = document.getElementById('exportBtn');
const clearFiltersBtn = document.getElementById('clearFilters');

// Inicialização
document.addEventListener('DOMContentLoaded', function() {
    initializeApp();
});

// Função principal de inicialização
async function initializeApp() {
    try {
        const apiConnected = await checkAPIStatus();

        if (apiConnected) {
            await loadFilters();
            setupEventListeners();
        } else {
            // API offline - configurar interface limitada
            setupOfflineInterface();
        }
    } catch (error) {
        console.error('Erro na inicialização:', error);
        setupOfflineInterface();
    }
}

// Configurar interface quando API está offline
function setupOfflineInterface() {
    // Desabilitar formulário de filtros
    const filterInputs = filtersForm.querySelectorAll('input, select, button');
    filterInputs.forEach(input => {
        input.disabled = true;
    });

    // Adicionar botão de reconexão
    const reconnectBtn = document.createElement('button');
    reconnectBtn.innerHTML = '<i class="fas fa-refresh"></i> Tentar Reconectar';
    reconnectBtn.className = 'btn btn-primary';
    reconnectBtn.style.margin = '20px auto';
    reconnectBtn.style.display = 'block';
    reconnectBtn.onclick = () => location.reload();

    statusCard.appendChild(reconnectBtn);
}

// Verificar status da API
async function checkAPIStatus() {
    try {
        showLoading('Verificando status da API...');
        const response = await fetch(`${API_BASE_URL}/health`, {
            method: 'GET',
            headers: {
                'Content-Type': 'application/json',
            },
            mode: 'cors'
        });

        if (!response.ok) {
            throw new Error(`HTTP ${response.status}: ${response.statusText}`);
        }

        const data = await response.json();

        if (data.status === 'healthy') {
            statusCard.innerHTML = `
                <div class="status-card healthy">
                    <i class="fas fa-check-circle" style="color: #27ae60; font-size: 2em;"></i>
                    <h3>Sistema Operacional</h3>
                    <p>API funcionando corretamente</p>
                    <p><strong>${formatNumber(data.total_empresas)}</strong> empresas na base</p>
                </div>
            `;
            return true;
        } else {
            throw new Error('API não está saudável');
        }
    } catch (error) {
        console.error('Erro na verificação da API:', error);
        statusCard.innerHTML = `
            <div class="status-card error">
                <i class="fas fa-exclamation-triangle" style="color: #e74c3c; font-size: 2em;"></i>
                <h3>Servidor Flask Offline</h3>
                <p><strong>Erro:</strong> ${error.message}</p>
                <p><strong>Solução:</strong></p>
                <ol style="text-align: left; margin: 10px 0;">
                    <li>Abra um terminal na pasta do projeto</li>
                    <li>Execute: <code>python app.py</code></li>
                    <li>Aguarde a mensagem "Running on http://127.0.0.1:5000"</li>
                    <li>Recarregue esta página</li>
                </ol>
            </div>
        `;
        return false;
    } finally {
        hideLoading();
    }
}

// Carregar opções de filtros
async function loadFilters() {
    console.log('[INFO] Carregando filtros...');
    const startTime = Date.now();
    
    try {
        const response = await fetch(`${API_BASE_URL}/filters`, {
            method: 'GET',
            headers: {
                'Content-Type': 'application/json',
            },
            mode: 'cors'
        });

        if (!response.ok) {
            throw new Error(`HTTP ${response.status}: ${response.statusText}`);
        }

        const data = await response.json();
        
        const loadTime = ((Date.now() - startTime) / 1000).toFixed(2);
        console.log(`[INFO] Filtros carregados em ${loadTime}s`);

        // Helper to safely read value/label from various backend shapes
        function readValue(o, keys) {
            for (const k of keys) if (o && o[k] !== undefined) return o[k];
            return '';
        }

        // Carregar UFs (suporta {value,label} ou {uf,count})
        const ufSelect = document.getElementById('uf');
        if (ufSelect) {
            ufSelect.innerHTML = '<option value="">Todos os estados</option>';
            const ufsArr = data.ufs || [];
            // Ordenar UFs alfabeticamente (case-insensitive), suportando formatos {value,label} ou {uf,count}
            const sortedUfs = ufsArr.slice().sort((a, b) => {
                const aLabel = (readValue(a, ['label', 'uf']) || '').toString().toUpperCase();
                const bLabel = (readValue(b, ['label', 'uf']) || '').toString().toUpperCase();
                return aLabel.localeCompare(bLabel);
            });
            sortedUfs.forEach(uf => {
                const option = document.createElement('option');
                const val = readValue(uf, ['value', 'uf']);
                const label = readValue(uf, ['label', 'uf']);
                option.value = val || label || '';
                option.textContent = label || val || '';
                ufSelect.appendChild(option);
            });
        }

        // Preparar CNAEs para o seletor com busca e chips
        cnaeOptions = (data.cnaes || []).map(cnae => ({
            value: cnae.value,
            label: cnae.label
        })).filter(cnae => cnae.value);

        // Carregar Naturezas Jurídicas
        // Carregar Naturezas Jurídicas (vários formatos: data.naturezas OR data.naturezas_juridicas)
        const naturezaSelect = document.getElementById('natureza_juridica');
        if (naturezaSelect) {
            naturezaSelect.innerHTML = '<option value="">Todas as naturezas</option>';
            const natArr = data.naturezas || data.naturezas_juridicas || [];
            natArr.forEach(natureza => {
                const option = document.createElement('option');
                // suporte a {value,label} ou {codigo,descricao}
                const val = readValue(natureza, ['value', 'codigo']);
                const label = readValue(natureza, ['label', 'descricao']);
                option.value = val || label || '';
                option.textContent = label || val || '';
                naturezaSelect.appendChild(option);
            });
        }

        // Carregar Portes de Empresa
        const porteSelect = document.getElementById('porte');
        if (porteSelect) {
            porteSelect.innerHTML = '<option value="">Todos os portes</option>';
            const porteArr = data.portes || [];
            porteArr.forEach(porte => {
                const option = document.createElement('option');
                const val = readValue(porte, ['value']);
                const label = readValue(porte, ['label']);
                option.value = val || label || '';
                option.textContent = label || val || '';
                porteSelect.appendChild(option);
            });
        }

        // Carregar Situações Cadastrais
        const situacaoSelect = document.getElementById('situacao_cadastral');
        if (situacaoSelect) {
            situacaoSelect.innerHTML = '<option value="">Todas as situações</option>';
            const situArr = data.situacoes_cadastrais || [];
            situArr.forEach(situacao => {
                const option = document.createElement('option');
                const val = readValue(situacao, ['value']);
                const label = readValue(situacao, ['label']);
                option.value = val || label || '';
                option.textContent = label || val || '';
                situacaoSelect.appendChild(option);
            });
        }

        // Carregar Opções Simples Nacional
        const simplesSelect = document.getElementById('opcao_simples');
        if (simplesSelect) {
            simplesSelect.innerHTML = '<option value="">Todas as opções</option>';
            const simplesArr = data.simples_opcoes || [];
            simplesArr.forEach(opcao => {
                const option = document.createElement('option');
                const val = readValue(opcao, ['value']);
                const label = readValue(opcao, ['label']);
                option.value = val || label || '';
                option.textContent = label || val || '';
                simplesSelect.appendChild(option);
            });
        }

    } catch (error) {
        console.error('Erro ao carregar filtros:', error);

        // Opções padrão quando API está offline
        const porteSelect = document.getElementById('porte');
        if (porteSelect) porteSelect.innerHTML = '<option value="">Servidor offline - Inicie o Flask</option>';

        const simplesSelect = document.getElementById('opcao_simples');
        if (simplesSelect) simplesSelect.innerHTML = '<option value="">Servidor offline - Inicie o Flask</option>';
    }
}

// Configurar event listeners
function setupEventListeners() {
    filtersForm.addEventListener('submit', handleSearch);
    clearFiltersBtn.addEventListener('click', clearFilters);
    exportBtn.addEventListener('click', handleExport);

    const ufSelect = document.getElementById('uf');
    if (ufSelect) {
        ufSelect.addEventListener('change', () => loadMunicipios(ufSelect.value));
    }

    const cnaeSearch = document.getElementById('cnaeSearch');
    if (cnaeSearch) {
        cnaeSearch.addEventListener('input', () => renderCnaeSuggestions(cnaeSearch.value));
        cnaeSearch.addEventListener('focus', () => renderCnaeSuggestions(cnaeSearch.value));
    }

    document.addEventListener('click', event => {
        if (!event.target.closest('.cnae-picker')) {
            const suggestions = document.getElementById('cnaeSuggestions');
            if (suggestions) suggestions.hidden = true;
        }
    });
}

async function loadMunicipios(uf) {
    const municipioSelect = document.getElementById('municipio');
    if (!municipioSelect) return;

    municipioSelect.innerHTML = '<option value="">Todas as cidades</option>';
    municipioSelect.disabled = true;

    if (!uf) {
        municipioSelect.innerHTML = '<option value="">Selecione primeiro uma UF</option>';
        return;
    }

    municipioSelect.innerHTML = '<option value="">Carregando cidades...</option>';
    try {
        const response = await fetch(`${API_BASE_URL}/municipios?uf=${encodeURIComponent(uf)}`);
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const municipios = await response.json();
        municipioSelect.innerHTML = '<option value="">Todas as cidades</option>';
        municipios.forEach(municipio => {
            const option = document.createElement('option');
            option.value = municipio.value;
            option.textContent = municipio.label;
            municipioSelect.appendChild(option);
        });
        municipioSelect.disabled = false;
    } catch (error) {
        console.error('Erro ao carregar municípios:', error);
        municipioSelect.innerHTML = '<option value="">Não foi possível carregar</option>';
        municipioSelect.disabled = true;
    }
}

function renderCnaeSuggestions(query) {
    const suggestions = document.getElementById('cnaeSuggestions');
    if (!suggestions) return;

    const termo = (query || '').trim().toUpperCase();
    const matches = termo
        ? cnaeOptions.filter(cnae => cnae.value.includes(termo) || cnae.label.toUpperCase().includes(termo)).slice(0, 30)
        : cnaeOptions.slice(0, 20);

    suggestions.innerHTML = '';
    if (!matches.length) {
        suggestions.innerHTML = '<div class="cnae-empty">Nenhum CNAE encontrado</div>';
    } else {
        matches.forEach(cnae => {
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'cnae-option';
            button.textContent = cnae.label;
            button.disabled = selectedCnaes.has(cnae.value);
            button.addEventListener('click', () => addCnae(cnae));
            suggestions.appendChild(button);
        });
    }
    suggestions.hidden = false;
}

function addCnae(cnae) {
    if (selectedCnaes.has(cnae.value)) return;
    selectedCnaes.set(cnae.value, cnae.label);
    syncCnaeSelection();

    const search = document.getElementById('cnaeSearch');
    if (search) {
        search.value = '';
        search.focus();
        renderCnaeSuggestions('');
    }
}

function removeCnae(value) {
    selectedCnaes.delete(value);
    syncCnaeSelection();
}

function syncCnaeSelection() {
    const chips = document.getElementById('cnaeSelected');
    const hiddenSelect = document.getElementById('cnae');
    if (!chips || !hiddenSelect) return;

    chips.innerHTML = '';
    hiddenSelect.innerHTML = '';

    selectedCnaes.forEach((label, value) => {
        const chip = document.createElement('span');
        chip.className = 'cnae-chip';

        const text = document.createElement('span');
        text.textContent = label;

        const remove = document.createElement('button');
        remove.type = 'button';
        remove.className = 'cnae-chip-remove';
        remove.setAttribute('aria-label', `Remover ${label}`);
        remove.textContent = 'x';
        remove.addEventListener('click', () => removeCnae(value));

        chip.append(text, remove);
        chips.appendChild(chip);

        const option = document.createElement('option');
        option.value = value;
        option.textContent = label;
        option.selected = true;
        hiddenSelect.appendChild(option);
    });
}

// Manipular busca
async function handleSearch(event) {
    event.preventDefault();

    try {
        showLoading('Buscando resultados...');

        // Coletar filtros do formulário
        const formData = new FormData(filtersForm);
        currentFilters = {};



        // Razão Social
        if (formData.get('razao_social')) {
            currentFilters.razao_social = formData.get('razao_social');
        }

        // UF
        if (formData.get('uf')) {
            currentFilters.uf = formData.get('uf');
        }

        // Município/Cidade
        if (formData.get('municipio')) {
            currentFilters.municipio = formData.get('municipio');
        }

        // CNAEs selecionados pelos chips
        if (cnaeSelected.size === 1) {
            currentFilters.cnae = Array.from(cnaeSelected.keys())[0];
        } else if (cnaeSelected.size > 1) {
            currentFilters.cnae = Array.from(cnaeSelected.keys());
        }

        // Natureza Jurídica
        if (formData.get('natureza_juridica')) {
            currentFilters.natureza_juridica = formData.get('natureza_juridica');
        }

        // Porte da Empresa
        if (formData.get('porte')) {
            currentFilters.porte = formData.get('porte');
        }

        // Situação Cadastral
        if (formData.get('situacao_cadastral')) {
            currentFilters.situacao_cadastral = formData.get('situacao_cadastral');
        }

        // Opção Simples Nacional
        if (formData.get('opcao_simples')) {
            currentFilters.opcao_simples = formData.get('opcao_simples');
        }



        // Resetar página e cache para a nova busca
        currentPage = 1;
        pageCache.clear();

        // Fazer busca
        await performSearch();

    } catch (error) {
        console.error('Erro na busca:', error);
        showError('Erro ao realizar busca');
    } finally {
        hideLoading();
    }
}

// Realizar busca na API
async function performSearch() {
    try {
        // Cada busca ganha um token; prefetch antigo é ignorado quando token muda
        const searchToken = ++currentSearchToken;

        // 1) Carregar imediatamente a página atual para resposta rápida ao usuário
        const firstPageData = await fetchPageData(currentPage, searchToken);
        pageCache.set(currentPage, firstPageData.data || []);
        totalResults = firstPageData.pagination ? firstPageData.pagination.total : 0;

        displayResults(firstPageData.data || []);
        updatePagination();
        showResultsSection();

        // 2) Pré-carregar as 10 primeiras páginas com prioridade
        const totalPages = Math.max(1, Math.ceil(totalResults / resultsPerPage));
        const initialPages = [];
        for (let p = 1; p <= Math.min(PREFETCH_INITIAL_PAGES, totalPages); p++) {
            if (p !== currentPage && !pageCache.has(p)) {
                initialPages.push(p);
            }
        }
        prefetchPages(initialPages, searchToken);

    } catch (error) {
        console.error('Erro na busca:', error);
        showError('Erro ao buscar dados');
    }
}

function buildPageQueryParams(page) {
    return {
        ...currentFilters,
        page,
        per_page: resultsPerPage,
        fetch_all: false
    };
}

async function fetchPageData(page, searchToken) {
    // Se a busca mudou, não seguir com requisições antigas
    if (searchToken !== currentSearchToken) {
        throw new Error('Busca substituída por uma nova solicitação.');
    }

    const controller = new AbortController();
    activeQueryControllers.add(controller);

    try {
        const response = await fetch(`${API_BASE_URL}/query`, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
            },
            body: JSON.stringify(buildPageQueryParams(page)),
            signal: controller.signal
        });

        if (!response.ok) {
            throw new Error(`Erro na API: ${response.status}`);
        }

        return response.json();
    } finally {
        activeQueryControllers.delete(controller);
    }
}

async function prefetchPages(pages, searchToken) {
    if (!pages || pages.length === 0) {
        return;
    }

    const queue = pages.slice();
    const workers = [];

    for (let i = 0; i < PREFETCH_CONCURRENCY; i++) {
        workers.push((async () => {
            while (queue.length > 0) {
                if (searchToken !== currentSearchToken) {
                    return;
                }

                const page = queue.shift();
                if (!page || pageCache.has(page)) {
                    continue;
                }

                try {
                    const data = await fetchPageData(page, searchToken);
                    pageCache.set(page, data.data || []);
                } catch (err) {
                    // Prefetch é best-effort: ignora falhas e segue para outras páginas
                    console.warn(`Prefetch falhou para página ${page}:`, err.message || err);
                }
            }
        })());
    }

    await Promise.allSettled(workers);
}

// Exibir resultados na tabela
function displayResults(results) {
    if (!results || results.length === 0) {
        resultsBody.innerHTML = `
            <tr>
                <td colspan="8" style="text-align: center; padding: 40px; color: #7f8c8d;">
                    <i class="fas fa-search" style="font-size: 2em; margin-bottom: 10px;"></i><br>
                    Nenhum resultado encontrado com os filtros aplicados.
                </td>
            </tr>
        `;
        resultsCount.textContent = 'Nenhum resultado';
        return;
    }

    resultsBody.innerHTML = results.map(row => `
        <tr>
            <td>${row.cnpj_formatado || '-'}</td>
            <td>${row.razao_social || '-'}</td>
            <td>${row.nome_fantasia || '-'}</td>
            <td>${row.situacao || '-'}</td>
            <td>${row.uf || '-'}</td>
            <td>${row.municipio || '-'}</td>
            <td>${row.porte || '-'}</td>
            <td>${row.natureza_juridica || '-'}</td>
        </tr>
    `).join('');

    const startResult = (currentPage - 1) * resultsPerPage + 1;
    const endResult = Math.min(currentPage * resultsPerPage, totalResults);
    const cachedPages = pageCache.size;
    const totalPages = Math.max(1, Math.ceil(totalResults / resultsPerPage));
    resultsCount.textContent = `${formatNumber(startResult)}-${formatNumber(endResult)} de ${formatNumber(totalResults)} resultados | cache: ${cachedPages}/${totalPages} páginas`;
}

// Atualizar paginação
function updatePagination() {
    const totalPages = Math.ceil(totalResults / resultsPerPage);

    if (totalPages <= 1) {
        pagination.innerHTML = '';
        return;
    }

    let paginationHTML = '';

    // Botão anterior
    paginationHTML += `
        <button onclick="goToPage(${currentPage - 1})" ${currentPage === 1 ? 'disabled' : ''}>
            <i class="fas fa-chevron-left"></i> Anterior
        </button>
    `;

    // Páginas
    const startPage = Math.max(1, currentPage - 2);
    const endPage = Math.min(totalPages, currentPage + 2);

    if (startPage > 1) {
        paginationHTML += `<button onclick="goToPage(1)">1</button>`;
        if (startPage > 2) {
            paginationHTML += `<span>...</span>`;
        }
    }

    for (let i = startPage; i <= endPage; i++) {
        paginationHTML += `
            <button onclick="goToPage(${i})" ${i === currentPage ? 'class="active"' : ''}>
                ${i}
            </button>
        `;
    }

    if (endPage < totalPages) {
        if (endPage < totalPages - 1) {
            paginationHTML += `<span>...</span>`;
        }
        paginationHTML += `<button onclick="goToPage(${totalPages})">${totalPages}</button>`;
    }

    // Botão próximo
    paginationHTML += `
        <button onclick="goToPage(${currentPage + 1})" ${currentPage === totalPages ? 'disabled' : ''}>
            Próximo <i class="fas fa-chevron-right"></i>
        </button>
    `;

    pagination.innerHTML = paginationHTML;
}

// Ir para página específica
async function goToPage(page) {
    if (page < 1 || page > Math.ceil(totalResults / resultsPerPage) || page === currentPage) {
        return;
    }

    currentPage = page;
    // Navegação instantânea quando página já está no cache
    if (pageCache.has(page)) {
        displayResults(pageCache.get(page));
        updatePagination();
        return;
    }

    showLoading('Carregando página...');

    try {
        const data = await fetchPageData(page, currentSearchToken);
        pageCache.set(page, data.data || []);
        totalResults = data.pagination ? data.pagination.total : totalResults;

        displayResults(data.data || []);
        updatePagination();

        // Pré-carrega páginas vizinhas para navegação suave
        const totalPages = Math.max(1, Math.ceil(totalResults / resultsPerPage));
        const neighbors = [page + 1, page + 2, page - 1, page - 2]
            .filter(p => p >= 1 && p <= totalPages && !pageCache.has(p));
        prefetchPages(neighbors, currentSearchToken);
    } finally {
        hideLoading();
    }
}

// Manipular exportação
async function handleExport() {
    try {
        const EXPORT_LIMIT = 100000;

        // Cancela prefetch/queries em curso para priorizar o export no backend.
        currentSearchToken++;
        for (const controller of activeQueryControllers) {
            try {
                controller.abort();
            } catch (_) {
                // no-op
            }
        }
        activeQueryControllers.clear();

        // Aviso prévio para alinhar expectativa do usuário com o limite atual do backend.
        if (totalResults > EXPORT_LIMIT) {
            const confirmed = window.confirm(
                `A exportação está limitada a ${formatNumber(EXPORT_LIMIT)} registros. ` +
                `Sua busca atual tem ${formatNumber(totalResults)} resultados.\n\n` +
                'Deseja continuar e exportar os primeiros 100.000 registros?'
            );
            if (!confirmed) {
                return;
            }
        }

        showLoading('Iniciando exportação...');

        // O backend gera o CSV em segundo plano; aqui apenas acompanhamos o progresso.
        const startResponse = await fetch(`${API_BASE_URL}/export-async`, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
            },
            body: JSON.stringify(currentFilters),
        });

        if (!startResponse.ok) {
            let backendMessage = '';
            try {
                const errorPayload = await startResponse.json();
                backendMessage = errorPayload?.message || errorPayload?.error || '';
            } catch (_) {
                backendMessage = '';
            }
            throw new Error(`Erro na exportação (${startResponse.status})${backendMessage ? `: ${backendMessage}` : ''}`);
        }

        const { job_id: jobId } = await startResponse.json();
        const data = await waitForExport(jobId);

        if (data.status === 'done' && !data.total_registros) {
            throw new Error('Nenhum registro encontrado para exportação com os filtros atuais.');
        }

        if (data.status === 'done' && data.filename) {
            // Download do arquivo
            const downloadUrl = `${API_BASE_URL}/download/${data.filename}`;
            const link = document.createElement('a');
            link.href = downloadUrl;
            link.download = data.filename;
            document.body.appendChild(link);
            link.click();
            document.body.removeChild(link);

            const exportedCount = data.total_registros ?? data.total_records ?? 0;
            const executionTime = data.execution_time ? `${data.execution_time.toFixed(2)}s` : 'N/A';
            const warningSuffix = data.warning ? `\n${data.warning}` : '';
            showSuccess(`Arquivo ${data.filename} exportado com sucesso!\n(${formatNumber(exportedCount)} registros em ${executionTime})${warningSuffix}`);
        } else {
            throw new Error('Erro ao gerar arquivo de exportação');
        }

    } catch (error) {
        console.error('Erro na exportação:', error);
        showError(error.message || 'Erro ao exportar dados');
    } finally {
        hideLoading();
    }
}

// Acompanha o job de exportação até concluir, atualizando a mensagem de progresso.
async function waitForExport(jobId) {
    const POLL_INTERVAL_MS = 1500;
    const MAX_CONSECUTIVE_FAILURES = 5;
    const startedAt = Date.now();
    let failures = 0;

    while (true) {
        await new Promise((resolve) => setTimeout(resolve, POLL_INTERVAL_MS));

        let response;
        try {
            response = await fetch(`${API_BASE_URL}/export-status/${jobId}`);
        } catch (_) {
            if (++failures >= MAX_CONSECUTIVE_FAILURES) {
                throw new Error('Conexão com o servidor perdida durante a exportação.');
            }
            continue;
        }

        if (response.status === 404) {
            throw new Error('Exportação não encontrada no servidor (ele pode ter sido reiniciado).');
        }
        if (!response.ok) {
            if (++failures >= MAX_CONSECUTIVE_FAILURES) {
                throw new Error(`Falha ao consultar o progresso da exportação (${response.status}).`);
            }
            continue;
        }
        failures = 0;

        const status = await response.json();
        if (status.status === 'error') {
            throw new Error(status.message || 'Erro ao gerar arquivo de exportação');
        }
        if (status.status === 'done') {
            return status;
        }

        const elapsedSeconds = Math.round((Date.now() - startedAt) / 1000);
        showLoading(`${status.message || 'Processando...'} (${elapsedSeconds}s)`);
    }
}

// Limpar filtros
function clearFilters() {
    filtersForm.reset();
    document.getElementById('uf').selectedIndex = -1;
    document.getElementById('municipio').innerHTML = '<option value="">Selecione primeiro uma UF</option>';
    document.getElementById('municipio').disabled = true;
    selectedCnaes.clear();
    syncCnaeSelection();
    document.getElementById('cnaeSearch').value = '';
    document.getElementById('cnaeSuggestions').hidden = true;
    document.getElementById('situacao_cadastral').selectedIndex = -1;
    currentFilters = {};
    hideResultsSection();
}

// Exibir seção de resultados
function showResultsSection() {
    resultsSection.style.display = 'block';
    resultsSection.scrollIntoView({ behavior: 'smooth' });
}

// Ocultar seção de resultados
function hideResultsSection() {
    resultsSection.style.display = 'none';
}

// Utilitários de UI
function showLoading(message = 'Carregando...') {
    loadingOverlay.querySelector('p').textContent = message;
    loadingOverlay.style.display = 'flex';
    searchBtn.disabled = true;
    exportBtn.disabled = true;
}

function hideLoading() {
    loadingOverlay.style.display = 'none';
    searchBtn.disabled = false;
    exportBtn.disabled = false;
}

function showError(message) {
    // Implementação simples de notificação de erro
    alert('Erro: ' + message);
}

function showSuccess(message) {
    // Implementação simples de notificação de sucesso
    alert('Sucesso: ' + message);
}

// Utilitários de formatação
function formatNumber(num) {
    return new Intl.NumberFormat('pt-BR').format(num);
}

function formatCNPJ(cnpj) {
    if (!cnpj || cnpj.length !== 14) return cnpj;
    return cnpj.replace(/(\d{2})(\d{3})(\d{3})(\d{4})(\d{2})/, '$1.$2.$3/$4-$5');
}

function getSituacaoText(codigo) {
    const situacoes = {
        '01': 'Nula',
        '02': 'Ativa',
        '03': 'Suspensa',
        '04': 'Inapta',
        '08': 'Baixada'
    };
    return situacoes[codigo] || codigo || '-';
}

function getPorteText(codigo) {
    const portes = {
        '00': 'Não informado',
        '01': 'Micro empresa',
        '03': 'Empresa de pequeno porte',
        '05': 'Demais'
    };
    return portes[codigo] || codigo || '-';
}

// Exposer função goToPage globalmente para uso nos botões de paginação
window.goToPage = goToPage;