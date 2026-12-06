// Консоль диспетчера — интеграция с бэкендом через POST /api и раздачу статики GET /files
// Распределение выполняется сервером при любом событии изменения набора.
// Ошибки валидации не выводятся текстом: невалидное поле обводится красным.

const API = {
    upload: '/api/v1/upload',
    distribute: '/api/v1/distribute',
    edit: '/api/v1/edit',
    export: '/api/v1/export',
    messages: '/api/v1/messages',
    state: '/api/v1/state',
};

const state = {
    view: null,           // последний ответ сервера {stock, requests, free_stock, summary}
    sort: 'priority-asc', // порядок обработки: приоритет 1 раньше 2 и 3
    filterView: 'all',    // all | reserved | pending | cancelled
    filters: { reserved: true, pending: true, cancelled: true },
    resourceFilter: [],   // коды ресурсов: заявки с любой из этих позиций
    messages: null,       // каталог сообщений об ошибках с сервера
    whMode: false,        // межскладской режим: панели «с других складов»
    whSelected: [],       // выбранные склады (может быть несколько)
    whRows: [],           // [{warehouse, code}] — выбранные ресурсы складов
    whForm: null,         // склад, для которого открыта форма «＋ Ресурс»
    whEdit: null,         // {warehouse, code} — правка ресурса склада
    whEditWarehouse: null, // склад в режиме правки имени/удаления
    whNewForm: false,     // открыта форма создания склада
    whPickStock: false,   // «＋ Ресурс»: идёт выбор склада-получателя
};

// ключ основного склада в ответе сервера (sources, transfers)
const MAIN_WAREHOUSE = 'MAIN';

const SORT_SHORT = {
    'id-asc': 'ID ↑',
    'id-desc': 'ID ↓',
    'priority-asc': 'приоритет ↑',
    'priority-desc': 'приоритет ↓',
    'deficit-desc': 'дефицит ↓',
    'pending-first': 'ожидающие',
};

const deficitSum = (r) => Object.values(r.deficit || {}).reduce((a, b) => a + b, 0);

// --- Сравнение id ровно как на сервере (id_natural_key в session.py) ---
// числа внутри id — как числа (R9 раньше R10), текст — по кодовым точкам
// (R101B < R101C < R101a). Intl.Collator не годится: с sensitivity 'base'
// он безрегистровый и вдобавок locale-зависимый, поэтому витрина
// «приоритет ↑» (порядок обработки) расходилась с сервером на id
// в смешанном регистре.

// сравнение строк по кодовым точкам (как < в Python); оператор < в JS
// сравнивает кодовые единицы UTF-16 и расходится с Python на символах
// вне базовой плоскости
function codePointCompare(a, b) {
    if (a === b) return 0;
    const pointsA = Array.from(a);
    const pointsB = Array.from(b);
    const len = Math.min(pointsA.length, pointsB.length);
    for (let i = 0; i < len; i += 1) {
        const pa = pointsA[i].codePointAt(0);
        const pb = pointsB[i].codePointAt(0);
        if (pa !== pb) return pa - pb;
    }
    return pointsA.length - pointsB.length;
}

function idNaturalKey(id) {
    return `${id}`
        .split(/(\d+)/)
        .filter((part) => part !== '')
        .map((part) => (/^\d+$/.test(part)
            ? [0, Number(part), '']
            : [1, 0, part]));
}

function idCompare(a, b) {
    const keyA = idNaturalKey(a.id);
    const keyB = idNaturalKey(b.id);
    const len = Math.min(keyA.length, keyB.length);
    for (let i = 0; i < len; i += 1) {
        if (keyA[i][0] !== keyB[i][0]) return keyA[i][0] - keyB[i][0];
        if (keyA[i][1] !== keyB[i][1]) return keyA[i][1] - keyB[i][1];
        const byText = codePointCompare(keyA[i][2], keyB[i][2]);
        if (byText !== 0) return byText;
    }
    return keyA.length - keyB.length;
}

const SORTS = {
    'id-asc': (a, b) => idCompare(a, b),
    'id-desc': (a, b) => idCompare(b, a),
    'priority-desc': (a, b) => b.priority - a.priority || idCompare(a, b),
    'priority-asc': (a, b) => a.priority - b.priority || idCompare(a, b),
    'deficit-desc': (a, b) => deficitSum(b) - deficitSum(a) || a.priority - b.priority || idCompare(a, b),
    'pending-first': (a, b) => (a.status === 'pending' ? 0 : 1) - (b.status === 'pending' ? 0 : 1)
        || a.priority - b.priority || idCompare(a, b),
};

const STATUS_LABELS = {
    reserved: 'В резерве',
    pending: 'Ожидает',
    cancelled: 'Отменена',
};

// приоритет словами: 1 — высокий, 2 — средний, 3 и ниже — низкий
function priorityMeta(priority) {
    if (priority === 1) return { label: 'Высокий', cls: 'prio-1' };
    if (priority === 2) return { label: 'Средний', cls: 'prio-2' };
    if (priority === 3) return { label: 'Низкий', cls: 'prio-3' };
    return { label: 'Очень низкий', cls: 'prio-3' };
}

// SVG-иконки из спрайта index.html (без внешних шрифтов и смайликов)
const icon = (name, cls = 'icon') => `<svg class="${cls}" aria-hidden="true"><use href="#i-${name}"/></svg>`;

const LOCAL_MESSAGES = {
    network_error: 'Сервер недоступен. Убедитесь, что бэкенд запущен.',
    server_error: 'Внутренняя ошибка сервера (HTTP {status}). Данные не обновлены — попробуйте ещё раз.',
};

// Серверные коды ошибок -> поле формы для красной обводки
document.addEventListener('DOMContentLoaded', () => {

    // --- DOM ---
    const cardsContainer = document.getElementById('cards-container');
    const stockList = document.getElementById('stock-list');
    const statusBar = document.getElementById('status-bar');
    const hoverLabel = document.getElementById('hover-label');
    const importBtn = document.getElementById('import-btn');
    const importInput = document.getElementById('import-input');
    const exportBtn = document.getElementById('export-btn');
    const addRequestBtn = document.getElementById('add-request-btn');
    const addStockBtn = document.getElementById('add-stock-btn');
    const whBlock = document.getElementById('wh-block');
    const whToggle = document.getElementById('wh-mode-toggle');
    const whPanels = document.getElementById('wh-panels');
    const whNewBtn = document.getElementById('wh-new-btn');
    const whTransfers = document.getElementById('wh-transfers');
    const warehouseList = document.getElementById('warehouse-list');
    const sortBtn = document.getElementById('sort-btn');
    const sortMenu = document.getElementById('sort-menu');
    const sortCurrent = document.getElementById('sort-current');
    const filterSeg = document.getElementById('filter-seg');
    const filterCounts = {
        all: document.getElementById('count-all'),
        reserved: document.getElementById('count-reserved'),
        pending: document.getElementById('count-pending'),
        cancelled: document.getElementById('count-cancelled'),
    };

    // --- Тема: кнопка-иконка, выбор живёт в localStorage и ставится до отрисовки ---
    const themeToggle = document.getElementById('theme-toggle');
    const root = document.documentElement;

    function syncThemeToggle() {
        const dark = root.getAttribute('data-theme') === 'dark';
        themeToggle.setAttribute('aria-pressed', String(dark));
        themeToggle.title = dark ? 'Светлая тема' : 'Тёмная тема';
    }

    function toggleTheme() {
        const dark = root.getAttribute('data-theme') === 'dark';
        if (dark) {
            root.removeAttribute('data-theme');
        } else {
            root.setAttribute('data-theme', 'dark');
        }
        try {
            localStorage.setItem('hih_theme', dark ? 'light' : 'dark');
        } catch { /* приватный режим — тема живёт до перезагрузки */ }
        syncThemeToggle();
        // градиенты сегментов рисуются конкретными цветами темы — перерисовать
        render();
    }

    themeToggle.addEventListener('click', toggleTheme);
    syncThemeToggle();

    // --- Межскладской режим: включён ли показ панелей «с других складов» ---
    try {
        state.whMode = localStorage.getItem('hih_wh_mode') === '1';
    } catch { /* приватный режим — режим живёт до перезагрузки */ }
    whToggle.checked = state.whMode;
    whToggle.addEventListener('change', () => {
        state.whMode = whToggle.checked;
        try {
            localStorage.setItem('hih_wh_mode', state.whMode ? '1' : '0');
        } catch { /* приватный режим */ }
        // панели показываются сразу, а сервер честно пересчитывает
        // распределение и дефициты: выключен — только основной склад,
        // включён — с другими складами (action set_warehouse_mode)
        render();
        setWarehouseMode(state.whMode);
    });

    // «＋ Склад» в шапке: форма создания открывается над карточками
    whNewBtn.addEventListener('click', () => {
        state.whNewForm = !state.whNewForm;
        state.whForm = null;
        state.whEdit = null;
        state.whEditWarehouse = null;
        if (state.whNewForm) {
            whBlock.scrollIntoView({ block: 'nearest' });
        }
        render();
    });

    // --- Меню сортировки ---
    const closeSortMenu = () => {
        sortMenu.classList.remove('show');
        sortBtn.setAttribute('aria-expanded', 'false');
    };

    const openSortMenu = () => {
        sortMenu.classList.add('show');
        sortBtn.setAttribute('aria-expanded', 'true');
    };

    sortBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        const isOpen = sortMenu.classList.contains('show');
        closeSortMenu();
        if (!isOpen) openSortMenu();
    });

    sortMenu.addEventListener('click', (e) => e.stopPropagation());

    sortBtn.addEventListener('keydown', (e) => {
        if (e.key === 'ArrowDown') {
            e.preventDefault();
            openSortMenu();
            const first = sortMenu.querySelector('.dropdown-item');
            if (first) first.focus();
        }
    });

    sortMenu.addEventListener('keydown', (e) => {
        if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
        e.preventDefault();
        const items = [...sortMenu.querySelectorAll('.dropdown-item')];
        const index = items.indexOf(document.activeElement);
        const next = e.key === 'ArrowDown'
            ? (index + 1) % items.length
            : (index - 1 + items.length) % items.length;
        items[next].focus();
    });

    document.addEventListener('click', () => {
        closeSortMenu();
    });

    document.addEventListener('keydown', (e) => {
        if (e.key !== 'Escape') return;
        if (!modal.classList.contains('hidden')) {
            closeModal();
            return;
        }
        if (sortMenu.classList.contains('show')) {
            closeSortMenu();
            sortBtn.focus();
        }
    });

    // --- Красная обводка вместо текста ошибки ---
    function markInvalid(...elements) {
        for (const el of elements) {
            if (el) el.classList.add('invalid');
        }
    }

    // обводка снимается при любом изменении поля
    document.querySelectorAll('input').forEach((input) => {
        input.addEventListener('input', () => input.classList.remove('invalid'));
    });

    // --- API helpers ---
    // id сессии пользователя: живёт в localStorage и переживает перезагрузку страницы
    const SESSION_KEY = 'hih_session_id';

    function getSessionId() {
        let sid = localStorage.getItem(SESSION_KEY);
        if (!sid) {
            sid = (crypto.randomUUID)
                ? crypto.randomUUID()
                : `s-${Math.random().toString(36).slice(2)}-${Date.now().toString(36)}`;
            localStorage.setItem(SESSION_KEY, sid);
        }
        return sid;
    }

    async function api(endpoint, payload = {}) {
        let res;
        try {
            res = await fetch(endpoint, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-Session-Id': getSessionId(),
                },
                body: JSON.stringify(payload),
            });
        } catch {
            return { error: 'network_error', params: {} };
        }
        let data;
        try {
            data = await res.json();
        } catch {
            // тело не JSON (например, страница шлюза) — как сетевая ошибка
            return { error: 'network_error', params: {} };
        }
        if (!res.ok && !(data && data.error)) {
            // HTTP-ошибка без привычного {error} — например, 500 FastAPI
            // {"detail": "Internal Server Error"} после неудачного сохранения
            // сессии на диск. Приводим к общему виду, чтобы существующие
            // проверки view.error сработали и данные на экране не трогались
            return { error: 'server_error', params: { status: res.status } };
        }
        return data;
    }

    async function messageFor(payload) {
        if (LOCAL_MESSAGES[payload.error]) {
            return LOCAL_MESSAGES[payload.error];
        }
        if (!state.messages) {
            const data = await api(API.messages);
            state.messages = (data && data.messages) || {};
        }
        let text = state.messages[payload.error] || payload.error;
        for (const [key, value] of Object.entries(payload.params || {})) {
            text = text.replaceAll(`{${key}}`, value);
        }
        return text;
    }

    let statusTimer = null;
    const statusText = document.getElementById('status-text');
    const statusClose = document.getElementById('status-close');

    statusClose.addEventListener('click', () => statusBar.classList.add('hidden'));

    // тост — только для успешных действий и информации без привязки к полю
    function showStatus(text, kind = 'info', sticky = false) {
        clearTimeout(statusTimer);
        statusText.textContent = text;
        statusBar.className = `status-bar ${kind}`;
        statusBar.setAttribute('role', kind === 'error' ? 'alert' : 'status');
        statusClose.classList.toggle('hidden', !(sticky || kind === 'error'));
        if (!sticky && kind !== 'error') {
            statusTimer = setTimeout(() => statusBar.classList.add('hidden'), 4000);
        }
    }

    async function showServerError(payload, fieldErrors = {}) {
        const field = document.getElementById(fieldErrors[payload.error]);
        if (field) {
            markInvalid(field);
            return;
        }
        showStatus(`Ошибка: ${await messageFor(payload)}`, 'error', true);
    }

    // --- Rendering ---
    // сегменты линии заявки: ширина пропорциональна количеству ресурса;
    // в межскладском режиме резерв раскрашивается по складам-источникам
    function lineSegments(request) {
        const entries = Object.entries(request.items);
        if (!entries.length) {
            const segState = request.status === 'cancelled'
                ? 'cancelled'
                : request.status === 'pending' ? 'short' : 'ok';
            return [{ code: null, qty: 1, state: segState }];
        }
        if (state.whMode && request.status === 'reserved') {
            return reservedSegments(request);
        }
        return entries.map(([code, qty]) => {
            if (request.status === 'reserved') return { code, qty, state: 'ok' };
            if (request.status === 'cancelled') return { code, qty, state: 'cancelled' };
            const short = (request.deficit && request.deficit[code]) || 0;
            return { code, qty, short, state: short > 0 ? 'short' : 'ok' };
        });
    }

    // резерв: один сегмент на ресурс, а доли складов-источников рисуются
    // непрерывным градиентом — без визуального разделения внутри ресурса
    function reservedSegments(request) {
        const segments = [];
        for (const [code, qty] of Object.entries(request.items)) {
            const byLocation = (request.sources || {})[code] || { [MAIN_WAREHOUSE]: qty };
            const parts = Object.entries(byLocation).filter(([, part]) => part > 0);
            segments.push({
                code,
                qty,
                state: 'ok',
                parts,
                // единственный источник — сегмент красим его цветом целиком
                location: parts.length === 1 ? parts[0][0] : null,
            });
        }
        return segments;
    }

    function sourceColor(location) {
        // конкретные цвета (не var()): градиент сегмента переносится
        // в метку-подсказку и в fallback без зависимости от контекста
        return location === MAIN_WAREHOUSE
            ? cssVarColor('--brand')
            : cssVarColor(`--c-${warehouseColor(location)}`);
    }

    function cssVarColor(varName) {
        const value = getComputedStyle(document.documentElement)
            .getPropertyValue(varName)
            .trim();
        return value || '#7700FF';
    }

    // сплошная заливка долями складов: осн. 40% | A 60% — без разрывов
    function segmentGradient(parts) {
        const total = parts.reduce((sum, [, qty]) => sum + qty, 0) || 1;
        let passed = 0;
        const stops = [];
        for (const [location, qty] of parts) {
            const from = (passed / total) * 100;
            passed += qty;
            const to = (passed / total) * 100;
            stops.push(`${sourceColor(location)} ${from.toFixed(2)}% ${to.toFixed(2)}%`);
        }
        return `linear-gradient(90deg, ${stops.join(', ')})`;
    }

    function renderRows(requests) {
        hideHoverLabel();
        cardsContainer.innerHTML = '';
        const visible = requests
            .filter((r) => state.filters[r.status])
            .filter(requestMatchesResource)
            .filter(requestMatchesWarehouse)
            .sort(SORTS[state.sort]);

        if (!requests.length) {
            const empty = document.createElement('div');
            empty.className = 'row empty';
            empty.textContent = 'Заявок нет';
            cardsContainer.appendChild(empty);
            return;
        }

        if (!visible.length) {
            const empty = document.createElement('div');
            empty.className = 'row empty';
            const text = document.createElement('span');
            text.textContent = 'Ни одна заявка не подходит под фильтр';
            const showAll = document.createElement('button');
            showAll.type = 'button';
            showAll.className = 'btn btn-ghost';
            showAll.textContent = 'Показать все';
            showAll.addEventListener('click', (e) => {
                e.stopPropagation();
                state.filterView = 'all';
                state.filters = { ...FILTER_VIEWS.all };
                state.resourceFilter = [];
                state.whSelected = [];
                state.whRows = [];
                render();
            });
            empty.append(text, showAll);
            cardsContainer.appendChild(empty);
            return;
        }

        visible.forEach((request, index) => {
            const prio = priorityMeta(request.priority);
            const row = document.createElement('div');
            row.className = `row request-row status-${request.status}`;
            row.tabIndex = 0;
            // group, а не button: внутри живёт кнопка отмены резерва
            row.setAttribute('role', 'group');
            row.setAttribute('aria-label',
                `Заявка ${request.id}, приоритет ${prio.label.toLowerCase()}, ${STATUS_LABELS[request.status]}`);
            row.style.animationDelay = `${Math.min(index * 25, 250)}ms`;
            row.dataset.id = request.id;

            const id = document.createElement('span');
            id.className = 'row-id';
            id.textContent = request.id;

            // линия фиксированной ширины: одинаковый масштаб у всех заявок
            const line = document.createElement('div');
            line.className = 'row-bar';
            for (const seg of lineSegments(request)) {
                const el = document.createElement('span');
                const colorClass = seg.location && seg.location !== MAIN_WAREHOUSE
                    ? ` ${warehouseColor(seg.location)}` : '';
                el.className = `seg ${seg.state}${colorClass}`;
                el.style.flexGrow = Math.max(seg.qty || 1, 1);
                if (seg.code) el.dataset.code = seg.code;
                if (seg.parts && seg.parts.length > 1) {
                    // доли складов внутри одного ресурса — сплошным градиентом
                    el.style.background = segmentGradient(seg.parts);
                    // метка-подсказка рисует текст этим же градиентом (SVG)
                    el.dataset.parts = JSON.stringify(seg.parts);
                }
                line.appendChild(el);
            }
            bindBarHover(line);

            const priority = document.createElement('span');
            priority.className = `row-priority ${prio.cls}`;
            priority.title = `Приоритет: ${prio.label.toLowerCase()}`;
            priority.innerHTML = `<span class="prio-label">${prio.label}</span>`;

            row.append(id, line, priority);

            // действие в строке: только иконка, имя — во всплывающей подсказке
            if (request.status === 'reserved') {
                const cancel = document.createElement('button');
                cancel.type = 'button';
                cancel.className = 'row-cancel icon-only';
                cancel.title = 'Отменить резерв';
                cancel.setAttribute('aria-label', `Отменить резерв заявки ${request.id}`);
                cancel.innerHTML = icon('undo');
                cancel.addEventListener('click', (e) => {
                    e.stopPropagation();
                    onCardAction(request);
                });
                row.appendChild(cancel);
            } else if (request.status === 'cancelled') {
                const restore = document.createElement('button');
                restore.type = 'button';
                restore.className = 'row-cancel row-restore icon-only';
                restore.title = 'Восстановить резерв';
                restore.setAttribute('aria-label', `Восстановить резерв заявки ${request.id}`);
                restore.innerHTML = icon('undo');
                restore.addEventListener('click', (e) => {
                    e.stopPropagation();
                    onRestore(request);
                });
                row.appendChild(restore);
            } else if (request.can_boost) {
                // кнопка повышения доступна, когда смена приоритета изменит распределение
                const boost = document.createElement('button');
                boost.type = 'button';
                boost.className = 'row-cancel row-boost icon-only';
                boost.title = 'Повысить приоритет';
                boost.setAttribute('aria-label', `Повысить приоритет заявки ${request.id}`);
                boost.innerHTML = icon('up');
                boost.addEventListener('click', (e) => {
                    e.stopPropagation();
                    onBoost(request);
                });
                row.appendChild(boost);
            }

            row.addEventListener('click', (e) => {
                e.stopPropagation();
                openModal(request.id);
            });
            row.addEventListener('keydown', (e) => {
                // Enter/Space на вложенной кнопке не должны открывать карточку
                if (e.target !== row) return;
                if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    openModal(request.id);
                }
            });
            cardsContainer.appendChild(row);
        });
    }


    // клик по ресурсу: фильтр заявок; повторный клик в пределах двойного —
    // редактирование. Делегирование переживает перерисовку строки.
    let resourceClickTimer = null;
    let lastResourceClick = { code: null, at: 0 };

    // клики по строкам ресурсов обрабатываются в самих строках:
    // buildLegacyStockRow (односклад) и buildWarehouseRow (склады) —
    // делегированный обработчик на stockList удалён, чтобы старая форма
    // правки не появлялась поверх строчного редактора

    function toggleResourceFilter(code) {
        const index = state.resourceFilter.indexOf(code);
        if (index >= 0) state.resourceFilter.splice(index, 1);
        else state.resourceFilter.push(code);
        render();
    }

    // клик по ресурсу склада: фильтр, повторный клик — правка ресурса склада
    let warehouseClickTimer = null;
    let lastWarehouseClick = { warehouse: null, code: null, at: 0 };

    // обработка кликов по строкам ресурсов складов — в самих строках
    // (buildWarehouseRow): карточка основного склада живёт вне
    // warehouse-list, поэтому делегирование на контейнере не подходит

    // ожидающая заявка проходит фильтр по кодам (односклад), если ждёт
    // любой из выбранных кодов
    function requestMatchesResource(request) {
        if (!state.resourceFilter.length) return true;
        return state.resourceFilter.some((code) => {
            if (request.status === 'pending') {
                return (request.deficit || {})[code] > 0;
            }
            return Boolean(request.items && request.items[code] > 0);
        });
    }

    // свободно ресурса на конкретном складе (MAIN — основной)
    function warehouseFreeQty(warehouse, code) {
        if (warehouse === MAIN_WAREHOUSE) {
            return ((state.view || {}).free_stock || {})[code] ?? 0;
        }
        return (((state.view || {}).warehouse_free || {})[warehouse] || {})[code] ?? 0;
    }

    // множественный складской фильтр: заявка подходит, если совпадает
    // хотя бы один из выбранных фильтров (ресурс склада или весь склад)
    function requestMatchesWarehouse(request) {
        if (!state.whMode) return true;
        let hasFilter = false;
        for (const { warehouse, code } of state.whRows) {
            hasFilter = true;
            const from = (request.sources || {})[code] || {};
            if (from[warehouse]) return true;
            if (pendingCouldUseSource(request, warehouse, code)) return true;
        }
        for (const warehouse of state.whSelected) {
            hasFilter = true;
            for (const byLocation of Object.values(request.sources || {})) {
                if (byLocation && byLocation[warehouse]) return true;
            }
            if (pendingCouldUseWarehouse(request, warehouse)) return true;
        }
        return !hasFilter;
    }

    // ожидающая заявка проходит по складу, если хотя бы один её ресурс
    // реально можно получить с этого склада
    function pendingCouldUseWarehouse(request, warehouse) {
        if (request.status !== 'pending') return false;
        return Object.keys(request.items || {}).some((code) =>
            isWarehouseEnabled(warehouse)
            && warehouseFreeQty(warehouse, code) > 0
        );
    }

    function pendingCouldUseSource(request, warehouse, code) {
        if (request.status !== 'pending') return false;
        return Boolean(
            (request.items || {})[code] > 0
            && isWarehouseEnabled(warehouse)
            && warehouseFreeQty(warehouse, code) > 0
        );
    }


    // --- Редактирование ресурса через общую форму ---

    // текущая сортировка, отметка в меню, сегменты фильтра и счётчики
    function renderToolbarState() {
        sortCurrent.textContent = SORT_SHORT[state.sort];
        sortMenu.querySelectorAll('.dropdown-item').forEach((item) => {
            item.classList.toggle('active', item.dataset.sort === state.sort);
        });
        filterSeg.querySelectorAll('.seg-btn').forEach((btn) => {
            btn.classList.toggle('active', btn.dataset.view === state.filterView);
            btn.setAttribute('aria-pressed', String(btn.dataset.view === state.filterView));
        });
        const allRequests = (state.view && state.view.requests) || [];
        const requests = allRequests
            .filter(requestMatchesResource)
            .filter(requestMatchesWarehouse);
        const counts = { all: requests.length, reserved: 0, pending: 0, cancelled: 0 };
        for (const request of requests) {
            if (counts[request.status] !== undefined) counts[request.status] += 1;
        }
        for (const [status, el] of Object.entries(filterCounts)) {
            if (el) el.textContent = state.view ? counts[status] : '';
        }
    }

    // --- Межскладской режим: склады с цветами, приоритетом и «работает/нет» ---
    // Палитра складов: без красного/оранжевого (дефицит) и фиолетового
    // (основной склад)
    const WH_COLORS = ['wh-blue', 'wh-green', 'wh-amber', 'wh-cyan', 'wh-pink', 'wh-lime'];

    // цвет склада — по порядковому номеру имени в отсортированном списке:
    // разные склады получают разные цвета, палитра циклится после шести
    function warehouseColor(name) {
        const names = Object.keys((state.view || {}).warehouses || {}).sort();
        const index = names.indexOf(name);
        return WH_COLORS[(index < 0 ? 0 : index) % WH_COLORS.length];
    }

    function warehouseInfo(name) {
        if (name === MAIN_WAREHOUSE) {
            const view = state.view || {};
            return { stock: view.stock || {}, priority: 1, enabled: true };
        }
        return ((state.view || {}).warehouses || {})[name] || null;
    }

    function warehouseDisplayName(name) {
        return name === MAIN_WAREHOUSE ? 'Основной склад' : name;
    }

    function warehouseNames() {
        return Object.keys((state.view || {}).warehouses || {}).sort();
    }

    function isRowPicked(name, code) {
        return state.whRows.some((r) => r.warehouse === name && r.code === code);
    }

    function addRowPick(name, code) {
        if (!isRowPicked(name, code)) state.whRows.push({ warehouse: name, code });
    }

    function removeRowPick(name, code) {
        state.whRows = state.whRows.filter(
            (r) => !(r.warehouse === name && r.code === code)
        );
    }

    // выбрать код во всех складах, где он есть (как shift-клик по нему)
    function addCodeEverywhere(code) {
        for (const w of [MAIN_WAREHOUSE, ...warehouseNames()]) {
            const info = warehouseInfo(w);
            if (info && code in (info.stock || {})) addRowPick(w, code);
        }
    }

    // снять код со всех складов
    function removeCodeEverywhere(code) {
        state.whRows = state.whRows.filter((r) => r.code !== code);
    }

    // «склад работает»: остановленные нельзя выбирать целью фильтрации
    function isWarehouseEnabled(name) {
        const info = warehouseInfo(name);
        return !info || info.enabled !== false;
    }

    // Свободно кода материала с учётом других складов (когда режим включён);
    // «не работающие» склады не считаются доступными
    function totalFree(code) {
        const view = state.view || {};
        let free = (view.free_stock || {})[code] ?? 0;
        if (state.whMode) {
            for (const [name, pool] of Object.entries(view.warehouse_free || {})) {
                const info = (view.warehouses || {})[name];
                if (info && info.enabled === false) continue;
                free += pool[code] ?? 0;
            }
        }
        return free;
    }

    function whErrorMessage(view) {
        return showServerError(view);
    }

    async function setWarehousePriority(name, priority) {
        if (!Number.isInteger(priority) || priority < 1) {
            showStatus('Приоритет склада — целое число от 1 (1 — доставить проще всего).', 'info', true);
            render();
            return;
        }
        const view = await api(API.edit, { action: 'set_warehouse', warehouse: name, priority });
        if (view && view.error) {
            await whErrorMessage(view);
            return;
        }
        await applyView(view);
    }

    async function toggleWarehouseEnabled(name, enabled) {
        const view = await api(API.edit, { action: 'set_warehouse', warehouse: name, enabled });
        if (view && view.error) {
            await whErrorMessage(view);
            return;
        }
        // остановленный склад не может оставаться целью фильтрации
        if (!enabled) {
            state.whSelected = state.whSelected.filter((w) => w !== name);
            state.whRows = state.whRows.filter((r) => r.warehouse !== name);
        }
        await applyView(view);
    }

    // тумблер «С других складов»: сервер пересчитывает распределение,
    // свободные остатки и дефициты по новому режиму; ответ также несёт
    // свежий warehouse_mode, transfers и sources
    async function setWarehouseMode(enabled) {
        const view = await api(API.edit, { action: 'set_warehouse_mode', enabled });
        if (view && view.error) {
            await whErrorMessage(view);
            return;
        }
        await applyView(view);
    }

    // возвращает true, если склад удалён; false — при ошибке, когда
    // редактор остаётся открытым и должен остаться рабочим
    async function deleteWarehouse(name) {
        const view = await api(API.edit, { action: 'delete_warehouse', warehouse: name });
        if (view && view.error) {
            await whErrorMessage(view);
            return false;
        }
        state.whSelected = state.whSelected.filter((w) => w !== name);
        state.whRows = state.whRows.filter((r) => r.warehouse !== name);
        state.whEditWarehouse = null;
        await applyView(view, `Склад ${name} удалён.`);
        return true;
    }

    // возвращает true, когда правка завершена (успех или выход без
    // изменений); false — при ошибке, когда редактор остаётся открытым
    async function renameWarehouse(name, newName) {
        const target = newName.trim();
        if (!target || target === name) {
            // без изменений — просто выйти из режима правки
            state.whEditWarehouse = null;
            render();
            return true;
        }
        const view = await api(API.edit, {
            action: 'rename_warehouse',
            warehouse: name,
            new_name: target,
        });
        if (view && view.error) {
            await whErrorMessage(view);
            return false;
        }
        // фильтр продолжает работать по новому имени склада
        state.whSelected = state.whSelected.map(
            (w) => (w === name ? target : w));
        state.whRows = state.whRows.map(
            (r) => (r.warehouse === name ? { warehouse: target, code: r.code } : r));
        state.whEditWarehouse = null;
        await applyView(view);
        return true;
    }

    async function submitWarehouseStock(warehouse, codeInput, qtyInput, existingCode) {
        const code = codeInput.value.trim();
        const qty = Number(qtyInput.value.trim());
        let valid = true;
        if (!code) { codeInput.classList.add('invalid'); valid = false; }
        if (!/^\d+$/.test(qtyInput.value.trim())) { qtyInput.classList.add('invalid'); valid = false; }
        if (!valid) return;

        let view;
        if (warehouse === MAIN_WAREHOUSE) {
            // основной склад: общие действия набора
            const payload = existingCode
                ? { action: 'set_stock', code: existingCode, qty }
                : { action: 'add_stock', code, qty };
            if (existingCode && code !== existingCode) payload.new_code = code;
            view = await api(API.edit, payload);
        } else {
            const payload = { warehouse, code: existingCode || code, qty };
            if (existingCode && code !== existingCode) payload.new_code = code;
            view = await api(API.edit, {
                action: existingCode ? 'set_warehouse_stock' : 'add_warehouse_stock',
                ...payload,
            });
        }
        if (view && view.error) {
            await whErrorMessage(view);
            return;
        }
        state.whForm = null;
        state.whEdit = null;
        await applyView(view);
    }

    async function submitNewWarehouse(nameInput) {
        const name = nameInput.value.trim();
        if (!name) {
            nameInput.classList.add('invalid');
            return;
        }
        const view = await api(API.edit, { action: 'add_warehouse', warehouse: name });
        if (view && view.error) {
            await whErrorMessage(view);
            return;
        }
        state.whNewForm = false;
        await applyView(view);
    }

    // строка ресурса основного склада в односкладовом режиме:
    // клик — фильтр заявок по ресурсу, двойной клик — правка в строке
    function buildLegacyStockRow(card, code, qty, free) {
        const editing = state.whEdit && state.whEdit.warehouse === MAIN_WAREHOUSE
            && state.whEdit.code === code;
        if (editing) {
            buildRowEditor(card, MAIN_WAREHOUSE, code, qty);
            return;
        }
        const row = document.createElement('div');
        row.className = 'wh-row';
        row.dataset.code = code;
        row.classList.toggle('zero', free === 0);
        row.classList.toggle('filtered', state.resourceFilter.includes(code));
        row.title = `${code}: свободно ${free} из ${qty} — клик: фильтр заявок, двойной клик: изменить`;
        const codeEl = document.createElement('span');
        codeEl.className = 'wh-code';
        codeEl.textContent = code;
        const qtyEl = document.createElement('span');
        qtyEl.className = 'wh-qty';
        qtyEl.textContent = `${free} / ${qty}`;
        row.append(codeEl, qtyEl);
        row.addEventListener('click', (e) => {
            e.stopPropagation();
            const now = Date.now();
            clearTimeout(resourceClickTimer);
            if (lastResourceClick.code === code && now - lastResourceClick.at < 400) {
                resourceClickTimer = null;
                lastResourceClick = { code: null, at: 0 };
                // двойной клик: правка ресурса прямо в строке
                state.whEdit = { warehouse: MAIN_WAREHOUSE, code };
                state.whForm = null;
                render();
                return;
            }
            lastResourceClick = { code, at: now };
            resourceClickTimer = setTimeout(() => {
                resourceClickTimer = null;
                toggleResourceFilter(code);
            }, 260);
        });
        card.appendChild(row);
    }

    // строка ресурса склада: клик — «только этот ресурс из этого склада»,
    // двойной клик — правка прямо в строке
    function buildWarehouseRow(card, name, code, qty, free) {
        // односкладовой режим: поведение основного списка ресурсов
        if (!state.whMode) {
            buildLegacyStockRow(card, code, qty, free);
            return;
        }
        const editing = state.whEdit && state.whEdit.warehouse === name
            && state.whEdit.code === code;
        if (editing) {
            buildRowEditor(card, name, code, qty);
            return;
        }
        const row = document.createElement('div');
        row.className = 'wh-row';
        row.dataset.code = code;
        row.dataset.warehouse = name;
        row.classList.toggle('zero', free === 0);
        const isPicked = isRowPicked(name, code);
        row.classList.toggle('selected', Boolean(isPicked));
        row.title = `${code}: свободно ${free} из ${qty} на складе ${warehouseDisplayName(name)} — клик: только этот ресурс, двойной клик: изменить`;
        const codeEl = document.createElement('span');
        codeEl.className = 'wh-code';
        codeEl.textContent = code;
        const qtyEl = document.createElement('span');
        qtyEl.className = 'wh-qty';
        qtyEl.textContent = `${free} / ${qty}`;
        row.append(codeEl, qtyEl);
        // обработчики прямо на строке: карточка основного склада живёт
        // вне warehouse-list, делегирование её не достаёт
        row.addEventListener('click', (e) => {
            e.stopPropagation();
            const now = Date.now();
            clearTimeout(warehouseClickTimer);
            if (lastWarehouseClick.warehouse === name
                && lastWarehouseClick.code === code
                && now - lastWarehouseClick.at < 400) {
                warehouseClickTimer = null;
                lastWarehouseClick = { warehouse: null, code: null, at: 0 };
                // двойной клик: правка ресурса прямо в строке
                e.preventDefault();
                state.whEdit = { warehouse: name, code };
                state.whForm = null;
                render();
                return;
            }
            lastWarehouseClick = { warehouse: name, code, at: now };
            warehouseClickTimer = setTimeout(() => {
                warehouseClickTimer = null;
                // остановленный склад не выбирается целью фильтрации,
                // правка ресурса двойным кликом при этом работает
                if (!isWarehouseEnabled(name)) return;
                const picked = isRowPicked(name, code);
                if (e.shiftKey) {
                    // shift: ресурс выбирается или снимается во всех складах,
                    // где он есть (включая основной)
                    if (picked) removeCodeEverywhere(code);
                    else addCodeEverywhere(code);
                } else if (picked) {
                    removeRowPick(name, code);
                } else {
                    addRowPick(name, code);
                }
                render();
            }, 260);
        });
        card.appendChild(row);
    }

    // правка ресурса прямо в строке: код, количество, подтверждение
    // правка ресурса прямо в строке: код, количество, ведро удаления.
    // применение — Enter или потеря фокуса; ведро удаляет ресурс
    // (у побочных складов сток сводится к нулю, у основного —
    // ресурс удаляется из набора целиком)
    function buildRowEditor(card, name, code, qty) {
        const row = document.createElement('div');
        row.className = 'wh-row wh-editing';
        const codeInput = document.createElement('input');
        codeInput.type = 'text';
        codeInput.value = code;
        codeInput.setAttribute('aria-label', `Код ресурса на складе ${warehouseDisplayName(name)}`);
        const qtyInput = document.createElement('input');
        qtyInput.type = 'text';
        qtyInput.inputMode = 'numeric';
        qtyInput.value = qty;
        qtyInput.title = '0 — удалить ресурс со склада';
        qtyInput.setAttribute('aria-label', `Количество ${code} на складе ${warehouseDisplayName(name)}`);
        let closed = false;
        const applyEdit = async () => {
            if (closed) return;
            closed = true;
            const ok = await submitWarehouseStock(name, codeInput, qtyInput, code);
            // ошибка валидации или сервера редактор не закрывает:
            // Enter, Escape, ведро и клик мимо продолжают работать
            if (!ok) closed = false;
        };
        const trash = document.createElement('button');
        trash.type = 'button';
        trash.className = 'wh-del-btn';
        trash.title = `Удалить ресурс ${code} со склада ${warehouseDisplayName(name)}`;
        trash.setAttribute('aria-label', trash.title);
        trash.innerHTML = icon('trash');
        trash.addEventListener('click', async (e) => {
            e.stopPropagation();
            if (closed) return;
            closed = true;
            let view;
            if (name === MAIN_WAREHOUSE) {
                view = await api(API.edit, { action: 'delete_stock', code });
            } else {
                view = await api(API.edit, {
                    action: 'set_warehouse_stock',
                    warehouse: name,
                    code,
                    qty: 0,
                });
            }
            if (view && view.error) {
                await whErrorMessage(view);
                // редактор остаётся открытым и живым: можно повторить
                closed = false;
                return;
            }
            state.whEdit = null;
            await applyView(view);
        });
        [codeInput, qtyInput].forEach((input) => {
            input.addEventListener('click', (e) => e.stopPropagation());
            input.addEventListener('input', () => input.classList.remove('invalid'));
            input.addEventListener('keydown', (e) => {
                if (e.key === 'Enter') {
                    e.preventDefault();
                    applyEdit();
                }
                if (e.key === 'Escape') {
                    e.preventDefault();
                    if (closed) return;
                    closed = true;
                    state.whEdit = null;
                    render();
                }
            });
            // потеря фокуса применяет правку; фокус перескочил на соседнее
            // поле или на ведро — уходом не считается (ведро удаляет само,
            // соседнее поле применит правку своим blur)
            input.addEventListener('blur', () => {
                setTimeout(() => {
                    if (closed) return;
                    const el = document.activeElement;
                    if (el === codeInput || el === qtyInput || el === trash) return;
                    applyEdit();
                }, 0);
            });
        });
        row.append(codeInput, qtyInput, trash);
        card.appendChild(row);
        codeInput.focus();
        codeInput.setSelectionRange(codeInput.value.length, codeInput.value.length);
        // жест двойного клика может снять фокус после mouseup —
        // вернуть курсор в поле, когда все события обработаны
        setTimeout(() => codeInput.focus(), 0);
    }

    // форма «＋ Ресурс» внутри выбранной карточки склада.
    // переключение фокуса за пределы формы применяет её при заполненных
    // полях (код и количество) и отменяет при недостаточных
    function appendAddForm(card, warehouse) {
        const form = document.createElement('div');
        form.className = 'wh-form';
        const codeInput = document.createElement('input');
        codeInput.type = 'text';
        codeInput.placeholder = 'Код';
        codeInput.setAttribute('aria-label', `Код нового ресурса на складе ${warehouseDisplayName(warehouse)}`);
        const qtyInput = document.createElement('input');
        qtyInput.type = 'text';
        qtyInput.inputMode = 'numeric';
        qtyInput.placeholder = 'Кол-во';
        qtyInput.setAttribute('aria-label', `Количество нового ресурса на складе ${warehouseDisplayName(warehouse)}`);
        let closed = false;
        const finish = () => {
            if (closed) return;
            closed = true;
            state.whForm = null;
            render();
        };
        const submitOrFinish = async () => {
            if (closed) return;
            const code = codeInput.value.trim();
            const qty = qtyInput.value.trim();
            // достаточно полей — применяем; иначе отмена без изменений
            if (!code || !/^\d+$/.test(qty)) { finish(); return; }
            closed = true;
            const ok = await submitWarehouseStock(warehouse, codeInput, qtyInput, null);
            // ошибка сервера (например, занятый код) оставляет форму живой
            if (!ok) closed = false;
        };
        [codeInput, qtyInput].forEach((input) => {
            input.addEventListener('click', (e) => e.stopPropagation());
            input.addEventListener('input', () => input.classList.remove('invalid'));
            input.addEventListener('keydown', (e) => {
                if (e.key === 'Enter') {
                    e.preventDefault();
                    submitOrFinish();
                }
                if (e.key === 'Escape') {
                    e.preventDefault();
                    finish();
                }
            });
            input.addEventListener('blur', () => {
                setTimeout(() => {
                    if (closed) return;
                    // фокус перескочил на соседнее поле — не считаем уходом
                    if (document.activeElement === codeInput
                        || document.activeElement === qtyInput) return;
                    submitOrFinish();
                }, 0);
            });
        });
        form.addEventListener('mousedown', (e) => e.stopPropagation());
        form.append(codeInput, qtyInput);
        card.appendChild(form);
        codeInput.focus();
    }

    function appendWarehouseCard(listEl, name) {
        const info = warehouseInfo(name) || { stock: {}, priority: 1, enabled: true };
        const displayName = warehouseDisplayName(name);
        const free = name === MAIN_WAREHOUSE
            ? ((state.view || {}).free_stock || {})
            : (((state.view || {}).warehouse_free || {})[name] || {});

        const card = document.createElement('div');
        const colorClass = name === MAIN_WAREHOUSE ? '' : warehouseColor(name);
        card.className = `wh-card${colorClass ? ` ${colorClass}` : ''}`
            + `${name === MAIN_WAREHOUSE ? ' main' : ''}`
            + `${info.enabled === false ? ' off' : ''}`
            + (state.whPickStock ? ' selectable' : '');
        card.dataset.warehouse = name;

        // шапка: цвет-чип, имя, приоритет доставки, переключатель «работает»;
        // в режиме правки склада — имя, ведро удаления
        const head = document.createElement('div');
        head.className = 'wh-card-head';
        const chip = document.createElement('span');
        chip.className = `wh-chip${name === MAIN_WAREHOUSE ? ' main' : ''}`;
        chip.setAttribute('aria-hidden', 'true');
        const editingWarehouse = state.whEditWarehouse === name;
        if (editingWarehouse) {
            card.classList.add('renaming');
            const nameInput = document.createElement('input');
            nameInput.type = 'text';
            nameInput.className = 'wh-name-input';
            nameInput.value = displayName;
            nameInput.setAttribute('aria-label', `Новое имя склада ${displayName}`);
            // применение: Enter или потеря фокуса; ведро удаляет склад
            // без переименования
            let closed = false;
            const applyRename = async () => {
                if (closed) return;
                closed = true;
                const ok = await renameWarehouse(name, nameInput.value);
                // ошибка (например, имя занято) не закрывает редактор:
                // можно исправить имя и повторить, Escape и ведро работают
                if (!ok) closed = false;
            };
            const trash = document.createElement('button');
            trash.type = 'button';
            trash.className = 'wh-del-btn';
            trash.title = `Удалить склад ${displayName}`;
            trash.setAttribute('aria-label', `Удалить склад ${displayName}`);
            trash.innerHTML = icon('trash');
            trash.addEventListener('click', async (e) => {
                e.stopPropagation();
                if (closed) return;
                closed = true;
                const ok = await deleteWarehouse(name);
                if (!ok) closed = false;
            });
            nameInput.addEventListener('click', (e) => e.stopPropagation());
            nameInput.addEventListener('input', () => nameInput.classList.remove('invalid'));
            nameInput.addEventListener('keydown', (e) => {
                if (e.key === 'Enter') {
                    e.preventDefault();
                    applyRename();
                }
                if (e.key === 'Escape') {
                    e.preventDefault();
                    if (closed) return;
                    closed = true;
                    state.whEditWarehouse = null;
                    render();
                }
            });
            nameInput.addEventListener('blur', () => {
                // клик по ведру удаляет склад, а не применяет переименование
                setTimeout(() => {
                    if (!closed && document.activeElement !== trash) applyRename();
                }, 0);
            });
            head.append(chip, nameInput, trash);
            card.appendChild(head);
            listEl.appendChild(card);
            nameInput.focus();
            nameInput.select();
            return;
        }
        const title = document.createElement('span');
        title.className = 'wh-name';
        title.textContent = displayName;
        title.title = `Склад ${displayName}: клик — показать заявки с его ресурсами`;
        const prio = document.createElement('input');
        prio.type = 'number';
        prio.className = 'wh-prio';
        prio.min = '1';
        prio.step = '1';
        prio.value = info.priority ?? 1;
        prio.title = 'Приоритет доставки: 1 — проще всего, добор начинается с него';
        prio.setAttribute('aria-label', `Приоритет склада ${displayName}`);
        prio.addEventListener('click', (e) => e.stopPropagation());
        prio.addEventListener('change', () => {
            setWarehousePriority(name, Number(prio.value));
        });
        const enabledLabel = document.createElement('label');
        enabledLabel.className = 'wh-enabled';
        enabledLabel.title = info.enabled === false
            ? 'Склад не работает: сток недоступен новым резервам'
            : 'Склад работает';
        const enabledInput = document.createElement('input');
        enabledInput.type = 'checkbox';
        enabledInput.checked = info.enabled !== false;
        enabledInput.setAttribute('aria-label', `Склад ${displayName} работает`);
        enabledInput.addEventListener('click', (e) => e.stopPropagation());
        enabledInput.addEventListener('change', () => {
            toggleWarehouseEnabled(name, enabledInput.checked);
        });
        const enabledSwitch = document.createElement('span');
        enabledSwitch.className = 'wh-mini-switch';
        enabledLabel.append(enabledInput, enabledSwitch);
        if (name === MAIN_WAREHOUSE) {
            head.append(chip, title);
        } else {
            head.append(chip, title, prio, enabledLabel);
        }
        card.appendChild(head);

        // двойной клик по шапке: правка имени и удаление склада
        if (name !== MAIN_WAREHOUSE) {
            head.addEventListener('dblclick', (e) => {
                e.stopPropagation();
                e.preventDefault();
                if (state.whPickStock) return;
                state.whEditWarehouse = name;
                state.whForm = null;
                state.whEdit = null;
                render();
            });
        }

        // клик по складу: выбор для нового ресурса или фильтр его заявок
        const select = (shiftKey) => {
            if (state.whPickStock) {
                chooseStockWarehouse(name);
                return;
            }
            // в односкладовом режиме карточка — просто список ресурсов
            if (!state.whMode) return;
            // остановленный склад не становится целью фильтрации
            if (!isWarehouseEnabled(name)) return;
            const codes = Object.keys(info.stock || {});
            if (!codes.length) return;
            // клик по складу выделяет все его ресурсы; если они уже
            // выделены — снимает выделение
            const allPicked = codes.every((code) => isRowPicked(name, code));
            for (const code of codes) {
                const picked = isRowPicked(name, code);
                if (shiftKey) {
                    // shift: как shift-клик по каждому ресурсу отдельно —
                    // код выбирается или снимается во всех складах
                    if (picked) removeCodeEverywhere(code);
                    else addCodeEverywhere(code);
                } else if (allPicked) {
                    removeRowPick(name, code);
                } else {
                    addRowPick(name, code);
                }
            }
            render();
        };
        card.addEventListener('click', (e) => {
            if (e.target.closest('.wh-row, .wh-form, .wh-prio, .wh-enabled')) return;
            select(e.shiftKey);
        });

        // ресурсы склада
        const entries = Object.entries(info.stock || {});
        if (!entries.length) {
            const empty = document.createElement('div');
            empty.className = 'wh-empty';
            empty.textContent = 'Пусто — добавьте ресурс';
            card.appendChild(empty);
        }
        for (const [code, qty] of entries) {
            buildWarehouseRow(card, name, code, qty, free[code] ?? 0);
        }

        // форма добавления ресурса — снизу карточки, после строк
        if (state.whForm === name) {
            appendAddForm(card, name);
        }

        listEl.appendChild(card);
    }

    function renderWarehouses() {
        const view = state.view || {};
        const warehouses = view.warehouses || {};
        const names = Object.keys(warehouses).sort();
        // тумблер виден и доступен всегда: без складов в файле он просто
        // выключен, а включить можно, чтобы добавить склады через «＋ Склад»
        whBlock.classList.remove('hidden');
        whToggle.checked = state.whMode;
        whToggle.disabled = false;
        whPanels.classList.toggle('hidden', !state.whMode);
        // в межскладском режиме обычный список ресурсов не нужен:
        // основной склад — карточка над тумблером (рисует render),
        // «＋ Ресурс» выбирает склад-получатель,
        // «＋ Склад» живёт в шапке рядом с «＋ Ресурс» и «＋ Заявка»
        addStockBtn.classList.toggle('active', state.whMode && state.whPickStock);
        whNewBtn.classList.toggle('hidden', !state.whMode);
        if (!state.whMode) {
            state.whSelected = [];
            state.whRows = [];
            state.whNewForm = false;
            state.whEditWarehouse = null;
            state.whPickStock = false;
            // формы/правка основного склада работают и в односкладовом режиме
            if (state.whForm && state.whForm !== MAIN_WAREHOUSE) state.whForm = null;
            if (state.whEdit && state.whEdit.warehouse !== MAIN_WAREHOUSE) {
                state.whEdit = null;
            }
        }
        warehouseList.innerHTML = '';
        if (!state.whMode) {
            return;
        }

        // форма создания склада — над карточками других складов
        if (state.whNewForm) {
            const form = document.createElement('div');
            form.className = 'wh-form wh-new-form';
            const nameInput = document.createElement('input');
            nameInput.type = 'text';
            nameInput.placeholder = 'Имя склада';
            nameInput.setAttribute('aria-label', 'Имя нового склада');
            nameInput.addEventListener('keydown', (e) => {
                if (e.key === 'Enter') {
                    e.preventDefault();
                    submitNewWarehouse(nameInput);
                }
                if (e.key === 'Escape') {
                    e.preventDefault();
                    state.whNewForm = false;
                    render();
                }
            });
            const submit = document.createElement('button');
            submit.type = 'button';
            submit.className = 'btn btn-accent';
            submit.innerHTML = `${icon('check')} OK`;
            submit.addEventListener('click', () => submitNewWarehouse(nameInput));
            form.append(nameInput, submit);
            warehouseList.appendChild(form);
            nameInput.focus();
        }

        // складов в наборе ещё нет — подсказываем, откуда их добавить
        if (!names.length) {
            const empty = document.createElement('div');
            empty.className = 'wh-empty';
            empty.textContent = 'Складов ещё нет — добавьте через «＋ Склад»';
            warehouseList.appendChild(empty);
        }

        // основной склад рисуется в stockList; здесь — другие склады
        for (const name of names) {
            appendWarehouseCard(warehouseList, name);
        }

        // план перевозок: что и откуда везти на основной склад
        renderTransfers();
    }

    // панель «План перевозок»: диспетчер видит, какие склады и какие
    // ресурсы поставляют на основной склад (transfers из ответа сервера)
    function renderTransfers() {
        const transfers = (state.whMode && (state.view || {}).transfers) || [];
        whTransfers.classList.toggle('hidden', !transfers.length);
        whTransfers.innerHTML = '';
        if (!transfers.length) return;
        const title = document.createElement('div');
        title.className = 'wh-transfers-title';
        title.textContent = 'План перевозок на основной склад';
        whTransfers.appendChild(title);
        let totalQty = 0;
        for (const transfer of transfers) {
            const entries = Object.entries(transfer.items || {});
            const qty = entries.reduce((sum, [, n]) => sum + n, 0);
            totalQty += qty;
            const rowEl = document.createElement('div');
            rowEl.className = 'wh-transfer';
            const chip = document.createElement('span');
            chip.className = `wh-chip ${warehouseColor(transfer.from)}`;
            chip.setAttribute('aria-hidden', 'true');
            const route = document.createElement('span');
            route.className = 'wh-transfer-route';
            route.textContent = warehouseDisplayName(transfer.from);
            const items = document.createElement('span');
            items.className = 'wh-transfer-items';
            items.textContent = entries.map(([code, n]) => `${code} ×${n}`).join(', ');
            rowEl.title = `${warehouseDisplayName(transfer.from)} → основной склад: `
                + items.textContent;
            rowEl.append(chip, route, items);
            whTransfers.appendChild(rowEl);
        }
        const total = document.createElement('div');
        total.className = 'wh-transfer-total';
        const grandTotal = (state.view || {}).transfer_cost_total ?? totalQty;
        total.textContent = `Всего к перевозке: ${grandTotal} ед.`;
        whTransfers.appendChild(total);
    }

    // выбор склада-получателя для нового ресурса: форма откроется в карточке
    function chooseStockWarehouse(key) {
        state.whPickStock = false;
        state.whForm = key;
        state.whEdit = null;
        render();
    }

    // мёртвые коды в фильтре ресурсов: если ресурс удалён со всех
    // показанных складов, его строка больше не существует — снять фильтр
    // кликом нечем, а «Показать все» не появляется (заявки с этим кодом
    // в items продолжают проходить). Такой код вылетает из фильтра сам.
    function sanitizeResourceFilter() {
        const view = state.view;
        if (!view) return;
        const pools = [view.stock || {}];
        if (state.whMode) {
            for (const info of Object.values(view.warehouses || {})) {
                pools.push(info.stock || {});
            }
        }
        state.resourceFilter = state.resourceFilter.filter((code) =>
            pools.some((pool) => pool[code] !== undefined));
    }

    // Перерисовка по последнему ответу сервера: распределение уже выполнено на бэкенде.
    function render() {
        sanitizeResourceFilter();
        const view = state.view;
        renderRows(view ? view.requests : []);
        renderWarehouses();
        // основной склад — карточка над тумблером «С других складов»,
        // ниже — карточки других складов (если режим включён)
        stockList.innerHTML = '';
        appendWarehouseCard(stockList, MAIN_WAREHOUSE);
        renderToolbarState();
    }

    // --- Статус позиции в карточке заявки ---
    function itemStatusCell(request, code, qty) {
        if (request.status === 'cancelled') {
            return '<span class="tt-cancelled">резерв отменён</span>';
        }
        if (request.status === 'reserved') {
            // материалы уже выданы в резерв — свободный остаток тут ни при чём
            return '<span class="tt-ok">хватает</span>';
        }
        const free = totalFree(code);
        const short = Math.max(0, qty - free);
        return short > 0
            ? `<span class="tt-short">не хватает ${short}</span>`
            : '<span class="tt-ok">хватает</span>';
    }

    // --- Наведение на сектор полосы: увеличение и название ресурса под курсором ---
    function placeHoverLabel(e) {
        const pad = 10;
        let left = e.clientX + pad;
        let top = e.clientY + 14;
        const rect = hoverLabel.getBoundingClientRect();
        if (left + rect.width > window.innerWidth - 8) left = e.clientX - rect.width - pad;
        if (top + rect.height > window.innerHeight - 8) top = e.clientY - rect.height - pad;
        hoverLabel.style.left = `${left}px`;
        hoverLabel.style.top = `${top}px`;
    }

    // скрытый «двойник» для замера ширины текста метки тем же шрифтом
    const inputMeasure = document.createElement('span');
    inputMeasure.style.cssText =
        'position:absolute;left:-9999px;visibility:hidden;white-space:pre;font-size:13px;';
    document.body.appendChild(inputMeasure);

    function showHoverLabel(seg, e) {
        const code = seg.dataset.code;
        if (!code) return;
        hoverLabel.textContent = '';
        const parts = seg.dataset.parts ? JSON.parse(seg.dataset.parts) : null;
        if (parts && parts.length > 1) {
            // совмещённый ресурс: текст-«окно» в палитру складов —
            // SVG-текст с градиентной заливкой в тех же пропорциях
            hoverLabel.appendChild(buildGradientText(code, parts));
        } else {
            hoverLabel.textContent = code;
            hoverLabel.style.color = getComputedStyle(seg).backgroundColor;
        }
        hoverLabel.setAttribute('aria-hidden', 'false');
        hoverLabel.style.display = 'block';
        placeHoverLabel(e);
    }

    // SVG-текст с горизонтальным градиентом, собранным из долей складов:
    // буквы — прозрачное окно в палитру, работает во всех браузерах
    function buildGradientText(code, parts) {
        const svgNs = 'http://www.w3.org/2000/svg';
        // замер под шрифт метки (13px, полужирный)
        inputMeasure.style.fontWeight = '600';
        inputMeasure.textContent = code;
        const width = Math.ceil(inputMeasure.getBoundingClientRect().width) + 2;
        inputMeasure.style.fontWeight = '';
        const height = 16;
        const uid = `hover-grad-${Math.floor(Math.random() * 1e9)}`;

        const svg = document.createElementNS(svgNs, 'svg');
        svg.setAttribute('width', String(width));
        svg.setAttribute('height', String(height));
        svg.style.display = 'block';

        const defs = document.createElementNS(svgNs, 'defs');
        const linear = document.createElementNS(svgNs, 'linearGradient');
        linear.setAttribute('id', uid);
        linear.setAttribute('x1', '0');
        linear.setAttribute('y1', '0');
        linear.setAttribute('x2', '1');
        linear.setAttribute('y2', '0');
        const total = parts.reduce((sum, [, qty]) => sum + qty, 0) || 1;
        let passed = 0;
        for (const [location, qty] of parts) {
            const from = passed / total;
            passed += qty;
            const to = passed / total;
            const stopFrom = document.createElementNS(svgNs, 'stop');
            stopFrom.setAttribute('offset', from.toFixed(4));
            stopFrom.setAttribute('stop-color', sourceColor(location));
            linear.appendChild(stopFrom);
            const stopTo = document.createElementNS(svgNs, 'stop');
            stopTo.setAttribute('offset', to.toFixed(4));
            stopTo.setAttribute('stop-color', sourceColor(location));
            linear.appendChild(stopTo);
        }
        defs.appendChild(linear);
        svg.appendChild(defs);

        const text = document.createElementNS(svgNs, 'text');
        text.setAttribute('x', '0');
        text.setAttribute('y', String(height - 3));
        text.setAttribute('font-size', '13');
        text.setAttribute('font-weight', '600');
        text.setAttribute('fill', `url(#${uid})`);
        text.textContent = code;
        svg.appendChild(text);
        return svg;
    }

    function hideHoverLabel() {
        hoverLabel.style.display = 'none';
        hoverLabel.setAttribute('aria-hidden', 'true');
    }

    function bindBarHover(line) {
        line.querySelectorAll('.seg').forEach((seg) => {
            seg.addEventListener('mouseenter', (e) => {
                if (!seg.dataset.code) return;
                seg.classList.add('is-active');
                showHoverLabel(seg, e);
            });
            seg.addEventListener('mousemove', placeHoverLabel);
            seg.addEventListener('mouseleave', () => {
                seg.classList.remove('is-active');
                hideHoverLabel();
            });
        });
    }

    // --- Карточка заявки: открытие по клику, правка и все действия ---
    const modal = document.getElementById('request-modal');
    const modalTitle = document.getElementById('modal-title');
    const modalStatus = document.getElementById('modal-status');
    const modalBody = document.getElementById('modal-body');
    const modalActions = document.getElementById('modal-actions');
    let modalId = null;
    let modalDraft = null; // {priority, items: Map}

    function modalRequest() {
        return ((state.view && state.view.requests) || []).find((r) => r.id === modalId) || null;
    }

    function openModal(id) {
        const request = ((state.view && state.view.requests) || []).find((r) => r.id === id);
        if (!request) return;
        modalId = id;
        modalDraft = {
            id: request.id,
            priority: request.priority,
            items: new Map(Object.entries(request.items)),
        };
        hideHoverLabel();
        modal.classList.remove('hidden');
        renderModal();
    }

    function closeModal() {
        modalId = null;
        modalDraft = null;
        modal.classList.add('hidden');
    }

    // после серверных действий карточка показывает свежее состояние заявки
    function syncModal() {
        if (!modalId) return;
        const request = modalRequest();
        if (!request) {
            closeModal();
            return;
        }
        modalDraft = {
            id: request.id,
            priority: request.priority,
            items: new Map(Object.entries(request.items)),
        };
        renderModal();
    }

    function renderModal() {
        const request = modalRequest();
        if (!request || !modalDraft) {
            closeModal();
            return;
        }
        modalTitle.textContent = modalDraft.id || request.id;
        modalStatus.textContent = STATUS_LABELS[request.status];
        modalStatus.className = `modal-status status-${request.status}`;
        modalBody.innerHTML = '';

        const idRow = document.createElement('div');
        idRow.className = 'modal-prio';
        const idLabel = document.createElement('span');
        idLabel.className = 'field-label';
        idLabel.textContent = 'ID';
        const idInput = document.createElement('input');
        idInput.type = 'text';
        idInput.className = 'modal-id';
        idInput.value = modalDraft.id;
        idInput.autocomplete = 'off';
        idInput.setAttribute('aria-label', `ID заявки ${request.id}`);
        idInput.addEventListener('input', () => {
            modalDraft.id = idInput.value;
            modalTitle.textContent = idInput.value.trim() || request.id;
            idInput.classList.remove('invalid');
        });
        idRow.append(idLabel, idInput);
        modalBody.appendChild(idRow);

        const prioRow = document.createElement('div');
        prioRow.className = 'modal-prio';
        const prioLabel = document.createElement('span');
        prioLabel.className = 'field-label';
        prioLabel.textContent = 'Приоритет';
        const prioInput = document.createElement('input');
        prioInput.type = 'number';
        prioInput.min = '1';
        prioInput.step = '1';
        prioInput.className = 'modal-priority';
        prioInput.value = modalDraft.priority;
        prioInput.title = '1 — высокий, 2 — средний, 3 — низкий, 4 и выше — очень низкий';
        prioInput.setAttribute('aria-label', `Приоритет заявки ${request.id}`);
        prioInput.addEventListener('input', () => {
            modalDraft.priority = Number(prioInput.value);
            prioInput.classList.remove('invalid');
        });
        prioRow.append(prioLabel, prioInput);
        modalBody.appendChild(prioRow);

        const table = document.createElement('table');
        table.className = 'tt-table modal-table';
        table.innerHTML = `
            <thead>
                <tr><th>Ресурс</th><th>Нужно</th><th>Свободно</th><th>Статус</th><th></th></tr>
            </thead>`;
        const tbody = document.createElement('tbody');
        for (const [code, qty] of modalDraft.items) {
            const tr = document.createElement('tr');
            const tdCode = document.createElement('td');
            tdCode.textContent = code;
            const tdQty = document.createElement('td');
            const qtyInput = document.createElement('input');
            qtyInput.type = 'number';
            qtyInput.min = '1';
            qtyInput.step = '1';
            qtyInput.value = qty;
            qtyInput.dataset.code = code;
            qtyInput.setAttribute('aria-label', `Количество ${code} в заявке ${request.id}`);
            const tdFree = document.createElement('td');
            // в межскладском режиме «свободно» — с учётом других складов
            tdFree.textContent = totalFree(code);
            if (state.whMode) {
                tdFree.title = 'Основной склад + другие склады набора';
            }
            const tdStatus = document.createElement('td');
            const updateStatus = () => {
                tdStatus.innerHTML = itemStatusCell(request, code, modalDraft.items.get(code) || 0);
            };
            updateStatus();
            qtyInput.addEventListener('input', () => {
                modalDraft.items.set(code, Number(qtyInput.value));
                qtyInput.classList.remove('invalid');
                updateStatus();
            });
            tdQty.appendChild(qtyInput);
            const tdRemove = document.createElement('td');
            const remove = document.createElement('button');
            remove.type = 'button';
            remove.className = 'wh-del-btn';
            remove.title = `Убрать позицию ${code}`;
            remove.setAttribute('aria-label', `Убрать позицию ${code}`);
            remove.innerHTML = icon('trash');
            remove.addEventListener('click', () => {
                modalDraft.items.delete(code);
                renderModal();
            });
            tdRemove.appendChild(remove);
            tr.append(tdCode, tdQty, tdFree, tdStatus, tdRemove);
            tbody.appendChild(tr);
        }
        table.appendChild(tbody);
        modalBody.appendChild(table);

        const addRow = document.createElement('div');
        addRow.className = 'modal-add-row';
        const codeInput = document.createElement('input');
        codeInput.type = 'text';
        codeInput.placeholder = 'Код материала';
        codeInput.autocomplete = 'off';
        codeInput.setAttribute('aria-label', 'Код нового материала');
        const qtyInput = document.createElement('input');
        qtyInput.type = 'number';
        qtyInput.placeholder = 'Кол-во';
        qtyInput.min = '1';
        qtyInput.step = '1';
        qtyInput.setAttribute('aria-label', 'Количество нового материала');
        const addBtn = document.createElement('button');
        addBtn.type = 'button';
        addBtn.className = 'btn btn-ghost';
        addBtn.title = 'Добавить позицию';
        addBtn.innerHTML = icon('plus');
        const addPosition = () => {
            const code = codeInput.value.trim();
            const qty = Number(qtyInput.value);
            let valid = true;
            if (!code) {
                codeInput.classList.add('invalid');
                valid = false;
            }
            if (!Number.isInteger(qty) || qty < 1) {
                qtyInput.classList.add('invalid');
                valid = false;
            }
            if (!valid) return;
            modalDraft.items.set(code, (modalDraft.items.get(code) || 0) + qty);
            renderModal();
            const next = modalBody.querySelector('.modal-add-row input[type="text"]');
            if (next) next.focus();
        };
        addBtn.addEventListener('click', addPosition);
        [codeInput, qtyInput].forEach((input) => {
            input.addEventListener('input', () => input.classList.remove('invalid'));
            input.addEventListener('keydown', (e) => {
                if (e.key === 'Enter') {
                    e.preventDefault();
                    addPosition();
                }
            });
        });
        addRow.append(codeInput, qtyInput, addBtn);
        modalBody.appendChild(addRow);

        modalActions.innerHTML = '';
        const action = (cls, html, fn, title) => {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = `btn ${cls} icon-only`;
            btn.innerHTML = html;
            btn.title = title;
            btn.setAttribute('aria-label', title);
            btn.addEventListener('click', fn);
            modalActions.appendChild(btn);
        };
        if (request.status === 'reserved') {
            action('btn-ghost', icon('undo'), async () => {
                await onCardAction(request);
                syncModal();
            }, 'Отменить резерв');
        } else if (request.status === 'cancelled') {
            action('btn-accent', icon('undo'), async () => {
                await onRestore(request);
                syncModal();
            }, 'Восстановить резерв');
        } else if (request.can_boost) {
            action('btn-ghost', icon('up'), async () => {
                await onBoost(request);
                syncModal();
            }, 'Повысить приоритет');
        }
        action('btn-accent', icon('check'), saveModal, 'Принять');
        action('btn-ghost', icon('x'), closeModal, 'Отменить');
        action('btn-danger', icon('trash'), deleteModalRequest, 'Удалить заявку');
    }

    async function deleteModalRequest() {
        const request = modalRequest();
        if (!request) return;
        const view = await api(API.edit, { action: 'delete_request', request_id: request.id });
        if (view && view.error) {
            await showServerError(view);
            return;
        }
        closeModal();
        await applyView(view, `Заявка ${request.id} удалена.`);
    }

    // поле редактора заявки, к которому относится серверная ошибка
    function modalErrorField(view) {
        const error = view && view.error;
        if (['request_exists', 'edit_invalid_id', 'missing_request_id'].includes(error)) {
            return modalBody.querySelector('.modal-id');
        }
        if (error === 'edit_invalid_priority') {
            return modalBody.querySelector('.modal-priority');
        }
        if (error === 'edit_invalid_item_qty') {
            const material = view.params && view.params.material;
            const inputs = [...modalBody.querySelectorAll('.modal-table input[data-code]')];
            return inputs.find((input) => input.dataset.code === material) || inputs[0] || null;
        }
        if ([
            'edit_invalid_items', 'edit_invalid_item_code',
            'too_many_items', 'too_many_materials',
        ].includes(error)) {
            return modalBody.querySelector('.modal-add-row input[type="text"]');
        }
        return null;
    }

    async function saveModal() {
        const request = modalRequest();
        if (!request || !modalDraft) return;
        const priority = modalDraft.priority;
        const newId = String(modalDraft.id || '').trim();
        const idInput = modalBody.querySelector('.modal-id');
        let valid = true;
        if (!newId) {
            idInput.classList.add('invalid');
            valid = false;
        }
        const prioInput = modalBody.querySelector('.modal-priority');
        if (!Number.isInteger(priority) || priority < 1) {
            prioInput.classList.add('invalid');
            valid = false;
        }
        for (const input of modalBody.querySelectorAll('.modal-table input')) {
            const qty = modalDraft.items.get(input.dataset.code);
            if (!Number.isInteger(qty) || qty < 1) {
                input.classList.add('invalid');
                valid = false;
            }
        }
        if (!valid) return;

        const items = Object.fromEntries(modalDraft.items);
        const sameId = newId === request.id;
        const sameItems = Object.keys(items).length === Object.keys(request.items).length
            && Object.entries(items).every(([code, qty]) => request.items[code] === qty);
        if (sameId && priority === request.priority && sameItems) {
            closeModal();
            return;
        }
        const payload = {
            action: 'edit_request',
            request_id: request.id,
            priority,
            items,
        };
        if (!sameId) payload.new_id = newId;
        const view = await api(API.edit, payload);
        if (view && view.error) {
            const field = modalErrorField(view);
            if (field) {
                field.classList.add('invalid');
                field.focus();
            } else {
                await showServerError(view);
            }
            return;
        }
        modalId = sameId ? request.id : newId;
        await applyView(view, `Заявка ${modalId} обновлена.`);
        syncModal();
    }

    document.getElementById('modal-close').addEventListener('click', closeModal);
    document.getElementById('modal-backdrop').addEventListener('click', closeModal);

    // --- Actions ---
    async function applyView(view, successText) {
        if (view && view.error) {
            await showServerError(view);
            return;
        }
        // ответ без error, но и без списка заявок — не валидный view
        // (подстраховка на случай, когда проверка в api() не поймала).
        // state.view не трогаем: интерфейс продолжает показывать
        // последние живые данные вместо «кирпича»
        if (!view || !Array.isArray(view.requests)) {
            showStatus('Сервер вернул некорректный ответ — данные не обновлены.', 'error', true);
            return;
        }
        if (typeof view.warehouse_mode === 'boolean') {
            // тумблер «С других складов» следует за сервером: он источник
            // истины по режиму расчёта (панели, дефициты, transfers)
            syncWarehouseMode(view);
        }
        state.view = view;
        render();
        if (successText) showStatus(successText, 'success');
    }

    importBtn.addEventListener('click', () => importInput.click());

    // режим следует за сервером: тот честно пересчитывает распределение и
    // сообщает своё состояние в warehouse_mode; наличие складов — запасной
    // признак для ответов без поля (импорт файла со складами включает
    // тумблер, файл без складов выключает его)
    function syncWarehouseMode(view) {
        const mode = view && typeof view.warehouse_mode === 'boolean'
            ? view.warehouse_mode
            : Boolean(view && view.warehouses && Object.keys(view.warehouses).length);
        state.whMode = mode;
        try {
            localStorage.setItem('hih_wh_mode', mode ? '1' : '0');
        } catch { /* приватный режим */ }
    }

    async function importFile(file) {
        if (!file) return;
        let dataset;
        try {
            dataset = JSON.parse(await file.text());
        } catch {
            showStatus('Файл не является корректным JSON.', 'info', true);
            return;
        }

        const view = await api(API.upload, dataset);
        if (view && view.error) {
            await showServerError(view);
            return;
        }
        // режим следует за набором: есть склады — включён, нет — выключен
        syncWarehouseMode(view);
        await applyView(view, `Набор загружен: ${dataset.requests.length} заявок.`);
    }

    importInput.addEventListener('change', () => {
        const file = importInput.files[0];
        importInput.value = '';
        importFile(file);
    });

    exportBtn.addEventListener('click', async () => {
        const data = await api(API.export);
        if (data && data.error) {
            if (data.error === 'no_dataset') {
                showStatus('Набор пуст — нечего экспортировать.', 'info', true);
            } else {
                await showServerError(data);
            }
            return;
        }
        const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
        const link = document.createElement('a');
        link.href = URL.createObjectURL(blob);
        link.download = 'dataset.json';
        link.click();
        URL.revokeObjectURL(link.href);
        showStatus('Экспорт выполнен: dataset.json', 'success');
    });

    // Отмена и восстановление резерва обратимы, поэтому выполняются сразу,
    // без диалога подтверждения: результат виден в строке и в уведомлении.

    async function onCardAction(request) {
        if (request.status !== 'reserved') return;
        const before = new Set(
            ((state.view && state.view.requests) || [])
                .filter((r) => r.status === 'reserved')
                .map((r) => r.id),
        );
        const view = await api(API.edit, { request_id: request.id });
        if (view && view.error) {
            await showServerError(view);
            return;
        }
        // микроподпись: кто получил освободившиеся материалы
        const gained = (view.requests || [])
            .filter((r) => r.status === 'reserved' && !before.has(r.id))
            .map((r) => r.id);
        let text = `Резерв заявки ${request.id} отменён.`;
        if (gained.length) text += ` Резерв получили: ${gained.join(', ')}.`;
        await applyView(view, text);
        syncModal();
    }

    async function onRestore(request) {
        if (request.status !== 'cancelled') return;
        const view = await api(API.edit, {
            action: 'restore',
            request_id: request.id,
        });
        if (view && view.error) {
            await showServerError(view);
            return;
        }
        // вытесненные резервы не отменены, а ждут материалы — скажем об этом
        const displaced = Array.isArray(view.displaced) ? view.displaced : [];
        let text = `Резерв заявки ${request.id} восстановлен.`;
        if (displaced.length) text += ` В ожидание перешли: ${displaced.join(', ')}.`;
        await applyView(view, text);
        syncModal();
    }

    // Повышение приоритета: сервер сам подбирает минимальное повышение,
    // меняющее распределение, и нормализует приоритеты всего набора.
    async function onBoost(request) {
        const view = await api(API.edit, {
            action: 'boost_priority',
            request_id: request.id,
        });
        if (view && view.error) {
            await showServerError(view);
            return;
        }
        await applyView(view, `Приоритет заявки ${request.id} повышен до ${view.priority}.`);
        syncModal();
    }

    // ID по умолчанию: R + следующее число после максимального существующего (R101...)
    function nextRequestId() {
        const requests = (state.view && state.view.requests) || [];
        let max = 100;
        for (const request of requests) {
            const match = /^R(\d+)$/i.exec(request.id);
            if (match) max = Math.max(max, Number(match[1]));
        }
        return `R${String(max + 1).padStart(3, '0')}`;
    }

    // Создание заявки: сразу шаблонная заявка, редактор открывается на ней
    addRequestBtn.addEventListener('click', async () => {
        const id = nextRequestId();
        const view = await api(API.edit, {
            action: 'add_request',
            request: { id, priority: 1, items: {} },
        });
        if (view && view.error) {
            await showServerError(view);
            return;
        }
        await applyView(view, `Заявка ${id} создана.`);
        openModal(id);
    });

    // --- Формы ресурсов — инлайн в карточках складов (см. appendAddForm
    // и buildRowEditor); глобальной формы больше нет ---

    addStockBtn.addEventListener('click', () => {
        const hasWarehouses = Object.keys((state.view && state.view.warehouses) || {}).length > 0;
        if (state.whMode && hasWarehouses) {
            // выбор склада-получателя: форма откроется в его карточке
            state.whPickStock = !state.whPickStock;
            state.whForm = null;
            state.whEdit = null;
            if (state.whPickStock) {
                whBlock.scrollIntoView({ block: 'nearest' });
            }
            render();
            return;
        }
        // односкладовой режим: форма добавления внизу карточки основного склада
        state.whForm = state.whForm === MAIN_WAREHOUSE ? null : MAIN_WAREHOUSE;
        stockList.scrollIntoView({ block: 'nearest' });
        render();
    });

    // --- Сортировка (локальная перегруппировка без запроса) ---
    sortMenu.querySelectorAll('.dropdown-item').forEach((item) => {
        item.addEventListener('click', () => {
            state.sort = item.dataset.sort;
            render();
            closeSortMenu();
            sortBtn.focus();
        });
    });

    // --- Фильтр статусов: сегменты «все / в резерве / ожидают / отменены» ---
    const FILTER_VIEWS = {
        all: { reserved: true, pending: true, cancelled: true },
        reserved: { reserved: true, pending: false, cancelled: false },
        pending: { reserved: false, pending: true, cancelled: false },
        cancelled: { reserved: false, pending: false, cancelled: true },
    };

    filterSeg.querySelectorAll('.seg-btn').forEach((btn) => {
        btn.addEventListener('click', () => {
            state.filterView = btn.dataset.view;
            state.filters = { ...FILTER_VIEWS[state.filterView] };
            render();
        });
    });

    // --- Drag & drop: JSON-файл можно бросить прямо на страницу ---
    const dropzone = document.getElementById('dropzone');
    let dragDepth = 0;
    const hasFiles = (e) => [...((e.dataTransfer && e.dataTransfer.types) || [])].includes('Files');

    window.addEventListener('dragenter', (e) => {
        if (!hasFiles(e)) return;
        e.preventDefault();
        dragDepth += 1;
        dropzone.classList.remove('hidden');
    });
    window.addEventListener('dragover', (e) => {
        if (hasFiles(e)) e.preventDefault();
    });
    window.addEventListener('dragleave', () => {
        dragDepth = Math.max(0, dragDepth - 1);
        if (!dragDepth) dropzone.classList.add('hidden');
    });
    window.addEventListener('drop', (e) => {
        dragDepth = 0;
        dropzone.classList.add('hidden');
        if (!hasFiles(e) || !e.dataTransfer.files.length) return;
        e.preventDefault();
        importFile(e.dataTransfer.files[0]);
    });

    // Восстановление набора после перезагрузки страницы: данные живут на сервере
    // в сессии пользователя (кука hih_session) и не сбрасываются при обновлении.
    async function restoreState() {
        const view = await api(API.state);
        if (view && !view.error && Array.isArray(view.requests)) {
            state.view = view;
            // режим следует за набором: без складов тумблер выключен
            syncWarehouseMode(view);
            render();
            const total = view.summary ? view.summary.total : (view.requests || []).length;
            showStatus(`Восстановлено: ${total} заявок.`, 'info');
        } else {
            // сессии ещё нет (или сервер отдал не view) — просто пустой экран
            render();
        }
    }

    restoreState();
    // маркер для баннера «устаревший кэш» в index.html
    window.__HIH_READY__ = true;
});
