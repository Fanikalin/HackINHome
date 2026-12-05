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
    messages: null,       // каталог сообщений об ошибках с сервера
    draftItems: new Map(), // позиции новой заявки: код -> количество
    confirmUnknown: false, // первый ✓ по неизвестным ресурсам уже сделан
};

const SORT_SHORT = {
    'id-asc': 'ID ↑',
    'id-desc': 'ID ↓',
    'priority-asc': 'приоритет ↑',
    'priority-desc': 'приоритет ↓',
    'deficit-desc': 'дефицит ↓',
    'pending-first': 'ожидающие',
};

const deficitSum = (r) => Object.values(r.deficit || {}).reduce((a, b) => a + b, 0);

const SORTS = {
    'id-asc': (a, b) => a.id.localeCompare(b.id),
    'id-desc': (a, b) => b.id.localeCompare(a.id),
    'priority-desc': (a, b) => b.priority - a.priority || a.id.localeCompare(b.id),
    'priority-asc': (a, b) => a.priority - b.priority || a.id.localeCompare(b.id),
    'deficit-desc': (a, b) => deficitSum(b) - deficitSum(a) || a.priority - b.priority || a.id.localeCompare(b.id),
    'pending-first': (a, b) => (a.status === 'pending' ? 0 : 1) - (b.status === 'pending' ? 0 : 1)
        || a.priority - b.priority || a.id.localeCompare(b.id),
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
    return { label: `Приоритет ${priority}`, cls: 'prio-3' };
}

// SVG-иконки из спрайта index.html (без внешних шрифтов и смайликов)
const icon = (name, cls = 'icon') => `<svg class="${cls}" aria-hidden="true"><use href="#i-${name}"/></svg>`;

const LOCAL_MESSAGES = {
    network_error: 'Сервер недоступен. Убедитесь, что бэкенд запущен.',
};

// Серверные коды ошибок -> поле формы для красной обводки
const REQUEST_FIELD_ERRORS = {
    request_exists: 'request-id',
    new_invalid_id: 'request-id',
    new_invalid_priority: 'request-priority',
    new_invalid_items: 'position-code',
    new_invalid_item_code: 'position-code',
    new_invalid_item_qty: 'position-qty',
    too_many_items: 'position-code',
};

const STOCK_FIELD_ERRORS = {
    missing_code: 'stock-code',
    invalid_stock_code: 'stock-code',
    too_many_materials: 'stock-code',
    missing_qty: 'stock-qty',
    invalid_stock_qty: 'stock-qty',
};

document.addEventListener('DOMContentLoaded', () => {

    // --- DOM ---
    const cardsContainer = document.getElementById('cards-container');
    const stockList = document.getElementById('stock-list');
    const freeList = document.getElementById('free-list');
    const freeSection = document.getElementById('free-section');
    const summaryEl = document.getElementById('summary');
    const statusBar = document.getElementById('status-bar');
    const tooltip = document.getElementById('tooltip');
    const importBtn = document.getElementById('import-btn');
    const importInput = document.getElementById('import-input');
    const exportBtn = document.getElementById('export-btn');
    const addRequestBtn = document.getElementById('add-request-btn');
    const requestForm = document.getElementById('request-form');
    const requestCancel = document.getElementById('request-cancel');
    const itemsChips = document.getElementById('items-chips');
    const positionCode = document.getElementById('position-code');
    const positionQty = document.getElementById('position-qty');
    const positionAdd = document.getElementById('position-add');
    const positionRow = document.getElementById('position-row');
    const addStockBtn = document.getElementById('add-stock-btn');
    const stockForm = document.getElementById('stock-form');
    const stockCancel = document.getElementById('stock-cancel');
    const sortBtn = document.getElementById('sort-btn');
    const sortMenu = document.getElementById('sort-menu');
    const sortCurrent = document.getElementById('sort-current');
    const filterSeg = document.getElementById('filter-seg');
    const filterCounts = {
        reserved: document.getElementById('count-reserved'),
        pending: document.getElementById('count-pending'),
        cancelled: document.getElementById('count-cancelled'),
    };
    const cancelConfirmModal = document.getElementById('cancel-confirm-modal');
    const restoreConfirmModal = document.getElementById('restore-confirm-modal');
    let activeConfirm = null; // { modal, resolve, returnFocus }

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
    }

    themeToggle.addEventListener('click', toggleTheme);
    syncThemeToggle();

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
        closePinned();
    });

    document.addEventListener('keydown', (e) => {
        if (e.key !== 'Escape') return;
        if (activeConfirm) {
            e.preventDefault();
            closeConfirm(false);
            return;
        }
        if (sortMenu.classList.contains('show')) {
            closeSortMenu();
            sortBtn.focus();
            return;
        }
        const row = pinnedRow;
        closePinned();
        if (row) row.focus();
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
        try {
            const res = await fetch(endpoint, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-Session-Id': getSessionId(),
                },
                body: JSON.stringify(payload),
            });
            return res.json();
        } catch {
            return { error: 'network_error', params: {} };
        }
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
    // сегменты линии заявки: ширина пропорциональна количеству ресурса в заявке
    function lineSegments(request) {
        const entries = Object.entries(request.items);
        if (!entries.length) {
            const segState = request.status === 'cancelled'
                ? 'cancelled'
                : request.status === 'pending' ? 'short' : 'ok';
            return [{ code: null, qty: 1, state: segState }];
        }
        return entries.map(([code, qty]) => {
            if (request.status === 'reserved') return { code, qty, state: 'ok' };
            if (request.status === 'cancelled') return { code, qty, state: 'cancelled' };
            const short = (request.deficit && request.deficit[code]) || 0;
            return { code, qty, short, state: short > 0 ? 'short' : 'ok' };
        });
    }

    function renderRows(requests) {
        cardsContainer.innerHTML = '';
        const visible = requests
            .filter((r) => state.filters[r.status])
            .sort(SORTS[state.sort]);

        if (!requests.length) {
            const empty = document.createElement('div');
            empty.className = 'empty-state';
            empty.innerHTML = `${icon('box', 'icon icon-xl')}
                <div class="empty-text">Набор не загружен — импортируйте JSON или добавьте заявки вручную.</div>`;
            const action = document.createElement('button');
            action.type = 'button';
            action.className = 'btn btn-accent';
            action.innerHTML = `${icon('import')} Импорт файла`;
            action.addEventListener('click', (e) => {
                e.stopPropagation();
                importInput.click();
            });
            empty.appendChild(action);
            cardsContainer.appendChild(empty);
            return;
        }

        if (!visible.length) {
            const empty = document.createElement('div');
            empty.className = 'row empty';
            empty.textContent = 'Ни одна заявка не подходит под фильтр';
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
            line.title = Object.entries(request.items).map(([c, q]) => `${c} ×${q}`).join(' · ') || 'Позиции не заданы';
            for (const seg of lineSegments(request)) {
                const el = document.createElement('span');
                el.className = `seg ${seg.state}`;
                el.style.flexGrow = Math.max(seg.qty || 1, 1);
                line.appendChild(el);
            }

            const priority = document.createElement('span');
            priority.className = `row-priority ${prio.cls}`;
            priority.title = `Приоритет ${request.priority}`;
            priority.innerHTML = `<span class="prio-label">${prio.label}</span>`;

            const status = document.createElement('span');
            status.className = `row-status status-${request.status}`;
            status.textContent = STATUS_LABELS[request.status];

            row.append(id, line, priority, status);

            // действие в строке: отмена активного резерва или восстановление
            if (request.status === 'reserved') {
                const cancel = document.createElement('button');
                cancel.type = 'button';
                cancel.className = 'row-cancel';
                cancel.title = `Отменить резерв заявки ${request.id}`;
                cancel.innerHTML = `${icon('undo')}<span class="row-cancel-full">Отменить резерв</span><span class="row-cancel-short">Отменить</span>`;
                cancel.addEventListener('click', (e) => {
                    e.stopPropagation();
                    onCardAction(request);
                });
                row.appendChild(cancel);
            } else if (request.status === 'cancelled') {
                const restore = document.createElement('button');
                restore.type = 'button';
                restore.className = 'row-cancel row-restore';
                restore.title = `Восстановить резерв заявки ${request.id}`;
                restore.innerHTML = `${icon('undo')}<span class="row-cancel-full">Восстановить резерв</span><span class="row-cancel-short">Вернуть</span>`;
                restore.addEventListener('click', (e) => {
                    e.stopPropagation();
                    onRestore(request);
                });
                row.appendChild(restore);
            }

            // дефицит ожидающей заявки виден сразу: коды и количества
            if (request.status === 'pending') {
                const deficit = document.createElement('div');
                deficit.className = 'row-deficit';
                const entries = Object.entries(request.deficit || {});
                if (entries.length) {
                    const label = document.createElement('span');
                    label.className = 'deficit-label';
                    label.textContent = 'Не хватает:';
                    deficit.appendChild(label);
                    for (const [code, qty] of entries) {
                        const chip = document.createElement('span');
                        chip.className = 'deficit-chip';
                        chip.title = `Не хватает ${qty} шт. ${code}`;
                        chip.textContent = `${code} ×${qty}`;
                        deficit.appendChild(chip);
                    }
                } else {
                    deficit.textContent = 'Ожидает распределения';
                }
                row.appendChild(deficit);
            }

            bindTooltip(line, request, row);
            row.addEventListener('click', (e) => {
                e.stopPropagation();
                togglePinned(request, row);
            });
            row.addEventListener('keydown', (e) => {
                // Enter/Space на вложенной кнопке не должны открывать табличку
                if (e.target !== row) return;
                if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    togglePinned(request, row);
                }
            });
            cardsContainer.appendChild(row);
        });
    }

    function renderList(listEl, items, totals = null, editable = false, emptyText = 'Пока пусто') {
        listEl.innerHTML = '';
        const entries = Object.entries(items || {});
        if (!entries.length) {
            const empty = document.createElement('div');
            empty.className = 'row empty';
            empty.textContent = emptyText;
            listEl.appendChild(empty);
            return;
        }
        for (const [code, qty] of entries) {
            const row = document.createElement('div');
            row.className = 'row';

            const name = document.createElement('span');
            name.className = 'row-id';
            name.textContent = code;
            row.append(name);

            const qtyEl = document.createElement('span');
            qtyEl.className = 'row-qty';
            qtyEl.textContent = qty;
            row.append(qtyEl);

            if (totals) {
                // остатки только для чтения: свободная часть от общего количества
                const total = totals[code] || 0;
                const pct = total > 0 ? Math.round((qty / total) * 100) : 0;
                const totalEl = document.createElement('span');
                totalEl.className = 'row-total';
                totalEl.textContent = `/ ${total}`;
                row.append(totalEl);

                const meter = document.createElement('div');
                meter.className = 'row-meter';
                const fill = document.createElement('span');
                fill.style.width = `${pct}%`;
                meter.appendChild(fill);
                row.append(meter);

                row.title = `${code}: свободно ${qty} из ${total}`;
                row.classList.toggle('zero', qty === 0);
            }

            if (editable) {
                // вся строка кликабельна — отдельная иконка не нужна
                row.classList.add('clickable');
                row.title = 'Нажмите, чтобы отредактировать';
                row.addEventListener('click', (e) => {
                    e.stopPropagation();
                    startResourceEdit(row, code, (totals && totals[code]) ?? qty);
                });
            }

            listEl.appendChild(row);
        }
    }

    // --- Редактирование ресурса прямо в строке: применяется при уводе фокуса ---
    let resourceEdit = null;

    // скрытый «двойник» для точного замера ширины текста тем же шрифтом
    const inputMeasure = document.createElement('span');
    inputMeasure.style.cssText =
        'position:absolute;left:-9999px;visibility:hidden;white-space:pre;font-size:13px;';
    document.body.appendChild(inputMeasure);

    function startResourceEdit(row, code, total) {
        if (resourceEdit === code) return;
        resourceEdit = code;
        row.classList.add('editing');
        row.innerHTML = '';

        const codeInput = document.createElement('input');
        codeInput.type = 'text';
        codeInput.classList.add('edit-code');
        codeInput.value = code;

        const qtyInput = document.createElement('input');
        qtyInput.type = 'text';
        qtyInput.inputMode = 'numeric';
        qtyInput.classList.add('edit-qty');
        qtyInput.value = total;

        row.append(codeInput, qtyInput);
        row.addEventListener('click', (e) => e.stopPropagation());

        // ширина поля = ширина текста (замер спаном) + паддинг и курсор
        const autosize = (el, minPx) => {
            const update = () => {
                inputMeasure.textContent = el.value;
                const textWidth = Math.ceil(inputMeasure.getBoundingClientRect().width) + 20;
                el.style.width = `${Math.max(minPx, textWidth)}px`;
            };
            update();
            el.addEventListener('input', () => {
                update();
                el.classList.remove('invalid');
            });
        };
        autosize(codeInput, 60);
        autosize(qtyInput, 36);

        let changed = false;
        [codeInput, qtyInput].forEach((el) => {
            el.addEventListener('input', () => { changed = true; });
        });

        async function saveIfChanged() {
            if (!changed) {
                resourceEdit = null;
                render();
                return;
            }
            const newCode = codeInput.value.trim();
            const qty = Number(qtyInput.value.trim());
            let valid = true;
            if (!newCode) {
                codeInput.classList.add('invalid');
                valid = false;
            }
            if (!/^\d+$/.test(qtyInput.value.trim())) {
                qtyInput.classList.add('invalid');
                valid = false;
            }
            if (!valid) return;

            const payload = { action: 'set_stock', code, qty };
            if (newCode !== code) payload.new_code = newCode;

            const view = await api(API.edit, payload);
            if (view && view.error) {
                if (['unknown_resource', 'resource_code_taken', 'missing_code'].includes(view.error)) {
                    codeInput.classList.add('invalid');
                } else if (['missing_qty', 'invalid_stock_qty'].includes(view.error)) {
                    qtyInput.classList.add('invalid');
                } else {
                    await showServerError(view);
                }
                return;
            }
            resourceEdit = null;
            await applyView(view, `Ресурс ${code} обновлён.`);
        }

        const onBlur = (e) => {
            // фокус просто перешёл на соседнее поле — не закрывать
            const to = e.relatedTarget;
            if (to === codeInput || to === qtyInput) return;
            saveIfChanged();
        };
        codeInput.addEventListener('blur', onBlur);
        qtyInput.addEventListener('blur', onBlur);

        const keyHandler = (e) => {
            if (e.key === 'Enter') {
                e.preventDefault();
                changed = true;
                saveIfChanged();
            }
            if (e.key === 'Escape') {
                e.preventDefault();
                resourceEdit = null;
                render();
            }
        };
        codeInput.addEventListener('keydown', keyHandler);
        qtyInput.addEventListener('keydown', keyHandler);
        codeInput.focus();
    }

    function renderSummary(summary) {
        summaryEl.innerHTML = '';
        summaryEl.classList.toggle('hidden', !summary);
        if (!summary) return;
        const cells = [
            ['Всего', summary.total, ''],
            ['В резерве', summary.reserved, 'reserved'],
            ['Ожидают', summary.pending, 'pending'],
            ['Отменены', summary.cancelled ?? 0, 'cancelled'],
        ];
        for (const [label, value, kind] of cells) {
            const cell = document.createElement('div');
            cell.className = `summary-cell${kind ? ` ${kind}` : ''}`;
            const num = document.createElement('span');
            num.className = 'summary-num';
            num.textContent = value;
            const text = document.createElement('span');
            text.className = 'summary-label';
            text.textContent = label;
            cell.append(num, text);
            summaryEl.appendChild(cell);
        }
    }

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
        const counts = { reserved: 0, pending: 0, cancelled: 0 };
        for (const request of (state.view && state.view.requests) || []) {
            if (counts[request.status] !== undefined) counts[request.status] += 1;
        }
        for (const [status, el] of Object.entries(filterCounts)) {
            if (el) el.textContent = state.view ? counts[status] : '';
        }
    }

    // Перерисовка по последнему ответу сервера: распределение уже выполнено на бэкенде.
    function render() {
        const view = state.view;
        renderRows(view ? view.requests : []);
        renderList(stockList, view ? view.stock : {}, null, true, 'Ресурсов нет');
        // «Остатки» имеют смысл только при наличии ресурсов
        const hasStock = Boolean(view && Object.keys(view.stock || {}).length);
        freeSection.classList.toggle('hidden', !hasStock);
        renderList(freeList, view ? view.free_stock : {}, view ? view.stock : null, false);
        renderSummary(view ? view.summary : null);
        renderToolbarState();

        // закреплённая табличка обновляется свежими данными
        if (pinnedRequest && state.view) {
            const fresh = state.view.requests.find((r) => r.id === pinnedRequest.id);
            if (fresh) {
                pinnedRequest = fresh;
                pinnedRow = [...cardsContainer.children].find((el) => el.dataset.id === fresh.id) || null;
                renderTooltip();
            } else {
                closePinned();
            }
        }
    }

    // --- Табличка ресурсов: тултип при наведении, закрепление по клику на строку ---
    let pinnedRequest = null;
    let pinnedRow = null;
    let hoverRequest = null;

    function closePinned() {
        pinnedRequest = null;
        pinnedRow = null;
        hideTooltip();
    }

    function togglePinned(request, row) {
        if (pinnedRequest && pinnedRequest.id === request.id) {
            closePinned();
            return;
        }
        pinnedRequest = request;
        pinnedRow = row;
        renderTooltip();
    }

    function tooltipHtml(request, pinned) {
        const prio = priorityMeta(request.priority);
        const close = pinned
            ? `<button type="button" class="tt-close" title="Закрыть" aria-label="Закрыть">${icon('x')}</button>`
            : '';
        const parts = [
            `<div class="tt-title">${request.id} · ${prio.label} приоритет · ${STATUS_LABELS[request.status]}${close}</div>`,
        ];

        if (Object.keys(request.items).length) {
            const rows = Object.entries(request.items).map(([code, qty]) => {
                const free = (state.view && state.view.free_stock[code]) ?? 0;
                const short = (request.deficit && request.deficit[code]) || 0;
                const statusCell = request.status === 'cancelled'
                    ? '<span class="tt-cancelled">резерв отменён</span>'
                    : short > 0
                        ? `<span class="tt-short">не хватает ${short}</span>`
                        : '<span class="tt-ok">хватает</span>';
                return `<tr><td>${code}</td><td>${qty}</td><td>${free}</td><td>${statusCell}</td></tr>`;
            }).join('');
            parts.push(`
                <table class="tt-table">
                    <thead>
                        <tr><th>Ресурс</th><th>Нужно</th><th>Свободно</th><th>Статус</th></tr>
                    </thead>
                    <tbody>${rows}</tbody>
                </table>
            `);
        } else {
            parts.push('<div class="tt-muted">Позиции не заданы.</div>');
        }

        return parts.join('');
    }

    function renderTooltip() {
        const request = pinnedRequest || hoverRequest;
        if (!request) {
            hideTooltip();
            return;
        }
        const pinned = Boolean(pinnedRequest);
        tooltip.innerHTML = tooltipHtml(request, pinned);
        tooltip.classList.toggle('pinned', pinned);
        tooltip.setAttribute('role', pinned ? 'dialog' : 'tooltip');
        tooltip.setAttribute('aria-hidden', String(!pinned));
        if (pinned) {
            tooltip.setAttribute('aria-label', `Заявка ${request.id}`);
        }
        tooltip.style.display = 'block';

        if (pinned) {
            const close = tooltip.querySelector('.tt-close');
            close.addEventListener('click', (e) => {
                e.stopPropagation();
                closePinned();
            });
            positionPinned();
        }
    }

    function positionPinned() {
        if (!pinnedRow) return;
        const rect = pinnedRow.getBoundingClientRect();
        const pad = 8;
        let left = rect.left;
        let top = rect.bottom + pad;
        const width = tooltip.offsetWidth;
        const height = tooltip.offsetHeight;
        if (left + width > window.innerWidth - 8) left = window.innerWidth - width - 8;
        if (left < 8) left = 8;
        if (top + height > window.innerHeight - 8) top = rect.top - height - pad;
        tooltip.style.left = `${left}px`;
        tooltip.style.top = `${top}px`;
    }

    function placeTooltip(e) {
        if (pinnedRequest) return;
        const pad = 14;
        let left = e.clientX + pad;
        let top = e.clientY + pad;
        const rect = tooltip.getBoundingClientRect();
        if (left + rect.width > window.innerWidth - 8) left = e.clientX - rect.width - pad;
        if (top + rect.height > window.innerHeight - 8) top = e.clientY - rect.height - pad;
        tooltip.style.left = `${left}px`;
        tooltip.style.top = `${top}px`;
    }

    function hideTooltip() {
        tooltip.style.display = 'none';
        tooltip.classList.remove('pinned');
    }

    function bindTooltip(line, request, rowEl) {
        line.addEventListener('mouseenter', () => {
            if (pinnedRequest) return;
            hoverRequest = request;
            renderTooltip();
        });
        line.addEventListener('mousemove', (e) => {
            if (!pinnedRequest) placeTooltip(e);
        });
        line.addEventListener('mouseleave', () => {
            hoverRequest = null;
            if (!pinnedRequest) hideTooltip();
        });
        void rowEl;
    }

    // --- Actions ---
    async function applyView(view, successText) {
        if (view && view.error) {
            await showServerError(view);
            return;
        }
        state.view = view;
        render();
        if (successText) showStatus(successText, 'success');
    }

    importBtn.addEventListener('click', () => importInput.click());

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

    function openConfirm(modal, { message } = {}) {
        if (!modal) return Promise.resolve(true);
        if (activeConfirm) return Promise.resolve(false);
        closeSortMenu();
        closePinned();
        return new Promise((resolve) => {
            activeConfirm = { modal, resolve, returnFocus: document.activeElement };
            if (message !== undefined) {
                const messageEl = modal.querySelector('[data-confirm-message]');
                if (messageEl) messageEl.textContent = message;
            }
            modal.classList.remove('hidden');
            modal.setAttribute('aria-hidden', 'false');
            document.body.classList.add('modal-open');
            modal.querySelector('[data-confirm-cancel]')?.focus();
        });
    }

    function closeConfirm(confirmed) {
        if (!activeConfirm) return;
        const { modal, resolve, returnFocus } = activeConfirm;
        activeConfirm = null;
        modal.classList.add('hidden');
        modal.setAttribute('aria-hidden', 'true');
        document.body.classList.remove('modal-open');
        if (resolve) resolve(confirmed);
        if (returnFocus && returnFocus.isConnected) returnFocus.focus();
    }

    function wireConfirmModal(modal) {
        if (!modal) return;
        modal.querySelector('[data-confirm-cancel]')?.addEventListener(
            'click',
            () => closeConfirm(false),
        );
        modal.querySelector('[data-confirm-ok]')?.addEventListener(
            'click',
            () => closeConfirm(true),
        );
        modal.addEventListener('click', (e) => {
            e.stopPropagation();
            if (e.target === modal) closeConfirm(false);
        });
        modal.addEventListener('keydown', (e) => {
            if (e.key !== 'Tab') return;
            const focusable = [...modal.querySelectorAll('button:not([disabled])')];
            if (!focusable.length) return;
            const index = focusable.indexOf(document.activeElement);
            if (e.shiftKey) {
                if (index <= 0) {
                    e.preventDefault();
                    focusable[focusable.length - 1].focus();
                }
            } else if (index === -1 || index === focusable.length - 1) {
                e.preventDefault();
                focusable[0].focus();
            }
        });
    }

    wireConfirmModal(cancelConfirmModal);
    wireConfirmModal(restoreConfirmModal);

    async function onCardAction(request) {
        if (request.status !== 'reserved') return;
        const confirmed = await openConfirm(cancelConfirmModal);
        if (!confirmed) return;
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
    }

    async function onRestore(request) {
        if (request.status !== 'cancelled') return;
        const plan = await api(API.edit, {
            action: 'restore_plan',
            request_id: request.id,
        });
        if (plan && plan.error) {
            await showServerError(plan);
            return;
        }
        const cancelIds = Array.isArray(plan && plan.cancel) ? plan.cancel : [];
        const message = cancelIds.length
            ? `Для восстановления резерва придётся отменить ${cancelIds.join(', ')}`
            : 'Для восстановления резерва не потребуется отменять другие резервы';
        const confirmed = await openConfirm(restoreConfirmModal, { message });
        if (!confirmed) return;

        const view = await api(API.edit, {
            action: 'restore',
            request_id: request.id,
        });
        if (view && view.error) {
            await showServerError(view);
            return;
        }
        const cancelled = Array.isArray(view.cancelled) ? view.cancelled : [];
        let text = `Резерв заявки ${request.id} восстановлен.`;
        if (cancelled.length) text += ` Отменены резервы: ${cancelled.join(', ')}.`;
        await applyView(view, text);
    }

    // --- Позиции новой заявки: чипы через «＋» ---
    function renderChips() {
        itemsChips.innerHTML = '';
        for (const [code, qty] of state.draftItems) {
            const chip = document.createElement('span');
            chip.className = 'chip';
            chip.dataset.code = code;

            const label = document.createElement('span');
            label.textContent = `${code} ×${qty}`;

            const remove = document.createElement('button');
            remove.type = 'button';
            remove.className = 'chip-x';
            remove.innerHTML = icon('x', 'icon icon-xs');
            remove.title = 'Убрать позицию';
            remove.setAttribute('aria-label', `Убрать позицию ${code}`);
            remove.addEventListener('click', () => {
                state.draftItems.delete(code);
                state.confirmUnknown = false;
                renderChips();
            });

            chip.append(label, remove);
            itemsChips.appendChild(chip);
        }
    }

    // Поля ввода позиции скрыты до нажатия «＋»: первый клик раскрывает (плюсик прячется),
    // повторный — добавляет позицию
    function revealPositions(reveal) {
        positionRow.classList.toggle('hidden', !reveal);
        positionAdd.classList.toggle('hidden', reveal);
        if (reveal) {
            positionCode.value = '';
            positionQty.value = '';
            positionCode.classList.remove('invalid');
            positionQty.classList.remove('invalid');
            positionCode.focus();
        }
    }

    positionAdd.addEventListener('click', () => {
        if (positionRow.classList.contains('hidden')) {
            revealPositions(true);
            return;
        }

        const code = positionCode.value.trim();
        const qty = Number(positionQty.value);

        let valid = true;
        if (!code) {
            markInvalid(positionCode);
            valid = false;
        }
        if (!Number.isInteger(qty) || qty < 1) {
            markInvalid(positionQty);
            valid = false;
        }
        if (!valid) return;

        state.draftItems.set(code, (state.draftItems.get(code) || 0) + qty);
        state.confirmUnknown = false;
        renderChips();
        positionCode.value = '';
        positionQty.value = '';
        positionCode.focus();
    });

    // Enter в полях позиции — добавить чип, Esc — спрятать поля
    [positionCode, positionQty].forEach((input) => {
        input.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') {
                e.preventDefault();
                positionAdd.click();
            }
            if (e.key === 'Escape') {
                e.preventDefault();
                revealPositions(false);
            }
        });
    });

    // фокус ушёл с полей (кроме перехода между ними) — спрятать поля, вернуть плюсик
    function hidePositionsOnBlur(e) {
        const next = e.relatedTarget;
        if (next === positionCode || next === positionQty) return;
        revealPositions(false);
    }

    positionCode.addEventListener('blur', hidePositionsOnBlur);
    positionQty.addEventListener('blur', hidePositionsOnBlur);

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

    addRequestBtn.addEventListener('click', () => {
        requestForm.classList.remove('hidden');
        addRequestBtn.classList.add('hidden');
        stockForm.classList.add('hidden');
        addStockBtn.classList.remove('hidden');
        revealPositions(false);
        state.confirmUnknown = false;
        const idInput = document.getElementById('request-id');
        idInput.value = nextRequestId();
        idInput.focus();
    });

    requestCancel.addEventListener('click', () => {
        requestForm.classList.add('hidden');
        addRequestBtn.classList.remove('hidden');
        revealPositions(false);
        state.draftItems.clear();
        state.confirmUnknown = false;
        renderChips();
    });

    requestForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        const idInput = document.getElementById('request-id');
        const priorityInput = document.getElementById('request-priority');
        const id = idInput.value.trim();
        const priority = Number(priorityInput.value);

        let valid = true;
        if (!id) {
            markInvalid(idInput);
            valid = false;
        }
        if (!Number.isInteger(priority) || priority < 1) {
            markInvalid(priorityInput);
            valid = false;
        }
        if (!valid) return;

        const items = Object.fromEntries(state.draftItems);

        // несуществующие ресурсы: первое нажатие — жёлтая обводка, второе — создать с 0
        const stockCodes = new Set(Object.keys((state.view && state.view.stock) || {}));
        const unknown = Object.keys(items).filter((code) => !stockCodes.has(code));

        if (unknown.length && !state.confirmUnknown) {
            state.confirmUnknown = true;
            for (const chip of itemsChips.querySelectorAll('.chip')) {
                if (unknown.includes(chip.dataset.code)) {
                    chip.classList.add('warn');
                    chip.title = 'Ресурса нет в списке — нажмите ✓ ещё раз, чтобы создать его с количеством 0';
                }
            }
            return;
        }

        for (const code of unknown) {
            const created = await api(API.edit, { action: 'add_stock', code, qty: 0 });
            if (created && created.error) {
                await showServerError(created);
                return;
            }
        }

        const view = await api(API.edit, {
            action: 'add_request',
            request: { id, priority, items },
        });
        if (view && view.error) {
            await showServerError(view, REQUEST_FIELD_ERRORS);
            return;
        }
        requestForm.classList.add('hidden');
        addRequestBtn.classList.remove('hidden');
        revealPositions(false);
        state.draftItems.clear();
        state.confirmUnknown = false;
        renderChips();
        idInput.value = '';
        priorityInput.value = '1';
        await applyView(view, `Заявка ${id} добавлена.`);
    });

    // --- Добавление ресурса через /edit ---
    addStockBtn.addEventListener('click', () => {
        stockForm.classList.toggle('hidden');
        requestForm.classList.add('hidden');
        if (!stockForm.classList.contains('hidden')) {
            document.getElementById('stock-code').focus();
        }
    });

    stockCancel.addEventListener('click', () => stockForm.classList.add('hidden'));

    stockForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        const codeInput = document.getElementById('stock-code');
        const qtyInput = document.getElementById('stock-qty');
        const code = codeInput.value.trim();
        const qty = Number(qtyInput.value);

        let valid = true;
        if (!code) {
            markInvalid(codeInput);
            valid = false;
        }
        if (!Number.isInteger(qty) || qty < 0) {
            markInvalid(qtyInput);
            valid = false;
        }
        if (!valid) return;

        const view = await api(API.edit, { action: 'add_stock', code, qty });
        if (view && view.error) {
            await showServerError(view, STOCK_FIELD_ERRORS);
            return;
        }
        stockForm.classList.add('hidden');
        codeInput.value = '';
        qtyInput.value = '';
        await applyView(view, `Ресурс ${code} добавлен.`);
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
        if (view && !view.error) {
            state.view = view;
            render();
            const total = view.summary ? view.summary.total : (view.requests || []).length;
            showStatus(`Восстановлено: ${total} заявок.`, 'info');
        } else {
            render();
        }
    }

    restoreState();
    // маркер для баннера «устаревший кэш» в index.html
    window.__HIH_READY__ = true;
});
