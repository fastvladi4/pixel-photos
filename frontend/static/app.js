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
    if (!path) {
        scanBanner('Укажите путь к папке или файлу на компьютере', 'error');
        return;
    }
    const button = $('path-upload-btn');
    button.disabled = true;
    $('zip-upload-btn').disabled = true;
    try {
        const response = await fetch('/api/upload/path', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                path,
                recursive: $('pc-recursive').checked,
                skip_uploaded: $('pc-skip').checked,
                media_type: $('pc-media-type').value,
                workers: parseInt($('pc-workers').value, 10) || 3,
                album_mode: $('pc-album-mode').value,
                album_name: $('pc-album-name').value.trim() || null,
                archive: $('pc-archive').checked,
                favorite: $('pc-favorite').checked,
            }),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || 'Не удалось запустить загрузку');
        state.activeJobId = data.job.id;
        $('job-card').hidden = false;
        $('job-title').textContent = 'Загрузка папки';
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

function pickFolder() {
    return pickNativePath('/api/dialog/select-folder', 'pc-path', 'pc-pick-btn', 'Открываю окно...');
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
