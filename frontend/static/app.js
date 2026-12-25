/* Pixel Photos — Material Design UI (vanilla JS, без внешних библиотек) */

const state = {
    auth: null,
    activeJobId: null,
    jobPollTimer: null,
    browserPollTimer: null,
    uploadingFiles: false,
};

const $ = (id) => document.getElementById(id);

/* ------------------------------------------------------------------------- */
/* Тема                                                                      */
/* ------------------------------------------------------------------------- */

function applyTheme(theme) {
    document.documentElement.dataset.theme = theme;
    const toggle = $('theme-toggle-btn');
    if (toggle) {
        const use = toggle.querySelector('use');
        if (use) use.setAttribute('href', theme === 'dark' ? '#i-sun' : '#i-moon');
        toggle.title = theme === 'dark' ? 'Включить светлую тему' : 'Включить тёмную тему';
    }
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', theme === 'dark' ? '#111318' : '#0B57D0');
}

function initTheme() {
    const stored = localStorage.getItem('pixel-photos-theme');
    const prefersDark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
    applyTheme(stored || (prefersDark ? 'dark' : 'light'));
}

initTheme();

function icon(name, cls = '') {
    return `<svg class="icon ${cls}" aria-hidden="true"><use href="#i-${name}"/></svg>`;
}

function escapeHtml(text) {
    return String(text ?? '').replace(/[&<>"']/g, (c) => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));
}

function formatBytes(bytes) {
    const value = Number(bytes || 0);
    if (value < 1024) return `${value} Б`;
    if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} КБ`;
    if (value < 1024 * 1024 * 1024) return `${(value / (1024 * 1024)).toFixed(1)} МБ`;
    return `${(value / (1024 * 1024 * 1024)).toFixed(2)} ГБ`;
}

function formatDate(ts) {
    if (!ts) return '';
    try {
        return new Date(ts * 1000).toLocaleString('ru-RU', {
            day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit',
        });
    } catch (e) {
        return '';
    }
}

function formatDateShort(ts) {
    if (!ts) return '';
    try {
        const d = new Date(ts * 1000);
        return d.toLocaleDateString('ru-RU', { day: '2-digit', month: '2-digit', year: '2-digit' }) +
            ' ' + d.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
    } catch (e) {
        return '';
    }
}

let snackbarTimer = null;
function showSnackbar(message, type = '') {
    const el = $('snackbar');
    el.textContent = message;
    el.className = `snackbar show ${type}`;
    clearTimeout(snackbarTimer);
    snackbarTimer = setTimeout(() => { el.className = 'snackbar'; }, 4500);
}

/* ------------------------------------------------------------------------- */
/* Авторизация                                                               */
/* ------------------------------------------------------------------------- */

async function refreshAuth(showErrors = false) {
    try {
        const response = await fetch('/api/auth/status');
        const data = await response.json();
        state.auth = data;
        renderAuth(data);
        return data;
    } catch (error) {
        if (showErrors) showSnackbar(`Не удалось получить статус: ${error.message}`, 'error');
        return null;
    }
}

function renderAuth(auth) {
    const connected = Boolean(auth && auth.authenticated);
    const email = auth && auth.email ? auth.email : '';
    const avatar = $('account-avatar');
    const name = $('account-chip-name');
    const sub = $('account-chip-sub');
    const accountCard = $('account-card');

    if (connected) {
        avatar.textContent = (email || 'G').trim().charAt(0).toUpperCase();
        avatar.classList.add('connected');
        name.textContent = email || 'Google-аккаунт';
        sub.textContent = 'Pixel XL · безлимит';
        accountCard.hidden = false;
        $('account-card-title').textContent = 'Аккаунт подключён';
        $('account-card-sub').textContent = email
            ? `${email} · постоянная авторизация, токен обновляется автоматически`
            : 'Постоянная авторизация, токен обновляется автоматически';
        $('hero-title').textContent = 'Всё готово к загрузке';
        $('hero-text').textContent = 'Выберите папку на компьютере или перетащите файлы — они уйдут в Google Photos в оригинальном качестве и не займут место в облаке.';
        $('hero-action').innerHTML = '';
    } else {
        avatar.textContent = '?';
        avatar.classList.remove('connected');
        name.textContent = 'Не подключён';
        sub.textContent = 'Нажмите, чтобы войти';
        accountCard.hidden = true;
        $('hero-title').textContent = 'Загружайте фото и видео с ПК в Google Photos';
        $('hero-text').textContent = 'Оригинальное качество, без расхода места в Google-аккаунте. Войдите один раз — дальше всё работает с компьютера без телефона.';
        $('hero-action').innerHTML = `<button class="btn google-btn" id="hero-login-btn" type="button">${icon('google')}<span>Войти через Google</span></button>`;
        $('hero-login-btn').addEventListener('click', openLoginDialog);
    }
}

function requireAuth() {
    if (state.auth && state.auth.authenticated) return true;
    openLoginDialog();
    showSnackbar('Сначала подключите Google-аккаунт');
    return false;
}

/* ------------------------------------------------------------------------- */
/* Диалог входа                                                              */
/* ------------------------------------------------------------------------- */

function openLoginDialog() {
    resetLoginStatus();
    if (!$('login-dialog').open) $('login-dialog').showModal();
}

function closeLoginDialog(force = false) {
    const dialog = $('login-dialog');
    if (!dialog.open) return;
    const status = $('login-status');
    const isWaiting = !status.hidden && !status.classList.contains('error') && !status.classList.contains('success');
    if (isWaiting && !force) fetch('/api/auth/browser/cancel', { method: 'POST' }).catch(() => {});
    if (state.browserPollTimer) { clearInterval(state.browserPollTimer); state.browserPollTimer = null; }
    dialog.close();
}

function resetLoginStatus() {
    const status = $('login-status');
    status.hidden = true;
    status.className = 'login-status';
    $('login-spinner').classList.remove('hidden');
    $('login-status-title').textContent = '';
    $('login-status-text').textContent = '';
    $('login-browser-btn').disabled = false;
    $('login-browser-btn').querySelector('span').textContent = 'Выбрать аккаунт Google';
    $('manual-status').textContent = '';
    $('manual-status').className = 'manual-status';
    $('auth-data-status').textContent = '';
    $('auth-data-status').className = 'manual-status';
}

function setLoginStatus(kind, title, text, spinning = false) {
    const status = $('login-status');
    status.hidden = false;
    status.className = `login-status ${kind}`;
    $('login-spinner').classList.toggle('hidden', !spinning);
    $('login-status-title').textContent = title;
    $('login-status-text').textContent = text || '';
}

function startBrowserLogin() {
    resetLoginStatus();
    $('login-browser-btn').disabled = true;
    $('login-browser-btn').querySelector('span').textContent = 'Окно Chrome открыто';
    setLoginStatus('', 'Запускаю Chrome...', 'Сейчас откроется отдельное окно со страницей входа Google.', true);
    fetch('/api/auth/browser/start', { method: 'POST' })
        .then((r) => r.json())
        .then(() => {
            if (state.browserPollTimer) clearInterval(state.browserPollTimer);
            state.browserPollTimer = setInterval(pollBrowserLogin, 1000);
            pollBrowserLogin();
        })
        .catch((error) => {
            setLoginStatus('error', 'Не удалось запустить Chrome', error.message);
            $('login-browser-btn').disabled = false;
            $('login-browser-btn').querySelector('span').textContent = 'Выбрать аккаунт Google';
        });
}

async function pollBrowserLogin() {
    try {
        const response = await fetch('/api/auth/browser/status');
        const data = await response.json();
        const browser = data.browser || {};
        if (browser.state === 'starting') setLoginStatus('', 'Запускаю Chrome...', browser.message || '', true);
        else if (browser.state === 'waiting') setLoginStatus('', 'Ожидаю вход в Google', browser.message || 'Войдите в аккаунт в открытом окне Chrome и нажмите «I agree».', true);
        else if (browser.state === 'exchanging') setLoginStatus('', 'Подключаю аккаунт...', browser.message || '', true);
        else if (browser.state === 'success') {
            clearInterval(state.browserPollTimer);
            state.browserPollTimer = null;
            setLoginStatus('success', 'Аккаунт подключён', browser.email || browser.message || '', false);
            $('login-browser-btn').disabled = false;
            $('login-browser-btn').querySelector('span').textContent = 'Выбрать аккаунт Google';
            await refreshAuth();
            loadHistory();
            showSnackbar(`Google-аккаунт ${browser.email || ''} подключён`);
            setTimeout(() => closeLoginDialog(true), 1400);
        } else if (browser.state === 'error' || browser.state === 'cancelled') {
            clearInterval(state.browserPollTimer);
            state.browserPollTimer = null;
            setLoginStatus('error', browser.state === 'cancelled' ? 'Вход отменён' : 'Не удалось войти', browser.error || browser.message || '', false);
            $('login-browser-btn').disabled = false;
            $('login-browser-btn').querySelector('span').textContent = 'Попробовать снова';
        }
    } catch (error) {
        clearInterval(state.browserPollTimer);
        state.browserPollTimer = null;
        setLoginStatus('error', 'Ошибка связи с сервером', error.message, false);
        $('login-browser-btn').disabled = false;
    }
}

async function connectByOauthToken() {
    const input = $('oauth-token-input');
    const status = $('manual-status');
    const token = input.value.trim();
    if (!token) { status.textContent = 'Вставьте значение cookie oauth_token'; status.className = 'manual-status err'; return; }
    status.textContent = 'Подключаю аккаунт...';
    status.className = 'manual-status';
    try {
        const response = await fetch('/api/auth/oauth-token', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ oauth_token: token }),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        status.textContent = `Аккаунт ${data.email || ''} подключён`;
        status.className = 'manual-status ok';
        input.value = '';
        await refreshAuth();
        loadHistory();
        showSnackbar(`Google-аккаунт ${data.email || ''} подключён`);
        setTimeout(() => closeLoginDialog(true), 1200);
    } catch (error) { status.textContent = error.message; status.className = 'manual-status err'; }
}

async function connectByAuthData() {
    const input = $('auth-data-input');
    const status = $('auth-data-status');
    const raw = input.value.trim();
    if (!raw) { status.textContent = 'Вставьте auth_data'; status.className = 'manual-status err'; return; }
    status.textContent = 'Проверяю auth_data...';
    status.className = 'manual-status';
    try {
        const response = await fetch('/api/auth/auth-data', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ auth_data: raw }),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        status.textContent = 'auth_data принята';
        status.className = 'manual-status ok';
        input.value = '';
        await refreshAuth();
        loadHistory();
        showSnackbar('Аккаунт подключён по auth_data');
        setTimeout(() => closeLoginDialog(true), 1200);
    } catch (error) { status.textContent = error.message; status.className = 'manual-status err'; }
}

async function logout() {
    if (!confirm('Отключить Google-аккаунт? Сохранённый ключ авторизации будет удалён.')) return;
    try { await fetch('/api/auth/logout', { method: 'POST' }); await refreshAuth(); showSnackbar('Аккаунт отключён'); }
    catch (error) { showSnackbar(error.message, 'error'); }
}

/* ------------------------------------------------------------------------- */
/* Вкладки                                                                   */
/* ------------------------------------------------------------------------- */

function initTabs() {
    document.querySelectorAll('.tab[data-tab]').forEach((tab) => {
        tab.addEventListener('click', () => {
            document.querySelectorAll('.tab[data-tab]').forEach((t) => t.classList.toggle('active', t === tab));
            ['folder', 'files'].forEach((name) => {
                const panel = $(`tab-${name}`);
                if (panel) panel.classList.toggle('active', name === tab.dataset.tab);
            });
        });
    });
}

/* ------------------------------------------------------------------------- */
/* Результаты / прогресс задания                                             */
/* ------------------------------------------------------------------------- */

function renderResultRow(item) {
    const skipped = Boolean(item.skipped);
    const success = Boolean(item.success);
    const cls = success ? (skipped ? 'skipped' : 'success') : 'error';
    const iconName = success ? (skipped ? 'history' : 'check') : 'error';
    const flags = [];
    if (item.archived) flags.push(`<span class="flag-archive" title="Добавлено в архив">${icon('archive', 'sm')}</span>`);
    if (item.favorited) flags.push(`<span class="flag-star" title="Добавлено в избранное">${icon('star', 'sm')}</span>`);
    const flagHtml = flags.length ? `<span class="result-flags">${flags.join('')}</span>` : '';
    const subParts = [];
    if (item.size) subParts.push(formatBytes(item.size));
    if (item.uploaded_at) subParts.push(formatDate(item.uploaded_at));
    if (item.album) subParts.push(`Альбом: ${item.album}`);
    if (item.error) subParts.push(item.error);
    if (item.warnings && item.warnings.length) subParts.push(item.warnings.join('; '));
    return `
        <div class="result-row ${cls}">
            <div class="result-status">${icon(iconName)}</div>
            <div class="result-meta">
                <div class="result-name">${escapeHtml(item.file_name || item.name || '')}${flagHtml}</div>
                ${subParts.length ? `<div class="result-sub">${escapeHtml(subParts.join(' · '))}</div>` : ''}
            </div>
        </div>`;
}

function renderAlbums(job) {
    const albums = job.albums || [];
    const container = $('job-albums');
    const chip = $('job-chip-albums');
    if (!albums.length) { container.innerHTML = ''; chip.hidden = true; return; }
    chip.hidden = false;
    chip.textContent = `Альбомов: ${albums.length}`;
    container.innerHTML = albums.map((album) => {
        const error = Boolean(album.error);
        const statusText = error ? album.error : (album.up_to_date ? 'без изменений · все файлы уже в альбоме' : `${album.created ? 'создан' : 'дополнен'} · добавлено файлов: ${album.added}`);
        return `<div class="album-row ${error ? 'error' : ''}">
            <div class="result-status">${icon(error ? 'error' : 'folder')}</div>
            <div class="result-meta"><div class="result-name">Альбом «${escapeHtml(album.name)}»</div><div class="result-sub">${escapeHtml(statusText)}</div></div>
        </div>`;
    }).join('');
}

function renderJob(job) {
    const total = job.total || 0;
    const percent = total ? Math.round((job.done / total) * 100) : 0;
    $('job-fill').style.width = `${percent}%`;
    const statusNames = { queued: 'В очереди', running: 'Загрузка', done: 'Готово', error: 'Ошибка', cancelled: 'Отменено' };
    let phaseText = statusNames[job.status] || job.status;
    if (job.phase === 'albums') phaseText = 'Создаю альбомы';
    $('job-sub').textContent = `${phaseText}: ${job.done} из ${total}` + (job.current ? ` · сейчас: ${job.current}` : '');
    $('job-chip-done').textContent = `${job.done} / ${total}`;
    $('job-chip-success').textContent = `Успешно: ${job.success}`;
    $('job-chip-failed').textContent = `Ошибки: ${job.failed}`;
    $('job-chip-skipped').textContent = `Пропущено: ${job.skipped}`;
    $('job-chip-failed').className = `chip ${job.failed ? 'error' : ''}`;
    $('job-chip-success').className = `chip ${job.success ? 'success' : ''}`;
    $('job-chip-skipped').className = `chip ${job.skipped ? 'primary' : ''}`;
    renderAlbums(job);
    const results = (job.results || []).slice(-40).reverse();
    $('job-results').innerHTML = results.map(renderResultRow).join('');
}

function startJobPolling(jobId) {
    if (state.jobPollTimer) clearInterval(state.jobPollTimer);
    state.jobPollTimer = setInterval(() => pollJob(jobId), 1000);
    pollJob(jobId);
}

async function pollJob(jobId) {
    try {
        const response = await fetch(`/api/jobs/${jobId}`);
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || 'Задание не найдено');
        renderJob(data.job);
        if (['done', 'error', 'cancelled'].includes(data.job.status)) {
            clearInterval(state.jobPollTimer);
            state.jobPollTimer = null;
            state.activeJobId = null;
            $('path-upload-btn').disabled = false;
            $('job-card').hidden = false;
            const job = data.job;
            if (job.status === 'done') {
                const albums = job.albums || [];
                const albumsText = albums.length ? `, альбомов: ${albums.length}` : '';
                showSnackbar(`Загрузка завершена: успешно ${job.success}, ошибок ${job.failed}, пропущено ${job.skipped}${albumsText}`);
            } else if (job.status === 'cancelled') showSnackbar('Загрузка отменена');
            loadHistory();
        }
    } catch (error) {
        clearInterval(state.jobPollTimer);
        state.jobPollTimer = null;
        $('path-upload-btn').disabled = false;
        showSnackbar(error.message, 'error');
    }
}

async function cancelJob() {
    if (!state.activeJobId) return;
    await fetch(`/api/jobs/${state.activeJobId}/cancel`, { method: 'POST' }).catch(() => {});
}

/* ------------------------------------------------------------------------- */
/* Нативные диалоги Windows                                                  */
/* ------------------------------------------------------------------------- */

async function pickNativePath(url, inputId, buttonId, busyText) {
    const button = buttonId ? $(buttonId) : null;
    const input = inputId ? $(inputId) : null;
    const original = button ? button.innerHTML : '';
    if (button) { button.disabled = true; button.textContent = busyText; }
    let resultPath = '';
    try {
        const response = await fetch(url, { method: 'POST' });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        if (data.path) { resultPath = data.path; if (input) input.value = data.path; }
    } catch (error) {
        showSnackbar(`Не удалось открыть окно выбора: ${error.message}`, 'error');
    } finally {
        if (button) { button.disabled = false; button.innerHTML = original; }
    }
    return resultPath;
}

async function pickFolder() {
    const p = await pickNativePath('/api/dialog/select-folder', 'pc-path', 'pc-pick-btn', 'Открываю окно...');
    if (p) await loadPcTree(p);
}

/* ------------------------------------------------------------------------- */
/* Reusable TreeWidget (для ПК путей и для Файлов+ZIP)                        */
/* ========================================================================= */

class TreeWidget {
    constructor(hostId, opts) {
        this.host = $(hostId);
        this.opts = Object.assign({ hideSyntheticRoot: false, showPanel: true }, opts || {});
        this.nodes = {};
        this.rootId = null;
        this.nextId = 1;
        this.synthetic = true;
        this.filter = '';
        this.onChange = null;
        this._buildShell();
    }

    _buildShell() {
        this.panel = document.createElement('div');
        this.panel.className = 'tree-panel';
        this.panel.hidden = true;
        this.panel.innerHTML = `
            <div class="tree-toolbar">
                <input type="text" class="tree-filter tw-filter" placeholder="Фильтр по имени..." autocomplete="off">
                <div class="tree-tools">
                    <button type="button" class="tree-tool-btn" data-act="expand">Развернуть</button>
                    <button type="button" class="tree-tool-btn" data-act="collapse">Свернуть</button>
                    <button type="button" class="tree-tool-btn" data-act="all">Все ✓</button>
                    <button type="button" class="tree-tool-btn" data-act="none">Снять</button>
                    ${this.opts.hideSyntheticRoot ? '<button type="button" class="tree-tool-btn" data-act="clear">Очистить</button>' : '<button type="button" class="tree-tool-btn" data-act="close" title="Скрыть дерево">✕</button>'}
                </div>
            </div>
            <div class="tree-summary tw-summary"></div>
            <div class="tree-scroll">
                <div class="tree-header"><span>Название</span><span title="Избранное">★</span><span title="В Архив">Архив</span><span>Размер</span><span>Дата</span></div>
                <div class="tree-body tw-body"></div>
            </div>`;
        this.host.appendChild(this.panel);
        this.bodyEl = this.panel.querySelector('.tw-body');
        this.summaryEl = this.panel.querySelector('.tw-summary');

        this.panel.querySelector('.tw-filter').addEventListener('input', (e) => { this.filter = e.target.value; this.render(); });
        this.panel.querySelectorAll('[data-act]').forEach((btn) => {
            btn.addEventListener('click', () => {
                const act = btn.dataset.act;
                if (act === 'expand') Object.values(this.nodes).forEach((n) => { if (n.type === 'dir') n.expanded = true; });
                if (act === 'collapse') Object.values(this.nodes).forEach((n) => { if (n.type === 'dir') n.expanded = (n.id === this.rootId); });
                if (act === 'all') Object.values(this.nodes).forEach((n) => { n.checked = true; });
                if (act === 'none') Object.values(this.nodes).forEach((n) => { n.checked = false; });
                if (act === 'close' || act === 'clear') { this.clear(); return; }
                this.render();
            });
        });

        this.bodyEl.addEventListener('click', (e) => {
            const caret = e.target.closest('[data-toggle]');
            if (caret) { const n = this.nodes[Number(caret.dataset.toggle)]; if (n) { n.expanded = !n.expanded; this.render(); } }
        });
        this.bodyEl.addEventListener('change', (e) => {
            const t = e.target;
            const id = Number(t.dataset.id);
            if (!id || !this.nodes[id]) return;
            if (t.classList.contains('cb-check')) this._setSubtree(id, 'checked', t.checked);
            if (t.classList.contains('cb-fav')) this._setSubtree(id, 'fav', t.checked);
            if (t.classList.contains('cb-arc')) this._setSubtree(id, 'arc', t.checked);
            this.render();
        });
    }

    clear() {
        this.nodes = {};
        this.rootId = null;
        this.nextId = 1;
        this.filter = '';
        this.panel.querySelector('.tw-filter').value = '';
        this.panel.hidden = true;
        if (this.onChange) this.onChange(0);
    }

    _makeNode(raw, parentId, depth, opts = {}) {
        const id = this.nextId++;
        const parent = parentId ? this.nodes[parentId] : null;
        const type = raw.type || 'file';
        const favDef = Boolean(opts.defaultFav);
        const arcDef = Boolean(opts.defaultArc);
        let albumHint = raw.albumHint || '';
        if (type === 'file' && !albumHint) {
            if (parent && !parent.synthetic && !parent.isZip) albumHint = parent.name;
            else albumHint = opts.fallbackAlbum || '';
        }
        const entry = {
            id, parentId, depth, type,
            name: raw.name || '',
            path: raw.path || '',
            source: raw.source || opts.source || 'pc',
            file: opts.file || null,
            workspaceId: raw.workspaceId || opts.workspaceId || null,
            albumHint,
            isZip: Boolean(raw.isZip),
            size: raw.size || 0,
            fileCount: raw.file_count || 0,
            created: raw.created || raw.mtime || 0,
            mtime: raw.mtime || raw.created || 0,
            synthetic: Boolean(raw.synthetic),
            childIds: [],
            expanded: raw.expanded !== undefined ? raw.expanded : (opts.expandDepth !== undefined ? depth < opts.expandDepth : depth < 2),
            checked: true,
            fav: favDef,
            arc: arcDef,
            _c: true, _ci: false, _f: favDef, _fi: false, _a: arcDef, _ai: false,
        };
        this.nodes[id] = entry;
        (raw.children || []).forEach((ch) => {
            const cid = this._makeNode(ch, id, depth + 1, opts);
            entry.childIds.push(cid);
        });
        return id;
    }

    // Полная замена дерева серверным JSON (корень — сама папка/файл, либо синтетический корень)
    setServerTree(rootJson, opts = {}) {
        this.nodes = {};
        this.nextId = 1;
        this.synthetic = Boolean(opts.syntheticRoot);
        const raw = this.synthetic
            ? { type: 'dir', name: '__root__', synthetic: true, children: rootJson ? [rootJson] : [] }
            : rootJson;
        this.rootId = this._makeNode(raw, null, 0, Object.assign({ source: 'pc' }, opts));
        this.filter = '';
        this.panel.querySelector('.tw-filter').value = '';
        this.panel.hidden = false;
        this.render();
    }

    // Возвращает id синтетического корня (создаёт или очищает при необходимости)
    ensureSyntheticRoot() {
        if (this.rootId && this.synthetic && this.nodes[this.rootId]) {
            this.panel.hidden = false;
            return this.rootId;
        }
        this.nodes = {};
        this.nextId = 1;
        this.synthetic = true;
        this.rootId = this._makeNode(
            { type: 'dir', name: '__root__', synthetic: true, children: [] },
            null, 0, { source: 'browser' },
        );
        this.panel.hidden = false;
        return this.rootId;
    }

    appendSubtree(raw, parentId, opts = {}) {
        const parent = this.nodes[parentId];
        const id = this._makeNode(raw, parentId, (parent ? parent.depth : 0) + 1, opts);
        parent.childIds.push(id);
        return id;
    }

    // Добавление браузерных File-объектов (не ZIP)
    addBrowserFiles(fileEntries, defaults = {}) {
        const rootId = this.ensureSyntheticRoot();
        const dirByPath = new Map();
        dirByPath.set('', rootId);
        const opts = { source: 'browser', defaultFav: defaults.fav, defaultArc: defaults.arc };

        fileEntries.forEach(({ file, relPath }) => {
            const cleanRel = (relPath || file.name).replace(/^\/+/, '').replace(/\\/g, '/');
            const segs = cleanRel.split('/').filter(Boolean);
            const fileName = segs.pop() || file.name;
            let parentId = rootId;
            let prefix = '';
            segs.forEach((seg) => {
                prefix = prefix ? `${prefix}/${seg}` : seg;
                if (!dirByPath.has(prefix)) {
                    dirByPath.set(prefix, this.appendSubtree({ type: 'dir', name: seg }, parentId, opts));
                }
                parentId = dirByPath.get(prefix);
            });
            const ts = (file.lastModified || Date.now()) / 1000;
            const id = this._makeNode(
                { type: 'file', name: fileName, size: file.size, created: ts, mtime: ts },
                parentId, this.nodes[parentId].depth + 1, opts,
            );
            this.nodes[parentId].childIds.push(id);
            this.nodes[id].file = file;
        });
        this.panel.hidden = false;
        this.render();
    }

    _setSubtree(id, key, value) {
        const n = this.nodes[id];
        if (!n) return;
        if (key === 'checked') n.checked = value;
        if (key === 'fav') n.fav = value;
        if (key === 'arc') n.arc = value;
        n.childIds.forEach((cid) => this._setSubtree(cid, key, value));
    }

    _recalc(n) {
        if (n.type === 'file') {
            n._c = Boolean(n.checked); n._ci = false;
            n._f = Boolean(n.fav); n._fi = false;
            n._a = Boolean(n.arc); n._ai = false;
            return n;
        }
        const ch = n.childIds.map((cid) => this._recalc(this.nodes[cid]));
        const total = ch.length;
        const cC = ch.filter((c) => c._c).length, ciC = ch.filter((c) => c._ci).length;
        n._c = total > 0 && cC === total && ciC === 0; n._ci = !n._c && (cC > 0 || ciC > 0);
        const fC = ch.filter((c) => c._f).length, fiC = ch.filter((c) => c._fi).length;
        n._f = total > 0 && fC === total && fiC === 0; n._fi = !n._f && (fC > 0 || fiC > 0);
        const aC = ch.filter((c) => c._a).length, aiC = ch.filter((c) => c._ai).length;
        n._a = total > 0 && aC === total && aiC === 0; n._ai = !n._a && (aC > 0 || aiC > 0);
        return n;
    }

    getSelectedFiles() {
        return Object.values(this.nodes).filter((n) => n.type === 'file' && n.checked);
    }

    render() {
        if (!this.rootId || !this.nodes[this.rootId]) return;
        const root = this.nodes[this.rootId];
        this._recalc(root);
        const selected = this.getSelectedFiles();
        const totalSize = selected.reduce((s, n) => s + (n.size || 0), 0);
        const dates = selected.map((n) => n.created || 0).filter(Boolean);
        const d1 = dates.length ? new Date(Math.min(...dates) * 1000).toLocaleDateString('ru-RU') : '—';
        const d2 = dates.length ? new Date(Math.max(...dates) * 1000).toLocaleDateString('ru-RU') : '—';
        this.summaryEl.innerHTML = `
            <span>Выбрано файлов: <b>${selected.length}</b></span>
            <span>Размер: <b>${formatBytes(totalSize)}</b></span>
            <span>Даты: <b>${d1} — ${d2}</b></span>
            <span>★: <b>${selected.filter((n) => n.fav).length}</b></span>
            <span>Архив: <b>${selected.filter((n) => n.arc).length}</b></span>`;

        const filter = this.filter.trim().toLowerCase();
        const cache = {};
        const matches = (id) => {
            if (!filter) return true;
            if (id in cache) return cache[id];
            const n = this.nodes[id];
            cache[id] = n.name.toLowerCase().includes(filter) || n.childIds.some(matches);
            return cache[id];
        };
        const visible = [];
        const collect = (id) => {
            if (!matches(id) || visible.length > 4000) return;
            const n = this.nodes[id];
            if (!n.synthetic) visible.push(n);
            if (n.type === 'dir' && (n.expanded || filter || n.synthetic)) n.childIds.forEach(collect);
        };
        collect(this.rootId);

        if (!visible.length) {
            this.bodyEl.innerHTML = `<div class="empty-state">Ничего не найдено${filter ? ' по фильтру' : ' (нет медиафайлов)'}</div>`;
        } else {
            const scrollTop = this.bodyEl.scrollTop;
            this.bodyEl.innerHTML = visible.map((n) => {
                const isDir = n.type === 'dir';
                const isVideo = /\.(mp4|mov|m4v|mkv|avi|3gp|webm|mts|m2ts)$/i.test(n.name);
                const indentPx = Math.max(0, Math.min(n.depth - (root.synthetic ? 1 : 0), 18)) * 14;
                const cb = (cls, c, ind, title) => `<input type="checkbox" class="${cls}" data-id="${n.id}" ${c ? 'checked' : ''} ${ind ? 'data-ind="1"' : ''} title="${title}">`;
                return `<div class="tree-row">
                    <div class="tree-name" style="padding-left:${indentPx}px" title="${escapeHtml(n.path || n.name)}">
                        ${isDir ? `<button type="button" class="tree-caret" data-toggle="${n.id}">${(n.expanded || filter) ? '▾' : '▸'}</button>` : '<span class="tree-caret-space"></span>'}
                        ${cb('cb-check', n._c, n._ci, 'Загружать')}
                        <span class="tree-icon">${icon(isDir ? 'folder' : (isVideo ? 'video' : 'photo'), 'sm')}</span>
                        <span class="tree-name-text">${escapeHtml(n.name)}</span>
                        ${isDir ? `<span class="tree-count">${n.fileCount || ''}</span>` : ''}
                    </div>
                    ${cb('cb-fav', n._f, n._fi, 'В избранное (папка — все вложенные)')}
                    ${cb('cb-arc', n._a, n._ai, 'В Архив (папка — все вложенные)')}
                    <span class="tree-size">${formatBytes(n.size)}</span>
                    <span class="tree-date" title="Дата: ${escapeHtml(formatDate(n.created))}">${formatDateShort(n.created)}</span>
                </div>`;
            }).join('');
            this.bodyEl.querySelectorAll('input[data-ind="1"]').forEach((el) => { el.indeterminate = true; });
            this.bodyEl.scrollTop = scrollTop;
        }
        if (this.onChange) this.onChange(selected.length);
    }
}

/* ------------------------------------------------------------------------- */
/* PC-вкладка: путь, скан, дерево, загрузка                                   */
/* ------------------------------------------------------------------------- */

const pcTree = new TreeWidget('pc-tree-host', { hideSyntheticRoot: false });
pcTree.onChange = (count) => {
    $('path-upload-label').textContent = pcTree.rootId ? `Загрузить выбранное (${count})` : 'Загрузить папку';
    $('path-upload-btn').disabled = Boolean(pcTree.rootId) && count === 0;
};

function scanBanner(text, kind = '') {
    const cls = kind === 'error' ? 'info-banner error' : (kind === 'warning' ? 'info-banner warning' : 'info-banner');
    $('scan-info').innerHTML = `<div class="${cls}">${icon(kind === 'error' ? 'error' : 'check', 'sm')}<div>${text}</div></div>`;
}

async function loadPcTree(path) {
    scanBanner('Сканирую дерево папки...');
    try {
        const response = await fetch('/api/fs/tree', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ path, media_type: $('pc-media-type').value }),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || 'Ошибка построения дерева');
        $('pc-path').value = data.root_path || path;
        pcTree.setServerTree(data.root, { source: 'pc' });
        $('scan-info').innerHTML = '';
        if (data.truncated) scanBanner('Дерево показано частично (слишком много элементов).', 'warning');
        pcTree.panel.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    } catch (error) {
        pcTree.clear();
        $('path-upload-label').textContent = 'Загрузить папку';
        $('path-upload-btn').disabled = false;
        scanBanner(escapeHtml(error.message), 'error');
    }
}

function initPathOptions() {
    const modeSelect = $('pc-album-mode');
    const nameInput = $('pc-album-name');
    const update = () => {
        const single = modeSelect.value === 'single';
        nameInput.disabled = !single;
        nameInput.placeholder = single ? 'По умолчанию — имя папки' : 'Не используется';
        if (!single) nameInput.value = '';
    };
    modeSelect.addEventListener('change', update);
    update();
}

async function scanPath() {
    if (!requireAuth()) return;
    const path = $('pc-path').value.trim();
    if (!path) { scanBanner('Укажите путь к папке или файлу на компьютере', 'error'); return; }
    scanBanner('Сканирую папку...');
    try {
        const response = await fetch('/api/scan', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ path, recursive: $('pc-recursive').checked, media_type: $('pc-media-type').value }),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || 'Ошибка сканирования');
        if (data.count === 0) { scanBanner('В этой папке не найдено поддерживаемых фото или видео выбранного типа.', 'warning'); return; }
        const sizeText = data.total_size !== null ? ` · объём ${formatBytes(data.total_size)}` : '';
        const sample = data.sample && data.sample.length ? `<div class="field-hint">Например: ${data.sample.map(escapeHtml).join(', ')}</div>` : '';
        scanBanner(`Найдено файлов: <b>${data.count}</b>${sizeText}${sample}`);
    } catch (error) { scanBanner(escapeHtml(error.message), 'error'); }
}

async function uploadPath() {
    if (!requireAuth()) return;
    const path = $('pc-path').value.trim();
    let items = null;
    if (pcTree.rootId && !pcTree.panel.hidden) {
        const selected = pcTree.getSelectedFiles();
        if (!selected.length) { scanBanner('В дереве не отмечено ни одного файла', 'error'); return; }
        items = selected.map((n) => ({ path: n.path, archive: Boolean(n.arc), favorite: Boolean(n.fav) }));
    } else if (!path) {
        scanBanner('Укажите путь к папке или файлу на компьютере', 'error'); return;
    }
    const button = $('path-upload-btn');
    button.disabled = true;
    try {
        const payload = {
            recursive: $('pc-recursive').checked,
            skip_uploaded: $('pc-skip').checked,
            media_type: $('pc-media-type').value,
            workers: parseInt($('pc-workers').value, 10) || 3,
            album_mode: $('pc-album-mode').value,
            album_name: $('pc-album-name').value.trim() || null,
            archive: $('pc-archive').checked,
            favorite: $('pc-favorite').checked,
        };
        if (items) payload.items = items; else payload.path = path;
        const response = await fetch('/api/upload/path', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || 'Не удалось запустить загрузку');
        state.activeJobId = data.job.id;
        $('job-card').hidden = false;
        $('job-title').textContent = items ? 'Загрузка выбранного из дерева (ПК)' : 'Загрузка папки';
        $('job-sub').textContent = `Файлов в очереди: ${data.job.total} · потоков: ${data.job.workers}`;
        $('job-albums').innerHTML = '';
        $('job-chip-albums').hidden = true;
        $('job-results').innerHTML = '';
        $('job-card').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        startJobPolling(data.job.id);
    } catch (error) {
        scanBanner(escapeHtml(error.message), 'error');
        button.disabled = false;
    }
}

/* ------------------------------------------------------------------------- */
/* Вкладка «Файлы и ZIP» — drag&drop папок/ZIP, дерево, объединённая загрузка  */
/* ------------------------------------------------------------------------- */

let filesUploading = false;
const filesTree = new TreeWidget('files-tree-host', { hideSyntheticRoot: true });

function filesInfo(text, kind = '') {
    const cls = kind === 'error' ? 'info-banner error' : (kind === 'warning' ? 'info-banner warning' : 'info-banner');
    $('files-info').innerHTML = `<div class="${cls}">${icon(kind === 'error' ? 'error' : 'check', 'sm')}<div>${text}</div></div>`;
}

filesTree.onChange = (count) => {
    const btn = $('files-upload-btn');
    btn.disabled = filesUploading || count === 0;
    $('files-upload-label').textContent = count ? `Загрузить выбранное (${count})` : 'Загрузить';
};

const isZipFile = (f) => /\.zip$/i.test(f.name) || f.type === 'application/zip' || f.type === 'application/x-zip-compressed';
const isMediaName = (name) => /\.(jpe?g|png|gif|bmp|webp|heic|heif|tiff?|avif|mp4|mov|m4v|mkv|avi|3gp|webm|mts|m2ts)$/i.test(name);

function readAllDirEntries(dirEntry) {
    return new Promise((resolve, reject) => {
        const reader = dirEntry.createReader();
        const all = [];
        const readBatch = () => {
            reader.readEntries((batch) => {
                if (!batch || !batch.length) { resolve(all); return; }
                all.push(...batch);
                readBatch();
            }, reject);
        };
        readBatch();
    });
}

async function collectEntryItems(entry, out) {
    if (entry.isFile) {
        await new Promise((resolve) => entry.file((file) => {
            if (isZipFile(file) || isMediaName(file.name) || (file.type && (file.type.startsWith('image/') || file.type.startsWith('video/')))) {
                out.push({ file, relPath: (entry.fullPath || '').replace(/^\/+/, '') || file.name });
            }
            resolve();
        }, () => resolve()));
    } else if (entry.isDirectory) {
        try {
            const children = await readAllDirEntries(entry);
            for (const child of children) await collectEntryItems(child, out);
        } catch (e) { /* пропускаем недоступную папку */ }
    }
}

async function entriesFromDataTransfer(dt) {
    const items = dt.items ? Array.from(dt.items) : [];
    const entries = [];
    for (const item of items) {
        if (item.kind && item.kind !== 'file') continue;
        if (item.webkitGetAsEntry) {
            const entry = item.webkitGetAsEntry();
            if (entry) entries.push(entry);
        }
    }
    if (entries.length) {
        const out = [];
        for (const entry of entries) await collectEntryItems(entry, out);
        return out;
    }
    return Array.from(dt.files || []).map((f) => ({ file: f, relPath: f.webkitRelativePath || f.name }));
}

async function addToFilesTreeFromEntries(entries) {
    const zipFiles = [];
    const mediaEntries = [];
    entries.forEach((item) => {
        if (isZipFile(item.file)) zipFiles.push(item.file);
        else if (isMediaName(item.file.name) || (item.file.type && (item.file.type.startsWith('image/') || item.file.type.startsWith('video/')))) mediaEntries.push(item);
    });
    const defaults = { fav: $('files-favorite').checked, arc: $('files-archive').checked };
    if (mediaEntries.length) filesTree.addBrowserFiles(mediaEntries, defaults);

    for (const zipFile of zipFiles) {
        filesInfo(`Распаковываю ZIP «${escapeHtml(zipFile.name)}» (${formatBytes(zipFile.size)}) для показа в дереве...`);
        try {
            const fd = new FormData();
            fd.append('file', zipFile);
            fd.append('media_type', 'all');
            const response = await fetch('/api/zip/prepare-upload', { method: 'POST', body: fd });
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
            // Добавляем распакованное дерево ZIP в filesTree под его именем
            _mergeZipTreeIntoFilesTree(data);
            filesInfo(`ZIP «${escapeHtml(data.name)}» распакован: файлов внутри ${data.file_count}. Отметьте нужные галочками и нажмите «Загрузить выбранное».`);
        } catch (error) {
            filesInfo(`Ошибка ZIP «${escapeHtml(zipFile.name)}»: ${escapeHtml(error.message)}`, 'error');
        }
    }
    if (!zipFiles.length) {
        filesInfo(`Добавлено в дерево файлов: ${mediaEntries.length}. Можно отметить нужные галочками или добавить ещё перетаскиванием.`);
    }
}

function _mergeZipTreeIntoFilesTree(data) {
    const rootId = filesTree.ensureSyntheticRoot();
    const arcDef = $('files-archive').checked;
    const favDef = $('files-favorite').checked;
    const zipDirId = filesTree.appendSubtree({
        type: 'dir',
        name: `${data.name} (ZIP)`,
        isZip: true,
        size: data.root.size || 0,
        file_count: data.root.file_count || data.file_count || 0,
        created: data.root.created || 0,
        mtime: data.root.mtime || 0,
        expanded: true,
    }, rootId, { source: 'pc', workspaceId: data.workspace_id, defaultFav: favDef, defaultArc: arcDef });

    const childOpts = {
        source: 'pc',
        workspaceId: data.workspace_id,
        defaultFav: favDef,
        defaultArc: arcDef,
        fallbackAlbum: data.name,
        expandDepth: 5,
    };
    const topChildren = data.root.type === 'dir' ? (data.root.children || []) : [data.root];
    topChildren.forEach((ch) => {
        const cid = filesTree.appendSubtree(ch, zipDirId, childOpts);
        filesTree.nodes[cid].expanded = true;
    });
    filesTree.render();
}

async function addPcPathToFilesTree(path) {
    const clean = (path || '').trim();
    if (!clean) { filesInfo('Укажите путь к папке, файлу или ZIP', 'warning'); return; }
    try {
        filesInfo(`Загружаю дерево для пути ${escapeHtml(clean)}...`);
        if (/\.zip$/i.test(clean)) {
            const response = await fetch('/api/zip/prepare', {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ path: clean, media_type: 'all' }),
            });
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || 'Ошибка ZIP');
            _mergeZipTreeIntoFilesTree(data);
            filesInfo(`ZIP «${escapeHtml(data.name)}» добавлен в дерево: файлов ${data.file_count}.`);
        } else {
            const response = await fetch('/api/fs/tree', {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ path: clean, media_type: 'all' }),
            });
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || 'Ошибка дерева');
            // Мержим папку/файл как верхнеуровневый узел в filesTree
            _mergePcTreeIntoFilesTree(data.root);
            filesInfo(`Путь «${escapeHtml(clean)}» добавлен в дерево. Отметьте нужные галочками.`);
        }
        $('files-pc-path').value = '';
    } catch (error) {
        filesInfo(escapeHtml(error.message), 'error');
    }
}

function _mergePcTreeIntoFilesTree(rootJson) {
    const rootId = filesTree.ensureSyntheticRoot();
    filesTree.appendSubtree(rootJson, rootId, {
        source: 'pc',
        defaultFav: $('files-favorite').checked,
        defaultArc: $('files-archive').checked,
        fallbackAlbum: rootJson.type === 'dir' ? rootJson.name : '',
        expandDepth: 5,
    });
    filesTree.render();
}

async function uploadSingleBrowserItem(item, albumName) {
    const fd = new FormData();
    fd.append('file', item.file);
    fd.append('original_name', item.name);
    fd.append('last_modified', String(item.file.lastModified || Date.now()));
    fd.append('archive', item.archive ? '1' : '0');
    fd.append('favorite', item.favorite ? '1' : '0');
    if (albumName) fd.append('album_name', albumName);
    const response = await fetch('/api/upload', { method: 'POST', body: fd });
    let data = {};
    try { data = await response.json(); } catch (e) { /* ignore */ }
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    return data;
}

async function uploadFilesTab() {
    if (!requireAuth()) return;
    const selected = filesTree.getSelectedFiles();
    if (!selected.length) { filesInfo('Отметьте хотя бы один файл галочкой в дереве.', 'warning'); return; }

    const albumMode = $('files-album-mode').value;
    const albumInput = $('files-album-name').value.trim();
    const workers = Math.max(1, Math.min(8, parseInt($('files-workers').value, 10) || 3));
    const skip = $('files-skip').checked;
    const defaultAlbumFallback = albumInput || 'Files';

    const pcItems = [];
    const browserItems = [];
    const workspaceIds = new Set();

    selected.forEach((n) => {
        let albumName = '';
        if (albumMode === 'single') albumName = defaultAlbumFallback;
        else if (albumMode === 'per_folder') albumName = n.albumHint || albumInput || 'Files';

        if (n.source === 'pc') {
            pcItems.push({ path: n.path, archive: Boolean(n.arc), favorite: Boolean(n.fav), album_name: albumName });
            if (n.workspaceId) workspaceIds.add(n.workspaceId);
        } else {
            browserItems.push({ item: n, albumName });
        }
    });

    filesUploading = true;
    $('files-upload-btn').disabled = true;
    $('files-browser-results').innerHTML = '';

    const tasks = [];

    // 1. Файлы по путям на сервере (включая распакованные ZIP) — через фоновое задание
    if (pcItems.length) {
        tasks.push((async () => {
            const response = await fetch('/api/upload/path', {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    items: pcItems, workers, album_mode: albumMode,
                    album_name: albumInput || 'Files', skip_uploaded: skip,
                    archive: false, favorite: false,
                    workspace_ids: Array.from(workspaceIds),
                }),
            });
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || 'Не удалось запустить загрузку путей');
            state.activeJobId = data.job.id;
            $('job-card').hidden = false;
            $('job-title').textContent = 'Загрузка выбранного (пути и ZIP)';
            $('job-sub').textContent = `Файлов в очереди: ${data.job.total} · потоков: ${data.job.workers}`;
            $('job-albums').innerHTML = '';
            $('job-chip-albums').hidden = true;
            $('job-results').innerHTML = '';
            startJobPolling(data.job.id);
        })());
    }

    // 2. Браузерные File-объекты — через /api/upload с малым параллелизмом
    if (browserItems.length) {
        tasks.push((async () => {
            let done = 0;
            const results = [];
            $('files-browser-progress').hidden = false;
            $('files-browser-fill').style.width = '0%';
            $('files-browser-text').textContent = `Загрузка файлов из браузера: 0 / ${browserItems.length}`;
            const queue = browserItems.slice();
            const concurrency = Math.min(workers, 4);

            async function workerLoop() {
                while (queue.length) {
                    const entry = queue.shift();
                    if (!entry) break;
                    try {
                        const res = await uploadSingleBrowserItem(entry.item, entry.albumName);
                        results.push({ file_name: entry.item.name, success: true, size: entry.item.size, archived: res.archived, favorited: res.favorited, album: entry.albumName });
                    } catch (error) {
                        results.push({ file_name: entry.item.name, success: false, error: error.message, size: entry.item.size });
                    }
                    done++;
                    $('files-browser-fill').style.width = `${Math.round(done / browserItems.length * 100)}%`;
                    $('files-browser-text').textContent = `Файлы из браузера: ${done} / ${browserItems.length}`;
                    $('files-browser-results').innerHTML = results.map(renderResultRow).join('');
                }
            }
            await Promise.all(Array.from({ length: Math.min(concurrency, browserItems.length) }, workerLoop));
            loadHistory();
            const ok = results.filter((r) => r.success).length;
            filesInfo(`Браузерные файлы обработаны: успешно ${ok}, ошибок ${results.length - ok}${pcItems.length ? '. Задание по путям идёт ниже.' : '.'}`);
        })());
    }

    try {
        await Promise.all(tasks);
        if (!browserItems.length) filesInfo('Задание запущено — смотрите прогресс в карточке ниже.');
        showSnackbar('Загрузка запущена');
    } catch (error) {
        filesInfo(escapeHtml(error.message), 'error');
        showSnackbar(error.message, 'error');
    } finally {
        filesUploading = false;
        $('files-upload-btn').disabled = filesTree.getSelectedFiles().length === 0;
    }
}

function initFilesTab() {
    const dropZone = $('drop-zone');
    ['dragenter', 'dragover', 'dragleave', 'drop'].forEach((name) => {
        dropZone.addEventListener(name, (e) => { e.preventDefault(); e.stopPropagation(); });
    });
    ['dragenter', 'dragover'].forEach((name) => dropZone.addEventListener(name, () => dropZone.classList.add('drag-over')));
    ['dragleave', 'drop'].forEach((name) => dropZone.addEventListener(name, () => dropZone.classList.remove('drag-over')));
    dropZone.addEventListener('drop', async (e) => {
        const entries = await entriesFromDataTransfer(e.dataTransfer);
        if (!requireAuth()) return;
        if (entries.length) await addToFilesTreeFromEntries(entries);
    });

    $('files-pick-files-btn').addEventListener('click', (e) => { e.stopPropagation(); $('file-input').click(); });
    $('files-pick-folder-btn').addEventListener('click', (e) => { e.stopPropagation(); $('dir-input').click(); });
    $('file-input').addEventListener('change', async (e) => {
        const files = Array.from(e.target.files || []);
        e.target.value = '';
        if (!requireAuth()) return;
        await addToFilesTreeFromEntries(files.map((f) => ({ file: f, relPath: f.webkitRelativePath || f.name })));
    });
    $('dir-input').addEventListener('change', async (e) => {
        const files = Array.from(e.target.files || []);
        e.target.value = '';
        if (!requireAuth()) return;
        await addToFilesTreeFromEntries(files.map((f) => ({ file: f, relPath: f.webkitRelativePath || f.name })));
    });

    $('files-pc-add-path-btn').addEventListener('click', () => addPcPathToFilesTree($('files-pc-path').value));
    $('files-pc-pick-folder-btn').addEventListener('click', async () => {
        const p = await pickNativePath('/api/dialog/select-folder', null, 'files-pc-pick-folder-btn', 'Открываю...');
        if (p) addPcPathToFilesTree(p);
    });
    $('files-pc-pick-zip-btn').addEventListener('click', async () => {
        const p = await pickNativePath('/api/dialog/select-zip', null, 'files-pc-pick-zip-btn', 'Открываю...');
        if (p) addPcPathToFilesTree(p);
    });

    const modeSelect = $('files-album-mode');
    const nameInput = $('files-album-name');
    modeSelect.addEventListener('change', () => {
        const single = modeSelect.value === 'single';
        nameInput.disabled = !single;
        nameInput.placeholder = single ? 'Например Files' : 'Имя альбома';
        if (filesTree.rootId) filesTree.render();
    });

    $('files-upload-btn').addEventListener('click', uploadFilesTab);
    $('files-clear-btn').addEventListener('click', () => { filesTree.clear(); filesInfo(''); $('files-info').innerHTML = ''; $('files-browser-results').innerHTML = ''; $('files-browser-progress').hidden = true; });
}

/* ------------------------------------------------------------------------- */
/* История                                                                   */
/* ------------------------------------------------------------------------- */

async function loadHistory() {
    try {
        const response = await fetch('/api/history');
        const data = await response.json();
        const stats = data.stats || {};
        $('stat-success').textContent = stats.success || 0;
        $('stat-bytes').textContent = formatBytes(stats.bytes_uploaded || 0);
        $('stat-errors').textContent = stats.errors || 0;
        const recent = data.recent || [];
        const list = $('history-list');
        if (!recent.length) {
            $('history-stats').textContent = 'Пока ничего не загружено';
            list.innerHTML = `<div class="empty-state">${icon('history')}<div>Здесь появится история загрузок</div></div>`;
            return;
        }
        $('history-stats').textContent = `Успешно: ${stats.success || 0} · ошибок: ${stats.errors || 0} · объём: ${formatBytes(stats.bytes_uploaded || 0)}`;
        list.innerHTML = recent.slice(0, 30).map((item) => renderResultRow({
            file_name: item.name, success: item.status === 'success', size: item.size,
            uploaded_at: item.uploaded_at, error: item.error, archived: item.archived, favorited: item.favorite,
        })).join('');
    } catch (error) { /* игнорируем */ }
}

/* ------------------------------------------------------------------------- */
/* Настройки                                                                 */
/* ------------------------------------------------------------------------- */

let sxPollTimer = null;

function switchSettingsTab(name) {
    $('set-tab-app-btn').classList.toggle('active', name === 'app');
    $('set-tab-sharex-btn').classList.toggle('active', name === 'sharex');
    $('set-panel-app').hidden = name !== 'app';
    $('set-panel-sharex').hidden = name !== 'sharex';
}

async function loadAppSettingsToForm() {
    try {
        const response = await fetch('/api/settings');
        const data = await response.json();
        const app = data.app || {};
        if (app.workers) { $('pc-workers').value = String(app.workers); $('files-workers').value = String(app.workers); }
        if (app.album_mode) { $('pc-album-mode').value = app.album_mode; $('files-album-mode').value = app.album_mode; }
        if (app.media_type) $('pc-media-type').value = app.media_type;
        if (typeof app.recursive === 'boolean') $('pc-recursive').checked = app.recursive;
        if (typeof app.skip_uploaded === 'boolean') { $('pc-skip').checked = app.skip_uploaded; $('files-skip').checked = app.skip_uploaded; }
        if (typeof app.archive === 'boolean') { $('pc-archive').checked = app.archive; $('files-archive').checked = app.archive; }
        if (typeof app.favorite === 'boolean') { $('pc-favorite').checked = app.favorite; $('files-favorite').checked = app.favorite; }
        $('pc-album-mode').dispatchEvent(new Event('change'));
        $('files-album-mode').dispatchEvent(new Event('change'));
    } catch (e) { /* игнорируем */ }
}

function populateSettingsForms(data) {
    const app = data.app || {};
    $('set-workers').value = String(app.workers || 3);
    $('set-album-mode').value = app.album_mode || 'per_folder';
    $('set-media-type').value = app.media_type || 'all';
    $('set-archive').checked = Boolean(app.archive);
    $('set-favorite').checked = Boolean(app.favorite);
    $('set-recursive').checked = app.recursive !== false;
    $('set-skip').checked = app.skip_uploaded !== false;

    const sharex = data.sharex || {};
    const cfg = Object.assign({}, sharex.defaults || {}, sharex.config || {});
    $('sx-server').value = cfg.server || '';
    $('sx-folder').value = cfg.watch_folder || sharex.auto_detected_folder || '';
    $('sx-archive').checked = cfg.archive !== false;
    $('sx-album-from-parent').checked = cfg.album_from_parent !== false;
    $('sx-favorite').checked = Boolean(cfg.favorite);
    $('sx-autostart').checked = Boolean(sharex.autostart);
    $('sx-sync-existing').checked = Boolean(cfg.sync_existing);
    $('sx-album-name').value = cfg.album_name || '';
    renderSharexStatus(sharex);
}

function renderSharexStatus(sharex) {
    const box = $('sharex-status-box');
    const running = Boolean(sharex.running);
    const st = sharex.status || {};
    const cfg = sharex.config || {};
    const kind = running ? 'status status-success' : 'status status-warning';
    const last = st.last_upload ? ` · последний: ${escapeHtml(st.last_upload.file || '')}` : '';
    const err = st.last_error ? `<br>Ошибка: ${escapeHtml(st.last_error)}` : '';
    box.innerHTML = `<div class="${kind}" style="width:100%; margin:0;">
        ${running ? `✅ Помощник работает (PID ${sharex.pid || '?'})` : '⏸ Помощник остановлен'}
        ${sharex.autostart ? ' · автозагрузка Windows вкл.' : ' · автозагрузка выкл.'}<br>
        Папка: ${escapeHtml(cfg.watch_folder || st.watch_folder || '—')}<br>
        Загружено за сессию: ${st.uploaded_this_session || 0} · ошибок за сессию: ${st.errors_this_session || 0}${last}${err}
    </div>`;
}

async function refreshSettingsDialog() {
    const response = await fetch('/api/settings');
    const data = await response.json();
    renderSharexStatus(data.sharex || {});
    return data;
}

function openSettingsDialog() {
    switchSettingsTab('app');
    refreshSettingsDialog().then(populateSettingsForms).catch(() => {});
    if (sxPollTimer) clearInterval(sxPollTimer);
    sxPollTimer = setInterval(() => {
        fetch('/api/settings').then((r) => r.json()).then((data) => renderSharexStatus(data.sharex || {})).catch(() => {});
    }, 5000);
    if (!$('settings-dialog').open) $('settings-dialog').showModal();
}

function closeSettingsDialog() {
    if (sxPollTimer) { clearInterval(sxPollTimer); sxPollTimer = null; }
    if ($('settings-dialog').open) $('settings-dialog').close();
}

async function saveAppSettings() {
    const payload = {
        workers: parseInt($('set-workers').value, 10) || 3,
        album_mode: $('set-album-mode').value,
        media_type: $('set-media-type').value,
        archive: $('set-archive').checked,
        favorite: $('set-favorite').checked,
        recursive: $('set-recursive').checked,
        skip_uploaded: $('set-skip').checked,
    };
    const status = $('app-settings-status');
    try {
        const response = await fetch('/api/settings/app', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        await loadAppSettingsToForm();
        status.textContent = 'Сохранено и применено к формам загрузки';
        status.className = 'manual-status ok';
        showSnackbar('Настройки приложения сохранены');
    } catch (error) { status.textContent = error.message; status.className = 'manual-status err'; }
}

async function saveSharexSettings(resetBaseline = false) {
    const status = $('sharex-settings-status');
    const payload = {
        server: $('sx-server').value.trim(),
        watch_folder: $('sx-folder').value.trim(),
        archive: $('sx-archive').checked,
        album_from_parent: $('sx-album-from-parent').checked,
        favorite: $('sx-favorite').checked,
        album_name: $('sx-album-name').value.trim(),
        sync_existing: resetBaseline ? false : $('sx-sync-existing').checked,
        autostart: $('sx-autostart').checked,
        reset_baseline: resetBaseline,
        ensure_running: true,
    };
    status.textContent = 'Проверяю папку и сохраняю...';
    status.className = 'manual-status';
    try {
        const response = await fetch('/api/settings/sharex', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        renderSharexStatus(data.sharex || {});
        status.textContent = 'Сохранено и применено помощником';
        status.className = 'manual-status ok';
        showSnackbar(resetBaseline ? 'Настройки сохранены: только новые с этого момента' : 'Настройки ShareX сохранены');
    } catch (error) {
        status.textContent = `${error.message} — введите существующий путь к папке ShareX в поле выше и нажмите «Сохранить».`;
        status.className = 'manual-status err';
    }
}

function initSettingsControls() {
    $('settings-btn').addEventListener('click', openSettingsDialog);
    $('settings-close-btn').addEventListener('click', closeSettingsDialog);
    $('settings-dialog').addEventListener('cancel', (e) => { e.preventDefault(); closeSettingsDialog(); });
    $('set-tab-app-btn').addEventListener('click', () => switchSettingsTab('app'));
    $('set-tab-sharex-btn').addEventListener('click', () => switchSettingsTab('sharex'));
    $('save-app-settings-btn').addEventListener('click', saveAppSettings);
    $('save-sharex-settings-btn').addEventListener('click', () => saveSharexSettings(false));
    $('sx-reset-baseline-btn').addEventListener('click', () => saveSharexSettings(true));
    $('sharex-refresh-btn').addEventListener('click', () => refreshSettingsDialog().then(populateSettingsForms).catch(() => {}));
    document.querySelectorAll('[data-sx-action]').forEach((btn) => {
        btn.addEventListener('click', async () => {
            const status = $('sharex-settings-status');
            try {
                const response = await fetch('/api/sharex/bridge/control', {
                    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action: btn.dataset.sxAction }),
                });
                const data = await response.json();
                if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
                renderSharexStatus(data.sharex || {});
                status.textContent = `Команда «${btn.dataset.sxAction}» выполнена`;
                status.className = 'manual-status ok';
            } catch (error) { status.textContent = error.message; status.className = 'manual-status err'; }
        });
    });
}

/* ------------------------------------------------------------------------- */
/* Инициализация                                                             */
/* ------------------------------------------------------------------------- */

document.addEventListener('DOMContentLoaded', async () => {
    initTabs();
    initPathOptions();
    initFilesTab();
    initTreeControlsPc();
    initSettingsControls();
    loadAppSettingsToForm();

    $('theme-toggle-btn').addEventListener('click', () => {
        const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
        applyTheme(next);
        localStorage.setItem('pixel-photos-theme', next);
    });
    $('pc-pick-btn').addEventListener('click', pickFolder);
    $('pc-pick-file-btn').addEventListener('click', async () => {
        const p = await pickNativePath('/api/dialog/select-file', 'pc-path', 'pc-pick-file-btn', 'Открываю...');
        if (p) {
            if (/\.zip$/i.test(p)) {
                document.querySelector('.tab[data-tab="files"]').click();
                addPcPathToFilesTree(p);
            } else {
                loadPcTree(p);
            }
        }
    });
    $('tree-btn').addEventListener('click', () => {
        const path = $('pc-path').value.trim();
        if (!path) { scanBanner('Укажите путь к папке сначала', 'warning'); return; }
        if (/\.zip$/i.test(path)) {
            // Для удобства пути .zip открываем в единой вкладке «Файлы и ZIP»
            $('files-pc-path').value = path;
            document.querySelector('.tab[data-tab="files"]').click();
            addPcPathToFilesTree(path);
            return;
        }
        loadPcTree(path);
    });
    $('scan-btn').addEventListener('click', scanPath);
    $('path-upload-btn').addEventListener('click', uploadPath);
    $('cancel-job-btn').addEventListener('click', cancelJob);
    $('history-refresh-btn').addEventListener('click', loadHistory);
    $('account-chip').addEventListener('click', openLoginDialog);
    $('logout-btn').addEventListener('click', logout);
    $('login-close-btn').addEventListener('click', () => closeLoginDialog(false));
    $('login-browser-btn').addEventListener('click', startBrowserLogin);
    $('oauth-token-btn').addEventListener('click', connectByOauthToken);
    $('auth-data-btn').addEventListener('click', connectByAuthData);
    $('login-dialog').addEventListener('cancel', (e) => { e.preventDefault(); closeLoginDialog(false); });

    const auth = await refreshAuth(true);
    await loadHistory();

    const params = new URLSearchParams(window.location.search);
    if (params.get('login') === '1') openLoginDialog();

    if (auth && auth.browser && ['starting', 'waiting', 'exchanging'].includes(auth.browser.state)) {
        openLoginDialog();
        if (state.browserPollTimer) clearInterval(state.browserPollTimer);
        state.browserPollTimer = setInterval(pollBrowserLogin, 1000);
        pollBrowserLogin();
    }
});

function initTreeControlsPc() {
    $('pc-media-type').addEventListener('change', () => {
        const root = pcTree.rootId ? pcTree.nodes[pcTree.rootId] : null;
        if (root && !pcTree.panel.hidden && root.path) loadPcTree(root.path);
    });
    $('pc-path').addEventListener('input', () => {
        // Если пользователь меняет путь вручную — отключаем старое дерево, чтобы не перепутать
        if (pcTree.rootId && !pcTree.panel.hidden) {
            pcTree.clear(); pcTree.rootId = null;
            $('path-upload-label').textContent = 'Загрузить папку';
            $('path-upload-btn').disabled = false;
        }
    });
}
