/* Pixel Photos — Material Design UI (vanilla JS, без внешних библиотек) */

const state = {
    auth: null,
    selectedFiles: [],
    activeJobId: null,
    jobPollTimer: null,
    browserPollTimer: null,
    uploadingFiles: false,
};

const $ = (id) => document.getElementById(id);

/* ------------------------------------------------------------------------- */
/* Тема (светлая / тёмная)                                                   */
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

let snackbarTimer = null;
function showSnackbar(message, type = '') {
    const el = $('snackbar');
    el.textContent = message;
    el.className = `snackbar show ${type}`;
    clearTimeout(snackbarTimer);
    snackbarTimer = setTimeout(() => { el.className = 'snackbar'; }, 4200);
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
    const chip = $('account-chip');
    const avatar = $('account-avatar');
    const name = $('account-chip-name');
    const sub = $('account-chip-sub');
    const accountCard = $('account-card');

    if (connected) {
        const initial = (email || 'G').trim().charAt(0).toUpperCase();
        avatar.textContent = initial;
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
        $('hero-action').innerHTML = `
            <button class="btn google-btn" id="hero-login-btn" type="button">
                ${icon('google')}<span>Войти через Google</span>
            </button>`;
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
    const dialog = $('login-dialog');
    resetLoginStatus();
    if (!dialog.open) dialog.showModal();
}

function closeLoginDialog(force = false) {
    const dialog = $('login-dialog');
    if (!dialog.open) return;
    const status = $('login-status');
    const isWaiting = !status.hidden && !status.classList.contains('error') && !status.classList.contains('success');
    if (isWaiting && !force) {
        fetch('/api/auth/browser/cancel', { method: 'POST' }).catch(() => {});
    }
    if (state.browserPollTimer) {
        clearInterval(state.browserPollTimer);
        state.browserPollTimer = null;
    }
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
        if (browser.state === 'starting') {
            setLoginStatus('', 'Запускаю Chrome...', browser.message || '', true);
        } else if (browser.state === 'waiting') {
            setLoginStatus('', 'Ожидаю вход в Google', browser.message || 'Войдите в аккаунт в открытом окне Chrome и нажмите «I agree».', true);
        } else if (browser.state === 'exchanging') {
            setLoginStatus('', 'Подключаю аккаунт...', browser.message || 'Обмениваю токен Google на постоянный доступ.', true);
        } else if (browser.state === 'success') {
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
    if (!token) {
        status.textContent = 'Вставьте значение cookie oauth_token';
        status.className = 'manual-status err';
        return;
    }
    status.textContent = 'Подключаю аккаунт...';
    status.className = 'manual-status';
    try {
        const response = await fetch('/api/auth/oauth-token', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ oauth_token: token }),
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
    } catch (error) {
        status.textContent = error.message;
        status.className = 'manual-status err';
    }
}

async function connectByAuthData() {
    const input = $('auth-data-input');
    const status = $('auth-data-status');
    const raw = input.value.trim();
    if (!raw) {
        status.textContent = 'Вставьте auth_data';
        status.className = 'manual-status err';
        return;
    }
    status.textContent = 'Проверяю auth_data...';
    status.className = 'manual-status';
    try {
        const response = await fetch('/api/auth/auth-data', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ auth_data: raw }),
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
    } catch (error) {
        status.textContent = error.message;
        status.className = 'manual-status err';
    }
}

async function logout() {
    if (!confirm('Отключить Google-аккаунт? Сохранённый ключ авторизации будет удалён.')) return;
    try {
        await fetch('/api/auth/logout', { method: 'POST' });
        await refreshAuth();
        showSnackbar('Аккаунт отключён');
    } catch (error) {
        showSnackbar(error.message, 'error');
    }
}

/* ------------------------------------------------------------------------- */
/* Вкладки                                                                   */
/* ------------------------------------------------------------------------- */

function initTabs() {
    document.querySelectorAll('.tab').forEach((tab) => {
        tab.addEventListener('click', () => {
            document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t === tab));
            document.querySelectorAll('.tab-panel').forEach((panel) => {
                panel.classList.toggle('active', panel.id === `tab-${tab.dataset.tab}`);
            });
        });
    });
}

/* ------------------------------------------------------------------------- */
/* Папка на ПК                                                               */
/* ------------------------------------------------------------------------- */

function scanBanner(text, kind = '') {
    const cls = kind === 'error' ? 'info-banner error' : (kind === 'warning' ? 'info-banner warning' : 'info-banner');
    const ic = kind === 'error' ? 'error' : 'check';
    $('scan-info').innerHTML = `<div class="${cls}">${icon(ic, 'sm')}<div>${text}</div></div>`;
}

async function scanPath() {
    if (!requireAuth()) return;
    const path = $('pc-path').value.trim();
    if (!path) {
        scanBanner('Укажите путь к папке или файлу на компьютере', 'error');
        return;
    }
    scanBanner('Сканирую папку...');
    try {
        const response = await fetch('/api/scan', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                path,
                recursive: $('pc-recursive').checked,
                media_type: $('pc-media-type').value,
            }),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || 'Ошибка сканирования');
        if (data.count === 0) {
            scanBanner('В этой папке не найдено поддерживаемых фото или видео выбранного типа.', 'warning');
            return;
        }
        const sizeText = data.total_size !== null ? ` · объём ${formatBytes(data.total_size)}` : '';
        const sample = data.sample && data.sample.length
            ? `<div class="field-hint">Например: ${data.sample.map(escapeHtml).join(', ')}</div>` : '';
        scanBanner(`Найдено файлов: <b>${data.count}</b>${sizeText}${sample}`);
    } catch (error) {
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

async function uploadPath() {
    if (!requireAuth()) return;
    const path = $('pc-path').value.trim();
    let items = null;
    if (treeState.loaded) {
        const selected = getSelectedTreeFiles();
        if (!selected.length) {
            scanBanner('В дереве не отмечено ни одного файла для загрузки (галочка слева в названии)', 'error');
            return;
        }
        items = selected.map((n) => ({ path: n.path, archive: Boolean(n.arc), favorite: Boolean(n.fav) }));
    } else if (!path) {
        scanBanner('Укажите путь к папке или файлу на компьютере', 'error');
        return;
    }
    const button = $('path-upload-btn');
    button.disabled = true;
    $('zip-upload-btn').disabled = true;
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
        if (items) payload.items = items;
        else payload.path = path;

        const response = await fetch('/api/upload/path', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || 'Не удалось запустить загрузку');
        state.activeJobId = data.job.id;
        $('job-card').hidden = false;
        $('job-title').textContent = items ? 'Загрузка выбранных файлов из дерева' : 'Загрузка папки';
        $('job-sub').textContent = `Файлов в очереди: ${data.job.total} · потоков: ${data.job.workers}`;
        $('job-albums').innerHTML = '';
        $('job-chip-albums').hidden = true;
        $('job-results').innerHTML = '';
        $('job-card').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        startJobPolling(data.job.id);
    } catch (error) {
        scanBanner(escapeHtml(error.message), 'error');
        button.disabled = false;
        $('zip-upload-btn').disabled = false;
    }
}

function startJobPolling(jobId) {
    if (state.jobPollTimer) clearInterval(state.jobPollTimer);
    state.jobPollTimer = setInterval(() => pollJob(jobId), 1000);
    pollJob(jobId);
}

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
    if (!albums.length) {
        container.innerHTML = '';
        chip.hidden = true;
        return;
    }
    chip.hidden = false;
    chip.textContent = `Альбомов: ${albums.length}`;
    container.innerHTML = albums.map((album) => {
        const error = Boolean(album.error);
        const statusText = error
            ? album.error
            : (album.up_to_date
                ? 'без изменений · все файлы уже в альбоме'
                : `${album.created ? 'создан' : 'дополнен'} · добавлено файлов: ${album.added}`);
        return `
            <div class="album-row ${error ? 'error' : ''}">
                <div class="result-status">${icon(error ? 'error' : 'folder')}</div>
                <div class="result-meta">
                    <div class="result-name">Альбом «${escapeHtml(album.name)}»</div>
                    <div class="result-sub">${escapeHtml(statusText)}</div>
                </div>
            </div>`;
    }).join('');
}

/* ------------------------------------------------------------------------- */
/* Нативные диалоги Windows и ZIP-архивы                                     */
/* ------------------------------------------------------------------------- */

async function pickNativePath(url, inputId, buttonId, busyText) {
    const button = $(buttonId);
    const input = $(inputId);
    const original = button.innerHTML;
    button.disabled = true;
    button.textContent = busyText;
    try {
        const response = await fetch(url, { method: 'POST' });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        if (data.path) {
            input.value = data.path;
            input.dispatchEvent(new Event('input'));
        }
    } catch (error) {
        showSnackbar(`Не удалось открыть окно выбора: ${error.message}`, 'error');
    } finally {
        button.disabled = false;
        button.innerHTML = original;
    }
}

async function pickFolder() {
    await pickNativePath('/api/dialog/select-folder', 'pc-path', 'pc-pick-btn', 'Открываю окно...');
    const val = $('pc-path').value.trim();
    if (val) await loadTree(val);
}

function pickMediaFile() {
    return pickNativePath('/api/dialog/select-file', 'pc-path', 'pc-pick-file-btn', 'Открываю окно...');
}
function pickZip() {
    return pickNativePath('/api/dialog/select-zip', 'zip-path', 'zip-pick-btn', 'Открываю окно...');
}

function initZipOptions() {
    const modeSelect = $('zip-album-mode');
    const nameInput = $('zip-album-name');
    const update = () => {
        const single = modeSelect.value === 'single';
        nameInput.disabled = !single;
        nameInput.placeholder = single ? 'По умолчанию — имя архива' : 'Не используется';
        if (!single) nameInput.value = '';
    };
    modeSelect.addEventListener('change', update);
    update();
}

function zipBanner(text, kind = '') {
    const cls = kind === 'error' ? 'info-banner error' : (kind === 'warning' ? 'info-banner warning' : 'info-banner');
    const ic = kind === 'error' ? 'error' : 'check';
    $('zip-info').innerHTML = `<div class="${cls}">${icon(ic, 'sm')}<div>${text}</div></div>`;
}

async function uploadZip() {
    if (!requireAuth()) return;
    const path = $('zip-path').value.trim();
    if (!path) {
        zipBanner('Выберите ZIP-архив на компьютере', 'error');
        return;
    }
    const button = $('zip-upload-btn');
    button.disabled = true;
    $('path-upload-btn').disabled = true;
    zipBanner('Распаковываю архив и ставлю медиафайлы в очередь...');
    try {
        const response = await fetch('/api/upload/zip', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                path,
                media_type: $('zip-media-type').value,
                workers: parseInt($('zip-workers').value, 10) || 3,
                album_mode: $('zip-album-mode').value,
                album_name: $('zip-album-name').value.trim() || null,
                archive: $('zip-archive').checked,
                favorite: $('zip-favorite').checked,
            }),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || 'Не удалось обработать ZIP');
        state.activeJobId = data.job.id;
        $('job-card').hidden = false;
        $('job-title').textContent = `Загрузка ZIP: ${data.zip_name || ''}`;
        $('job-sub').textContent = `Распаковано файлов: ${data.extracted} · потоков: ${data.job.workers}`;
        $('job-albums').innerHTML = '';
        $('job-chip-albums').hidden = true;
        $('job-results').innerHTML = '';
        zipBanner(`Архив распакован: <b>${data.extracted}</b> медиафайлов. Идёт загрузка...`);
        $('job-card').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        startJobPolling(data.job.id);
    } catch (error) {
        zipBanner(escapeHtml(error.message), 'error');
        button.disabled = false;
        $('path-upload-btn').disabled = false;
    }
}

function renderJob(job) {
    const total = job.total || 0;
    const percent = total ? Math.round((job.done / total) * 100) : 0;
    $('job-fill').style.width = `${percent}%`;
    const statusNames = {
        queued: 'В очереди', running: 'Загрузка', done: 'Готово', error: 'Ошибка', cancelled: 'Отменено',
    };
    let phaseText = statusNames[job.status] || job.status;
    if (job.phase === 'albums') phaseText = 'Создаю альбомы';
    $('job-sub').textContent = `${phaseText}: ${job.done} из ${total}` +
        (job.current ? ` · сейчас: ${job.current}` : '');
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
            $('zip-upload-btn').disabled = false;
            $('job-card').hidden = false;
            const job = data.job;
            if (job.status === 'done') {
                const albums = job.albums || [];
                const albumsText = albums.length ? `, альбомов: ${albums.length}` : '';
                showSnackbar(`Загрузка завершена: успешно ${job.success}, ошибок ${job.failed}, пропущено ${job.skipped}${albumsText}`);
            } else if (job.status === 'cancelled') {
                showSnackbar('Загрузка отменена');
            }
            loadHistory();
        }
    } catch (error) {
        clearInterval(state.jobPollTimer);
        state.jobPollTimer = null;
        $('path-upload-btn').disabled = false;
        $('zip-upload-btn').disabled = false;
        showSnackbar(error.message, 'error');
    }
}

async function cancelJob() {
    if (!state.activeJobId) return;
    await fetch(`/api/jobs/${state.activeJobId}/cancel`, { method: 'POST' }).catch(() => {});
}

/* ------------------------------------------------------------------------- */
/* Файлы через браузер                                                       */
/* ------------------------------------------------------------------------- */

const MEDIA_RE = /\.(jpe?g|png|gif|bmp|webp|heic|heif|tiff?|avif|mp4|mov|m4v|mkv|avi|3gp|webm|mts|m2ts)$/i;

function initFilePicker() {
    const dropZone = $('drop-zone');
    ['dragenter', 'dragover', 'dragleave', 'drop'].forEach((name) => {
        dropZone.addEventListener(name, (e) => { e.preventDefault(); e.stopPropagation(); });
    });
    ['dragenter', 'dragover'].forEach((name) => dropZone.addEventListener(name, () => dropZone.classList.add('drag-over')));
    ['dragleave', 'drop'].forEach((name) => dropZone.addEventListener(name, () => dropZone.classList.remove('drag-over')));
    dropZone.addEventListener('drop', (e) => handleFiles(e.dataTransfer.files));
    $('pick-files-btn').addEventListener('click', () => $('file-input').click());
    $('file-input').addEventListener('change', (e) => {
        handleFiles(e.target.files);
        e.target.value = '';
    });
}

function handleFiles(fileList) {
    const files = Array.from(fileList).filter((file) =>
        (file.type && (file.type.startsWith('image/') || file.type.startsWith('video/'))) || MEDIA_RE.test(file.name));
    if (!files.length) {
        showSnackbar('Выберите фото или видео', 'error');
        return;
    }
    state.selectedFiles.push(...files);
    renderSelectedFiles();
}

function renderSelectedFiles() {
    const list = $('file-list');
    const container = $('files-container');
    $('selected-count').textContent = state.selectedFiles.length;
    if (!state.selectedFiles.length) {
        list.hidden = true;
        $('upload-results').hidden = true;
        $('upload-progress').hidden = true;
        return;
    }
    list.hidden = false;
    container.innerHTML = state.selectedFiles.map((file, index) => {
        const isVideo = (file.type || '').startsWith('video/') || /\.(mp4|mov|m4v|mkv|avi|3gp|webm|mts|m2ts)$/i.test(file.name);
        return `
            <div class="file-chip">
                <div class="file-chip-icon ${isVideo ? 'video' : ''}">${icon(isVideo ? 'video' : 'photo', 'sm')}</div>
                <div class="file-chip-meta">
                    <div class="file-chip-name">${escapeHtml(file.name)}</div>
                    <div class="file-chip-size">${formatBytes(file.size)}</div>
                </div>
                <button class="file-chip-remove" type="button" data-index="${index}" title="Убрать">${icon('close', 'sm')}</button>
            </div>`;
    }).join('');
    container.querySelectorAll('.file-chip-remove').forEach((btn) => {
        btn.addEventListener('click', () => {
            if (state.uploadingFiles) return;
            state.selectedFiles.splice(Number(btn.dataset.index), 1);
            renderSelectedFiles();
        });
    });
}

function clearSelectedFiles() {
    if (state.uploadingFiles) return;
    state.selectedFiles = [];
    renderSelectedFiles();
}

async function uploadSelectedFiles() {
    if (!requireAuth()) return;
    if (!state.selectedFiles.length) {
        showSnackbar('Выберите файлы для загрузки');
        return;
    }
    const files = state.selectedFiles.slice();
    const albumName = $('files-album-name').value.trim();
    const archive = $('files-archive').checked;
    const favorite = $('files-favorite').checked;
    state.uploadingFiles = true;
    $('upload-btn').disabled = true;
    $('clear-btn').disabled = true;
    $('upload-progress').hidden = false;
    $('upload-results').hidden = true;
    $('progress-fill').style.width = '0%';
    $('progress-text').textContent = `0 / ${files.length}`;
    const results = [];

    for (let i = 0; i < files.length; i += 1) {
        const file = files[i];
        $('progress-text').textContent = `Загрузка ${i + 1} / ${files.length}: ${file.name}`;
        try {
            const formData = new FormData();
            formData.append('file', file);
            // Сохраняем исходную дату изменения файла (а не время создания временного файла на сервере)
            if (file.lastModified) formData.append('last_modified', String(file.lastModified));
            formData.append('archive', archive ? '1' : '0');
            formData.append('favorite', favorite ? '1' : '0');
            if (albumName) formData.append('album_name', albumName);
            const response = await fetch('/api/upload', { method: 'POST', body: formData });
            let data = {};
            try { data = await response.json(); } catch (e) { /* ignore */ }
            if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
            results.push({
                name: file.name, success: true, size: file.size,
                archived: Boolean(data.archived), favorited: Boolean(data.favorited),
                album: data.album ? data.album.name : '',
                warnings: data.warnings || [],
            });
        } catch (error) {
            results.push({ name: file.name, success: false, error: error.message, size: file.size });
        }
        const percent = Math.round(((i + 1) / files.length) * 100);
        $('progress-fill').style.width = `${percent}%`;
        $('progress-text').textContent = `${i + 1} / ${files.length}`;
    }

    state.uploadingFiles = false;
    $('upload-btn').disabled = false;
    $('clear-btn').disabled = false;
    $('upload-results').hidden = false;
    $('upload-results').innerHTML = results.map((r) => renderResultRow({
        file_name: r.name, success: r.success, error: r.error, size: r.size,
        archived: r.archived, favorited: r.favorited, album: r.album, warnings: r.warnings,
    })).join('');
    const ok = results.filter((r) => r.success).length;
    showSnackbar(`Загрузка завершена: успешно ${ok}, ошибок ${results.length - ok}`, ok === results.length ? '' : 'error');
    loadHistory();
    if (ok === results.length) {
        setTimeout(() => {
            if (!state.uploadingFiles) {
                state.selectedFiles = [];
                renderSelectedFiles();
            }
        }, 1800);
    }
}

/* ------------------------------------------------------------------------- */
/* История и статистика                                                      */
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
        const totalBytes = stats.bytes_uploaded || 0;
        $('history-stats').textContent = `Успешно: ${stats.success || 0} · ошибок: ${stats.errors || 0} · объём: ${formatBytes(totalBytes)}`;
        list.innerHTML = recent.slice(0, 30).map((item) => renderResultRow({
            file_name: item.name,
            success: item.status === 'success',
            size: item.size,
            uploaded_at: item.uploaded_at,
            error: item.error,
            archived: item.archived,
            favorited: item.favorite,
        })).join('');
    } catch (error) {
        // тихо игнорируем сетевые сбои при обновлении истории
    }
}

/* ------------------------------------------------------------------------- */
/* Инициализация                                                             */
/* ------------------------------------------------------------------------- */

document.addEventListener('DOMContentLoaded', async () => {
    initTabs();
    initFilePicker();
    initPathOptions();
    initZipOptions();
    initTreeControls();
    initSettingsControls();
    loadAppSettingsToForm();

    $('theme-toggle-btn').addEventListener('click', () => {
        const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
        applyTheme(next);
        localStorage.setItem('pixel-photos-theme', next);
    });
    $('pc-pick-btn').addEventListener('click', pickFolder);
    $('pc-pick-file-btn').addEventListener('click', pickMediaFile);
    $('zip-pick-btn').addEventListener('click', pickZip);
    $('zip-upload-btn').addEventListener('click', uploadZip);
    $('scan-btn').addEventListener('click', scanPath);
    $('path-upload-btn').addEventListener('click', uploadPath);
    $('cancel-job-btn').addEventListener('click', cancelJob);
    $('upload-btn').addEventListener('click', uploadSelectedFiles);
    $('clear-btn').addEventListener('click', clearSelectedFiles);
    $('history-refresh-btn').addEventListener('click', loadHistory);
    $('account-chip').addEventListener('click', openLoginDialog);
    $('logout-btn').addEventListener('click', logout);
    $('login-close-btn').addEventListener('click', () => closeLoginDialog(false));
    $('login-browser-btn').addEventListener('click', startBrowserLogin);
    $('oauth-token-btn').addEventListener('click', connectByOauthToken);
    $('auth-data-btn').addEventListener('click', connectByAuthData);
    $('login-dialog').addEventListener('cancel', (e) => {
        e.preventDefault();
        closeLoginDialog(false);
    });

    const auth = await refreshAuth(true);
    await loadHistory();

    const params = new URLSearchParams(window.location.search);
    if (params.get('login') === '1' || !(auth && auth.authenticated)) {
        if (params.get('login') === '1') openLoginDialog();
    }

    // Если сервер уже ждёт вход через браузер (например, после перезагрузки страницы)
    if (auth && auth.browser && ['starting', 'waiting', 'exchanging'].includes(auth.browser.state)) {
        openLoginDialog();
        if (state.browserPollTimer) clearInterval(state.browserPollTimer);
        state.browserPollTimer = setInterval(pollBrowserLogin, 1000);
        pollBrowserLogin();
    }
});

/* ========================================================================= */
/* Дерево папок/файлов с галочками, архивом и избранным                      */
/* ========================================================================= */

const treeState = { loaded: false, rootPath: '', rootId: null, nextId: 1, nodes: {}, filter: '', truncated: false };

function buildTreeIndex(node, parentId = null, depth = 0) {
    const id = treeState.nextId++;
    const entry = {
        id, parentId, depth,
        type: node.type,
        name: node.name,
        path: node.path,
        size: node.size || 0,
        fileCount: node.file_count || 0,
        created: node.created || 0,
        mtime: node.mtime || 0,
        childIds: [],
        expanded: depth < 2,
        checked: true,
        fav: false,
        arc: false,
        _c: true, _ci: false, _f: false, _fi: false, _a: false, _ai: false,
    };
    treeState.nodes[id] = entry;
    (node.children || []).forEach((child) => {
        const cid = buildTreeIndex(child, id, depth + 1);
        entry.childIds.push(cid);
    });
    return id;
}

function recalcTreeNode(node) {
    if (node.type === 'file') {
        node._c = Boolean(node.checked);
        node._ci = false;
        node._f = Boolean(node.fav);
        node._fi = false;
        node._a = Boolean(node.arc);
        node._ai = false;
        return node;
    }
    const children = node.childIds.map((cid) => recalcTreeNode(treeState.nodes[cid]));
    const total = children.length;
    const cCount = children.filter((c) => c._c).length;
    const ciCount = children.filter((c) => c._ci).length;
    node._c = total > 0 && cCount === total && ciCount === 0;
    node._ci = !node._c && (cCount > 0 || ciCount > 0);

    const fCount = children.filter((c) => c._f).length;
    const fiCount = children.filter((c) => c._fi).length;
    node._f = total > 0 && fCount === total && fiCount === 0;
    node._fi = !node._f && (fCount > 0 || fiCount > 0);

    const aCount = children.filter((c) => c._a).length;
    const aiCount = children.filter((c) => c._ai).length;
    node._a = total > 0 && aCount === total && aiCount === 0;
    node._ai = !node._a && (aCount > 0 || aiCount > 0);
    return node;
}

function setSubtreeValue(id, key, value) {
    const node = treeState.nodes[id];
    if (!node) return;
    if (key === 'checked') node.checked = value;
    if (key === 'fav') node.fav = value;
    if (key === 'arc') node.arc = value;
    node.childIds.forEach((cid) => setSubtreeValue(cid, key, value));
}

function getSelectedTreeFiles() {
    return Object.values(treeState.nodes).filter((n) => n.type === 'file' && n.checked);
}

function formatDateShort(ts) {
    if (!ts) return '';
    try {
        return new Date(ts * 1000).toLocaleDateString('ru-RU', { day: '2-digit', month: '2-digit', year: '2-digit' }) +
            ' ' + new Date(ts * 1000).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
    } catch (e) {
        return '';
    }
}

async function loadTree(path) {
    const panel = $('tree-panel');
    panel.hidden = false;
    $('tree-body').innerHTML = '<div class="empty-state">Сканирование папки...</div>';
    try {
        const response = await fetch('/api/fs/tree', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ path, media_type: $('pc-media-type').value }),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || 'Ошибка построения дерева');
        treeState.nodes = {};
        treeState.nextId = 1;
        treeState.rootId = buildTreeIndex(data.root);
        treeState.rootPath = data.root_path;
        treeState.loaded = true;
        treeState.filter = '';
        $('tree-filter').value = '';
        $('pc-path').value = data.root_path;
        treeState.truncated = Boolean(data.truncated);
        renderTree();
        panel.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    } catch (error) {
        $('tree-body').innerHTML = `<div class="empty-state">${escapeHtml(error.message)}</div>`;
        treeState.loaded = false;
    }
}

function unloadTree() {
    treeState.loaded = false;
    treeState.nodes = {};
    $('tree-panel').hidden = true;
    $('path-upload-label').textContent = 'Загрузить папку';
}

function renderTree() {
    if (!treeState.rootId) return;
    recalcTreeNode(treeState.nodes[treeState.rootId]);

    // Сводка по выбранным файлам
    const selected = getSelectedTreeFiles();
    const totalSize = selected.reduce((sum, n) => sum + (n.size || 0), 0);
    const createdDates = selected.map((n) => n.created || 0).filter(Boolean);
    const minDate = createdDates.length ? Math.min(...createdDates) : null;
    const maxDate = createdDates.length ? Math.max(...createdDates) : null;
    const favCount = selected.filter((n) => n.fav).length;
    const arcCount = selected.filter((n) => n.arc).length;
    const dateRange = minDate
        ? `${new Date(minDate * 1000).toLocaleDateString('ru-RU')} — ${new Date(maxDate * 1000).toLocaleDateString('ru-RU')}`
        : '—';
    $('tree-summary').innerHTML = `
        <span>Выбрано файлов: <b>${selected.length}</b></span>
        <span>Размер: <b>${formatBytes(totalSize)}</b></span>
        <span>Созданы: <b>${dateRange}</b></span>
        <span>В избранное: <b>${favCount}</b></span>
        <span>В Архив: <b>${arcCount}</b></span>
        ${treeState.truncated ? '<span class="warn">показано не всё дерево — используй фильтр</span>' : ''}`;

    // Фильтр и список видимых узлов
    const filter = treeState.filter.trim().toLowerCase();
    const matchCache = {};
    const matches = (id) => {
        if (!filter) return true;
        if (id in matchCache) return matchCache[id];
        const node = treeState.nodes[id];
        const result = node.name.toLowerCase().includes(filter) || node.childIds.some(matches);
        matchCache[id] = result;
        return result;
    };
    const visible = [];
    const collect = (id) => {
        if (!matches(id)) return;
        visible.push(treeState.nodes[id]);
        if (visible.length > 4000) return;
        const node = treeState.nodes[id];
        if (node.type === 'dir' && (node.expanded || filter)) node.childIds.forEach(collect);
    };
    collect(treeState.rootId);

    const body = $('tree-body');
    const scrollTop = body.scrollTop;
    if (!visible.length) {
        body.innerHTML = `<div class="empty-state">Ничего не найдено${filter ? ' по фильтру' : ' (в папке нет медиафайлов)'}</div>`;
    } else {
        body.innerHTML = visible.map((n) => {
            const isDir = n.type === 'dir';
            const isVideo = /\.(mp4|mov|m4v|mkv|avi|3gp|webm|mts|m2ts)$/i.test(n.name);
            const indent = `${Math.min(n.depth, 20) * 14}px`;
            const nameTitle = `${n.path}${isDir ? ` · файлов: ${n.fileCount}` : ''}`;
            const cb = (cls, checked, ind, title) =>
                `<input type="checkbox" class="${cls}" data-id="${n.id}" ${checked ? 'checked' : ''} ${ind ? 'data-ind="1"' : ''} title="${title}">`;
            return `
                <div class="tree-row">
                    <div class="tree-name" style="padding-left:${indent}" title="${escapeHtml(nameTitle)}">
                        ${isDir ? `<button type="button" class="tree-caret" data-toggle="${n.id}">${(n.expanded || filter) ? '▾' : '▸'}</button>` : '<span class="tree-caret-space"></span>'}
                        ${cb('cb-check', n._c, n._ci, 'Загружать')}
                        <span class="tree-icon">${icon(isDir ? 'folder' : (isVideo ? 'video' : 'photo'), 'sm')}</span>
                        <span class="tree-name-text">${escapeHtml(n.name)}</span>
                        ${isDir ? `<span class="tree-count">${n.fileCount}</span>` : ''}
                    </div>
                    ${cb('cb-fav', n._f, n._fi, 'Добавить в избранное (для папки — все вложенные)')}
                    ${cb('cb-arc', n._a, n._ai, 'Добавить в Архив (для папки — все вложенные)')}
                    <span class="tree-size">${formatBytes(n.size)}</span>
                    <span class="tree-date" title="Создан: ${escapeHtml(formatDate(n.created))} · Изменён: ${escapeHtml(formatDate(n.mtime))}">${formatDateShort(n.created)}</span>
                </div>`;
        }).join('');
        body.querySelectorAll('input[data-ind="1"]').forEach((el) => { el.indeterminate = true; });
        if (visible.length >= 4000) {
            body.insertAdjacentHTML('beforeend', '<div class="empty-state">Показаны первые 4000 строк — используй фильтр по имени</div>');
        }
        body.scrollTop = scrollTop;
    }
    $('path-upload-label').textContent = `Загрузить выбранное (${selected.length})`;
}

function initTreeControls() {
    const body = $('tree-body');
    body.addEventListener('click', (e) => {
        const caret = e.target.closest('[data-toggle]');
        if (caret) {
            const node = treeState.nodes[Number(caret.dataset.toggle)];
            if (node) { node.expanded = !node.expanded; renderTree(); }
        }
    });
    body.addEventListener('change', (e) => {
        const target = e.target;
        const id = Number(target.dataset.id);
        if (!id || !treeState.nodes[id]) return;
        if (target.classList.contains('cb-check')) setSubtreeValue(id, 'checked', target.checked);
        if (target.classList.contains('cb-fav')) setSubtreeValue(id, 'fav', target.checked);
        if (target.classList.contains('cb-arc')) setSubtreeValue(id, 'arc', target.checked);
        renderTree();
    });

    $('tree-btn').addEventListener('click', () => {
        const path = $('pc-path').value.trim();
        if (!path) { scanBanner('Укажите путь к папке сначала', 'warning'); return; }
        loadTree(path);
    });
    $('tree-filter').addEventListener('input', (e) => { treeState.filter = e.target.value; renderTree(); });
    $('tree-expand-all').addEventListener('click', () => {
        Object.values(treeState.nodes).forEach((n) => { if (n.type === 'dir') n.expanded = true; });
        renderTree();
    });
    $('tree-collapse-all').addEventListener('click', () => {
        Object.values(treeState.nodes).forEach((n) => { if (n.type === 'dir') n.expanded = (n.id === treeState.rootId); });
        renderTree();
    });
    $('tree-check-all').addEventListener('click', () => {
        Object.values(treeState.nodes).forEach((n) => { n.checked = true; });
        renderTree();
    });
    $('tree-uncheck-all').addEventListener('click', () => {
        Object.values(treeState.nodes).forEach((n) => { n.checked = false; });
        renderTree();
    });
    $('tree-close-btn').addEventListener('click', unloadTree);
    $('pc-media-type').addEventListener('change', () => {
        if (treeState.loaded) loadTree(treeState.rootPath);
    });
    $('pc-path').addEventListener('input', (e) => {
        if (treeState.loaded && e.target.value.trim() !== treeState.rootPath) unloadTree();
    });
}

/* ========================================================================= */
/* Диалог настроек (Приложение + ShareX)                                     */
/* ========================================================================= */

let sxPollTimer = null;

function switchSettingsTab(name) {
    const appActive = name === 'app';
    $('set-tab-app-btn').classList.toggle('active', appActive);
    $('set-tab-sharex-btn').classList.toggle('active', !appActive);
    $('set-panel-app').hidden = !appActive;
    $('set-panel-sharex').hidden = appActive;
}

async function loadAppSettingsToForm() {
    try {
        const response = await fetch('/api/settings');
        const data = await response.json();
        const app = data.app || {};
        if (app.workers) $('pc-workers').value = String(app.workers);
        if (app.album_mode) $('pc-album-mode').value = app.album_mode;
        if (app.media_type) $('pc-media-type').value = app.media_type;
        if (typeof app.recursive === 'boolean') $('pc-recursive').checked = app.recursive;
        if (typeof app.skip_uploaded === 'boolean') $('pc-skip').checked = app.skip_uploaded;
        if (typeof app.archive === 'boolean') $('pc-archive').checked = app.archive;
        if (typeof app.favorite === 'boolean') $('pc-favorite').checked = app.favorite;
        $('pc-album-mode').dispatchEvent(new Event('change'));

        if (app.workers) $('zip-workers').value = String(app.workers);
        if (app.media_type) $('zip-media-type').value = app.media_type;
        if (typeof app.archive === 'boolean') $('zip-archive').checked = app.archive;
        if (typeof app.favorite === 'boolean') $('zip-favorite').checked = app.favorite;
    } catch (e) { /* игнорируем при старте */ }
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
    $('sx-folder').value = cfg.watch_folder || '';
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
    box.innerHTML = `
        <div class="${kind}" style="width:100%; margin:0;">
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
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        await loadAppSettingsToForm();
        status.textContent = 'Сохранено и применено к формам загрузки';
        status.className = 'manual-status ok';
        showSnackbar('Настройки приложения сохранены');
    } catch (error) {
        status.textContent = error.message;
        status.className = 'manual-status err';
    }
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
    status.textContent = 'Сохраняю...';
    status.className = 'manual-status';
    try {
        const response = await fetch('/api/settings/sharex', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        renderSharexStatus(data.sharex || {});
        status.textContent = 'Сохранено и применено помощником';
        status.className = 'manual-status ok';
        showSnackbar(resetBaseline ? 'Настройки сохранены: только новые с этого момента' : 'Настройки ShareX сохранены');
    } catch (error) {
        status.textContent = error.message;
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
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ action: btn.dataset.sxAction }),
                });
                const data = await response.json();
                if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
                renderSharexStatus(data.sharex || {});
                status.textContent = `Команда «${btn.dataset.sxAction}» выполнена`;
                status.className = 'manual-status ok';
            } catch (error) {
                status.textContent = error.message;
                status.className = 'manual-status err';
            }
        });
    });
}
