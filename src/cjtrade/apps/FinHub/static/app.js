/* FinHub console.
 *
 * Every request here goes to FinHub. Nothing on this page knows the engine's
 * port or the broker's, and that is the point: those two APIs stay on loopback
 * with no CORS header, and FinHub does the talking server-side. If you find
 * yourself adding a fetch() to another origin, that is the design being
 * undone -- add a route to main.py instead.
 */
'use strict';

const TOKEN_KEY = 'finhub_token';
const POLL_MS = 2000;

let pollTimer = null;
let equityChart = null;
let botChart = null;
let kbarsChart = null;
let selectedRunId = null;
let openBotId = null;
let lastStatus = null;

/* ── auth & transport ─────────────────────────────────────────────────────── */

function token() { return localStorage.getItem(TOKEN_KEY); }

function logout() {
    localStorage.removeItem(TOKEN_KEY);
    window.location.href = '/login';
}

async function api(path, options = {}) {
    const headers = Object.assign(
        { 'Authorization': `Bearer ${token()}` }, options.headers || {});
    if (options.body && !headers['Content-Type']) {
        headers['Content-Type'] = 'application/json';
    }
    const res = await fetch(path, Object.assign({}, options, { headers }));
    if (res.status === 401) { logout(); throw new Error('session expired'); }
    const text = await res.text();
    let body;
    try { body = text ? JSON.parse(text) : null; } catch (e) { body = text; }
    if (!res.ok) {
        const detail = (body && body.detail) || body || `HTTP ${res.status}`;
        throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
    }
    return body;
}

async function apiText(path) {
    const res = await fetch(path, { headers: { 'Authorization': `Bearer ${token()}` } });
    if (res.status === 401) { logout(); throw new Error('session expired'); }
    return res.text();
}

/* ── formatting ───────────────────────────────────────────────────────────── */

const nf = new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 });

function num(v, digits = 2) {
    if (v === null || v === undefined || Number.isNaN(v)) return '—';
    return Number(v).toLocaleString('en-US',
        { minimumFractionDigits: digits, maximumFractionDigits: digits });
}
function int(v) { return (v === null || v === undefined) ? '—' : nf.format(v); }
function pct(v) { return (v === null || v === undefined) ? '—' : `${Number(v).toFixed(2)}%`; }
function esc(s) {
    return String(s === null || s === undefined ? '' : s)
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
}
function shortTime(iso) {
    if (!iso) return '—';
    return String(iso).replace('T', ' ').slice(0, 19);
}
function duration(seconds) {
    if (seconds === null || seconds === undefined) return '—';
    const s = Math.floor(seconds);
    if (s < 60) return `${s}s`;
    if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
    return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}

/* Taiwan convention: gains are red, losses are green. Inverted from most
 * Western platforms, and the shell's lspos already does it this way, so the UI
 * matching the shell matters more than matching other dashboards. */
function pnlClass(v) {
    if (v === null || v === undefined || Number(v) === 0) return 'flat';
    return Number(v) > 0 ? 'up' : 'down';
}
function signed(v, digits = 2) {
    if (v === null || v === undefined) return '—';
    return (Number(v) > 0 ? '+' : '') + num(v, digits);
}

function toast(message, kind = 'info') {
    const el = document.createElement('div');
    el.className = `toast ${kind}`;
    el.textContent = message;
    document.getElementById('toast').appendChild(el);
    setTimeout(() => el.remove(), kind === 'error' ? 8000 : 4000);
}

function emptyRow(tbody, colspan, message) {
    tbody.innerHTML = `<tr><td colspan="${colspan}" class="tbl-empty">${esc(message)}</td></tr>`;
}

/* ── navigation ───────────────────────────────────────────────────────────── */

const PAGES = ['dashboard', 'runs', 'bots', 'positions', 'orders', 'market',
               'trade', 'editor', 'audit', 'environment'];

function showSection(page, push = true) {
    if (!PAGES.includes(page)) page = 'dashboard';
    PAGES.forEach(p => {
        const section = document.getElementById(`section-${p}`);
        const nav = document.getElementById(`nav-${p}`);
        if (section) section.classList.toggle('hidden', p !== page);
        if (nav) nav.classList.toggle('nav-active', p === page);
    });
    if (push) history.pushState({ page }, '', `/${page}`);
    if (window.innerWidth < 1024) closeSidebar();
    loadSection(page);
}

function loadSection(page) {
    if (page === 'runs') { loadRuns(); }
    else if (page === 'bots') { loadBots(); }
    else if (page === 'positions') { loadAccount(); }
    else if (page === 'orders') { loadOrders(); loadManualOrders(); }
    else if (page === 'market') { loadClock(); }
    else if (page === 'trade') { loadMarketStatus(); }
    else if (page === 'editor') { loadStrategies(); }
    else if (page === 'audit') { loadAudit(); }
    else if (page === 'environment') { loadEnvironment(); }
}

function currentPage() {
    const first = window.location.pathname.replace(/^\//, '').split('/')[0];
    return PAGES.includes(first) ? first : 'dashboard';
}

/* ── sidebar ──────────────────────────────────────────────────────────────
 * Desktop: the one toggle collapses the sidebar to an icon rail, remembered
 * per browser. Below 1024px it opens and closes a drawer instead. */
const SIDEBAR_KEY = 'finhub_sidebar';
const narrow = () => window.matchMedia('(max-width: 1023px)').matches;
const collapsed = () => document.documentElement.classList.contains('nav-collapsed');

function toggleSidebar() {
    if (narrow()) {
        setDrawer(!document.getElementById('sidebar').classList.contains('active'));
        return;
    }
    const now = document.documentElement.classList.toggle('nav-collapsed');
    try { localStorage.setItem(SIDEBAR_KEY, now ? 'collapsed' : 'expanded'); } catch (e) {}
    hideNavTip();
    syncNavToggle();
}
function setDrawer(open) {
    document.getElementById('sidebar').classList.toggle('active', open);
    document.getElementById('sidebarOverlay').classList.toggle('hidden', !open);
    syncNavToggle();
    if (open) document.querySelector('#sidebar .nav-link.nav-active, #sidebar .nav-link').focus();
}
function closeSidebar() {
    if (document.getElementById('sidebar').classList.contains('active')) setDrawer(false);
}
function syncNavToggle() {
    const btn = document.getElementById('navToggle');
    if (!btn) return;
    const open = narrow() ? document.getElementById('sidebar').classList.contains('active')
                          : !collapsed();
    const label = narrow() ? (open ? 'Close menu' : 'Open menu')
                           : (open ? 'Collapse sidebar' : 'Expand sidebar');
    btn.setAttribute('aria-expanded', String(open));
    btn.setAttribute('aria-label', label);
    btn.title = narrow() ? label : `${label} ([)`;
}

/* One floating label for the rail. The sidebar scrolls, so a CSS tooltip
 * inside it would be clipped at its edge. */
function showNavTip(el) {
    if (narrow() || !collapsed() || !el.dataset.tip) return;
    const tip = document.getElementById('navTip');
    const box = el.getBoundingClientRect();
    tip.textContent = el.dataset.tip;
    tip.hidden = false;
    tip.style.left = `${box.right + 8}px`;
    tip.style.top = `${box.top + box.height / 2 - tip.offsetHeight / 2}px`;
}
function hideNavTip() {
    const tip = document.getElementById('navTip');
    if (tip) tip.hidden = true;
}
function bindSidebar() {
    document.querySelectorAll('#sidebar [data-tip]').forEach(el => {
        el.addEventListener('mouseenter', () => showNavTip(el));
        el.addEventListener('focus', () => showNavTip(el));
        el.addEventListener('mouseleave', hideNavTip);
        el.addEventListener('blur', hideNavTip);
    });
    document.getElementById('sidebar').addEventListener('scroll', hideNavTip);
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') { closeSidebar(); return; }
        const typing = e.target.closest('input, textarea, select, [contenteditable], .cm-editor');
        if (e.key === '[' && !typing && !e.ctrlKey && !e.metaKey && !e.altKey) {
            e.preventDefault();
            toggleSidebar();
        }
    });
    // Crossing into desktop width with the drawer open would leave its scrim behind.
    window.matchMedia('(max-width: 1023px)').addEventListener('change', () => {
        closeSidebar();
        hideNavTip();
        syncNavToggle();
    });
    syncNavToggle();
}

/* ── theme ────────────────────────────────────────────────────────────────
 * Light or dark, set on <html data-theme> by the head script before first
 * paint. The system setting decides until the toggle is used once. */
const THEME_KEY = 'finhub_theme';
const theme = () => document.documentElement.dataset.theme || 'light';
function toggleTheme() {
    const next = theme() === 'dark' ? 'light' : 'dark';
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem(THEME_KEY, next); } catch (e) {}
    syncThemeToggle();
    restyleCharts();
}
// Until the toggle is used, follow a change of the system setting live.
window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', (e) => {
    let saved = null;
    try { saved = localStorage.getItem(THEME_KEY); } catch (err) {}
    if (saved) return;
    document.documentElement.dataset.theme = e.matches ? 'dark' : 'light';
    syncThemeToggle();
    restyleCharts();
});
function syncThemeToggle() {
    const btn = document.getElementById('themeToggle');
    if (!btn) return;
    const dark = theme() === 'dark';
    const label = dark ? 'Switch to light theme' : 'Switch to dark theme';
    btn.setAttribute('aria-pressed', String(dark));
    btn.setAttribute('aria-label', label);
    btn.title = label;
    btn.querySelector('use').setAttribute('href', dark ? '#i-sun' : '#i-moon');
}

/* ── dashboard ────────────────────────────────────────────────────────────── */

async function refreshAll() {
    await Promise.allSettled([loadStatus(), loadEquity(), loadRoundTrips(),
                              loadBrokerLamp()]);
}

function setLamp(id, state) {
    const el = document.getElementById(id);
    if (el) el.className = `lamp ${['up', 'warn', 'down'].includes(state) ? state : 'down'}`;
}

/* The real-money banner: on while the broker FinHub talks to, or the run in
 * flight, is a real backend. Either alone is enough. */
const realSeen = {broker: false, run: false};
function markReal(source, isReal) {
    realSeen[source] = !!isReal;
    document.documentElement.classList.toggle('real-money', realSeen.broker || realSeen.run);
}

async function loadBrokerLamp() {
    try {
        const body = await api('/api/v1/broker/health');
        // Only a reachable server says what it is; an unreachable one keeps
        // the last answer rather than hiding the warning.
        if (body.available) markReal('broker', body.backend === 'real');
        if (!body.available) { setLamp('lampBroker', 'down'); return; }
        setLamp('lampBroker',
                body.data_readiness === 'all_set' ? 'up' : 'warn');
    } catch (e) { setLamp('lampBroker', 'down'); }
}

async function loadStatus() {
    let body;
    try { body = await api('/api/v1/engine/status'); }
    catch (e) { setLamp('lampEngine', 'down'); return; }

    if (!body.available) {
        setLamp('lampEngine', 'down');
        lastStatus = null;
        markReal('run', false);
        renderNoRun(body.supervisor);
        return;
    }
    setLamp('lampEngine', 'up');
    lastStatus = body.status;
    markReal('run', ((body.status || {}).config || {}).backend_mode === 'real');
    renderStatus(body.status, body.supervisor);
}

function renderNoRun() {
    document.getElementById('dashSubtitle').textContent = 'No run in flight';
    document.getElementById('progressLabel').textContent = '—';
    document.getElementById('progressBar').style.width = '0%';
    ['progMarketTime', 'progClock', 'progSession', 'progUptime',
     'kpiEquity', 'kpiPnl', 'kpiPnlPct', 'kpiTrips', 'kpiWinRate',
     'kpiRisk', 'kpiRiskNote'].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.textContent = '—';
    });
    document.getElementById('sidebarRun').textContent = 'None';
    document.getElementById('sidebarRunLamp').className = 'lamp';
    document.getElementById('sidebarRunBlock').dataset.tip = 'No run in flight';
    document.getElementById('sidebarProgress').style.width = '0%';
    document.getElementById('sidebarStopBtn').classList.add('hidden');
    document.getElementById('dashBotCards').innerHTML =
        '<p class="muted">Start a run to see its bots.</p>';
}

function renderStatus(s, sup) {
    const cfg = s.config || {};
    const prog = s.progress || {};
    const eq = s.equity || {};
    const risk = s.risk || {};

    document.getElementById('dashSubtitle').textContent =
        `${cfg.broker} · ${cfg.backend_mode} · ${(cfg.symbols || []).join(', ')} · ${cfg.duration_days}d`
        + (cfg.interval ? ` · ${cfg.interval}` : '');

    /* bars_total is null under a live clock, which is honest rather than
     * missing: a realtime run has no end. Show bars served instead of a
     * fraction that cannot exist. */
    const bar = document.getElementById('progressBar');
    const sideBar = document.getElementById('sidebarProgress');
    if (prog.fraction !== null && prog.fraction !== undefined) {
        const width = `${Math.min(100, prog.fraction * 100).toFixed(1)}%`;
        bar.classList.remove('live');
        bar.style.width = width;
        sideBar.style.width = width;
        document.getElementById('progressLabel').textContent =
            `${int(prog.bars_served)} / ${int(prog.bars_total)} bars  (${(prog.fraction * 100).toFixed(1)}%)`;
    } else {
        bar.style.width = '100%';
        bar.classList.add('live');
        sideBar.style.width = '100%';
        document.getElementById('progressLabel').textContent =
            `${int(prog.bars_served)} bars served · live clock, no end`;
    }

    document.getElementById('progMarketTime').textContent = shortTime(prog.market_time);
    document.getElementById('progClock').textContent = prog.clock || '—';
    document.getElementById('progSession').textContent =
        (s.session_id || '').slice(0, 8) || '—';
    document.getElementById('progUptime').textContent = duration(s.uptime_s);

    document.getElementById('kpiEquity').textContent = num(eq.current);
    document.getElementById('kpiEquityNote').textContent =
        `initial ${num(eq.initial)} · ${int(eq.samples)} samples`;
    const pnlEl = document.getElementById('kpiPnl');
    pnlEl.textContent = signed(eq.pnl);
    pnlEl.className = `stat-value ${pnlClass(eq.pnl)}`;
    document.getElementById('kpiPnlPct').textContent =
        eq.pnl_pct === null || eq.pnl_pct === undefined ? '—' : `${signed(eq.pnl_pct, 2)}%`;

    const halted = risk.halted;
    document.getElementById('kpiRisk').textContent = halted ? 'HALTED' : 'OK';
    document.getElementById('kpiRisk').className =
        `stat-value ${halted ? 'bad-text' : ''}`;
    document.getElementById('kpiRiskNote').textContent =
        halted ? (risk.halt_reason || 'kill switch tripped')
               : `exposure ${num(Object.values(risk.exposure || {}).reduce((a, b) => a + b, 0), 0)}`;

    document.getElementById('sidebarRun').innerHTML =
        `<b>${esc((cfg.symbols || []).join(','))}</b> · ${esc(cfg.backend_mode)}<br>` +
        `<span class="faint">${int(prog.bars_served)} bars</span>`;
    document.getElementById('sidebarRunLamp').className = `lamp ${halted ? 'warn' : 'up'}`;
    document.getElementById('sidebarRunBlock').dataset.tip =
        `${(cfg.symbols || []).join(',')} · ${cfg.backend_mode} · ${int(prog.bars_served)} bars`;
    const stop = document.getElementById('sidebarStopBtn');
    stop.classList.toggle('hidden', !(sup && sup.busy));

    loadDashBots();
}

async function loadEquity() {
    let body;
    try { body = await api('/api/v1/engine/equity?limit=1500'); }
    catch (e) { return; }
    const curve = (body.available && body.curve) ? body.curve : [];
    drawEquity(curve);
}

function drawEquity(curve) {
    const ctx = document.getElementById('equityChart');
    if (!ctx) return;
    const stamps = curve.map(p => p.time);
    /* Was a fixed slice(5, 16), which never showed the year on a run that
     * crossed one and spent the space on a date when every point was from the
     * same session. */
    const labels = marketTimeLabels(stamps) || curve.map((_, i) => i);
    const values = curve.map(p => p.value);
    if (equityChart) {
        equityChart.data.labels = labels;
        equityChart.data.datasets[0].data = values;
        equityChart.options.plugins.tooltip.callbacks.title =
            fullStampTooltip(stamps);
        equityChart.update('none');
        return;
    }
    equityChart = new Chart(ctx, {
        type: 'line',
        data: { labels, datasets: [{
            label: 'Equity', data: values, borderColor: () => chartTheme.line,
            backgroundColor: () => chartTheme.fill, borderWidth: 1.5,
            pointRadius: 0, fill: true, tension: 0,
        }]},
        options: {
            responsive: true, maintainAspectRatio: false,
            animation: false,
            plugins: {
                legend: { display: false },
                tooltip: { callbacks: { title: fullStampTooltip(stamps) } },
            },
            scales: {
                x: { ticks: { maxTicksLimit: 10 }, grid: { display: false } },
                y: { ticks: { callback: v => nf.format(v) }, grid: { color: () => chartTheme.grid }, border: { display: false } },
            },
            interaction: { mode: 'index', intersect: false },
        },
    });
}

async function loadRoundTrips() {
    let body;
    try { body = await api('/api/v1/engine/roundtrips'); }
    catch (e) { return; }
    if (!body.available) {
        document.getElementById('kpiTrips').textContent = '—';
        document.getElementById('kpiWinRate').textContent = body.reason || '—';
        return;
    }
    document.getElementById('kpiTrips').textContent = int(body.closed);
    document.getElementById('kpiWinRate').textContent =
        body.win_rate_pct === null
            ? `${int(body.fills)} fills`
            : `win ${pct(body.win_rate_pct)} · realised ${signed(body.realised_pnl)}`;
}

/* ── bots ─────────────────────────────────────────────────────────────────── */

/* Which monitor keys get a tile. A strategy can expose anything it likes, so
 * the rest are rendered generically in the detail panel rather than dropped --
 * a monitor nobody can see is not a monitor. */
const HEADLINE_MONITORS = ['regime', 'volatility', 'signals_emitted',
                           'upper_touches', 'lower_touches', 'mid_crossings'];

/* The bots page lists every bot you have, running or not.
 *
 * It used to read /api/v1/engine/bots, which is the engine's live view and
 * empty between runs — so a strategy somebody had just written was invisible
 * until a run happened to be in flight. /api/v1/bots answers the question the
 * page is actually asking by putting the saved strategies and the live report
 * side by side. The dashboard shows the live ones, through loadDashBots. */
async function loadBots() {
    let body;
    try { body = await api('/api/v1/bots'); }
    catch (e) { return; }
    const target = document.getElementById('botCards');
    const bots = body.bots || [];

    if (!bots.length) {
        target.innerHTML = '<p class="muted">'
            + 'No bots and no strategies. Write one on the '
            + '<a href="#" onclick="showSection(\'editor\')" class="link">Strategies</a> page.</p>';
        return;
    }

    const note = document.getElementById('botsEngineNote');
    if (note) {
        note.textContent = body.engine_available
            ? 'A run is in flight; live bots report once per bar.'
            : `No run in flight${body.reason ? ' — ' + body.reason : ''}. Saved strategies are listed as idle.`;
    }

    target.innerHTML = bots.map(b => b.live ? liveBotCard(b) : idleBotCard(b))
                           .join('');
    if (openBotId) { loadBotHistory(openBotId); loadBotSignals(openBotId); }
}

/* A strategy that exists but is not running. Shown because the page is about
 * what bots you have, and because the three-state check dot is the only place
 * that says whether it would even start. */
function idleBotCard(b) {
    const dot = b.check_ok === 1
        ? '<span class="status ok" title="checked, runnable"></span>'
        : b.check_ok === 0
        ? `<span class="status bad" title="${esc(b.check_error || 'has errors')}"></span>`
        : '<span class="status idle" title="not checked"></span>';
    /* Three reasons a strategy will not join the next run, and they need
     * different fixes: switch it on, check it, or point the run at its
     * symbol. "Idle" alone would not say which. */
    const off = b.enabled === false;
    const verdict = off ? 'Switched off — it will not join a run'
        : b.check_ok === 1 ? 'Checked and runnable — joins the next run on its symbol'
        : b.check_ok === 0 ? (b.check_error || 'Has errors')
        : 'Not checked yet, so it will be left out of a run';
    const control = off
        ? `<button onclick="enableBotStrategy(${b.strategy_id}, event)"
             class="btn sm">Enable</button>`
        : `<button onclick="disableBotStrategy(${b.strategy_id}, ${esc(JSON.stringify(b.name))}, event)"
             class="btn sm">Disable</button>`;
    return `<div onclick="openStrategyFromBots(${b.strategy_id})"
         class="bot draft ${off ? 'off' : ''}">
        <div class="bot-head">
            <div class="grow">
                <div class="row g8">${dot}<span class="bot-name truncate">${esc(b.name)}</span></div>
                <div class="bot-meta mono">${esc(b.symbol)}</div>
            </div>
            <div class="bot-side">${control}</div>
        </div>
        <p class="small">${esc(verdict)}</p>
        <p class="bot-note">Not running. Edited ${esc(shortTime(b.updated_at))}.</p>
    </div>`;
}

/* A bot the engine is reporting on, on the dashboard and the bots page alike.
 * The strategy's name when we know it, and the bot id underneath — the id is
 * what the engine's log and the detail panel are keyed by. */
function liveBotCard(b) {
    if (!b.status) {
        /* Null, not absent: the engine spawned this bot and it has never
         * reported. Showing it as silent beats it vanishing from the grid. */
        return `<div class="bot warn" style="cursor:default">
            <div class="bot-head" style="margin-bottom:8px">
                <span class="bot-name">${esc(b.name || b.bot_id)}</span>
                <span class="status warn small">Silent</span>
            </div>
            <p class="small muted">Spawned but has not reported a bar yet.</p>
        </div>`;
    }
    const s = b.status;
    const mon = s.monitors || {};
    const inflight = Object.entries(s.inflight || {});
    // Strategy-specific monitors only for a bot without a SubAccount; the
    // detail panel shows them all.
    const tiles = s.sub_account ? '' : HEADLINE_MONITORS.filter(k => k in mon).map(k =>
        `<div><div class="tile-label">${esc(k.replace(/_/g, ' '))}</div>
              <div class="tile-value">${esc(mon[k])}</div></div>`).join('');
    const stopped = s.stopped === true;
    // Only what is out of the ordinary; on/off is the button and the opacity.
    const badge = stopped ? '<span class="status warn small">Stopped</span>' : '';
    const builtIn = b.kind === 'engine' ? '<span class="faint small">built-in</span>' : '';
    /* Only a bot that came from one of your strategies can be switched off
     * from here: the engine's built-in bots are not rows in this database, so
     * there is nothing to set a flag on. */
    const control = (b.strategy_id && !stopped)
        ? `<button onclick="disableBotStrategy(${b.strategy_id}, ${esc(JSON.stringify(b.name))}, event)"
             class="btn sm danger"
             title="Stops this bot now and cancels its resting orders. Does not sell what it holds.">Stop</button>`
        : '';
    const symbol = b.symbol || s.symbol || '';
    const subtitle = `${symbol ? `${esc(symbol)} · ` : ''}bar ${int(s.bar_index)}`;
    return `<div onclick="openBotDetail('${esc(b.bot_id)}')" class="bot" title="${esc(b.bot_id)}">
        <div class="bot-head">
            <div class="grow">
                <div class="row g8"><span class="bot-name truncate">${esc(b.name)}</span>${builtIn}</div>
                <div class="bot-meta mono">${subtitle}</div>
            </div>
            <div class="bot-side">
                ${s.sub_account ? '' : `<div class="bot-cash">${num(s.balance, 0)}</div>`}
                ${badge}
                ${control}
            </div>
        </div>
        ${s.sub_account ? botPnl(s.sub_account, mon.signals_emitted) : ''}
        ${tiles ? `<div class="tiles">${tiles}</div>` : ''}
        ${s.bars_dropped ? `<p class="bot-warn">${int(s.bars_dropped)} bar(s) dropped</p>` : ''}
        ${inflight.length ? `<p class="bot-meta mt8">In flight: ${inflight.map(([k, v]) => `${esc(k)} ${esc(v)}`).join(', ')}</p>` : ''}
        ${stopped
            // Its state now, in place of the last decision it made before.
            ? `<p class="bot-note bad-text">Stopped: ${esc(s.stopped_reason || 'by request')}. Its position was left alone.</p>`
            : mon.last_decision ? `<p class="bot-note">${esc(mon.last_decision)}</p>` : ''}
    </div>`;
}

async function openStrategyFromBots(strategyId) {
    showSection('editor');
    await openStrategy(strategyId);
}

/* Switching a strategy off from the bots page, where you are most likely to
 * be when you notice it misbehaving. Same endpoint as the editor's toggle. */
async function disableBotStrategy(strategyId, name, event) {
    if (event) event.stopPropagation();   // do not also open the editor
    if (!confirm(`Switch "${name}" off?\n\n`
                 + 'Its bot stops immediately if a run is going, and its '
                 + 'resting orders are cancelled.\n\n'
                 + 'It does NOT sell what the strategy already holds — that '
                 + 'is a separate decision.')) {
        return;
    }
    await setStrategyEnabled(strategyId, false);
    loadBots();
    loadStrategies();
}

async function enableBotStrategy(strategyId, event) {
    if (event) event.stopPropagation();
    await setStrategyEnabled(strategyId, true);
    loadBots();
    loadStrategies();
}

/* The one call behind every on/off control. Reports what actually happened:
 * the flag always changes, and whether a live bot was stopped depends on
 * whether one was running. */
async function setStrategyEnabled(strategyId, enabled) {
    let result;
    try {
        result = await api(`/api/v1/strategies/${strategyId}/enabled`, {
            method: 'POST', body: JSON.stringify({enabled}),
        });
    } catch (e) {
        toast(e.message, 'error');
        return null;
    }
    if (result.error) {
        /* The urgent half failed. Said loudly, because somebody who pressed
         * this believes trading has stopped. */
        toast(result.error, 'error');
    } else if (result.stopped_now) {
        toast(`Switched off — bot ${result.bot_id} stopped, position left alone`);
    } else {
        toast(enabled ? 'Enabled — it joins the next run'
                      : 'Switched off — it was not running');
    }
    if (editorStrategy && editorStrategy.id === strategyId) {
        editorStrategy.enabled = result.enabled;
        setEnabledToggle(result.enabled);
    }
    return result;
}

function setEnabledToggle(enabled) {
    const box = document.getElementById('editorEnabled');
    const label = document.getElementById('editorEnabledLabel');
    box.disabled = false;
    box.checked = !!enabled;
    label.textContent = enabled ? 'Enabled' : 'Disabled';
    label.className = enabled ? '' : 'warn-text';
}

async function toggleEditorEnabled() {
    if (!editorStrategy) return;
    const wanted = document.getElementById('editorEnabled').checked;
    if (!wanted && !confirm(
            `Switch "${editorStrategy.name}" off?\n\n`
            + 'Its bot stops immediately if a run is going, and its resting '
            + 'orders are cancelled.\n\n'
            + 'It does NOT sell what the strategy already holds.')) {
        setEnabledToggle(true);
        return;
    }
    await setStrategyEnabled(editorStrategy.id, wanted);
    loadStrategies();
    loadBots();
}

async function restoreExamples() {
    try {
        const body = await api('/api/v1/strategies/seed-examples',
                               {method: 'POST'});
        const made = body.created || [];
        toast(made.length
            ? `Restored ${made.map(s => s.name).join(', ')}`
            : 'You already have all of them');
        if (made.length) { loadStrategies(); loadBots(); }
    } catch (e) {
        toast(e.message, 'error');
    }
}

/* The dashboard's live bots: the bots page's cards, running ones only. */
async function loadDashBots() {
    let body;
    try { body = await api('/api/v1/bots'); }
    catch (e) { return; }
    const live = (body.bots || []).filter(b => b.live);
    document.getElementById('dashBotCards').innerHTML = live.length
        ? live.map(liveBotCard).join('')
        : '<p class="muted">No bots reported.</p>';
}

/* The bot's SubAccount in one row: each figure with a line under it.
 * Equity and cash are shown against what the SubAccount started with. */
function botPnl(sub, signals) {
    const base = sub.start_value || sub.budget;
    const cell = (label, value, note, cls = '', noteCls = 'muted') =>
        `<div><div class="tile-label">${label}</div>
              <div class="tile-value ${cls}">${value}</div>
              <div class="small ${noteCls}">${note}</div></div>`;
    const share = v => base ? `${signed(v / base * 100, 2)}%` : '—';
    return `<div class="bot-pnl">
        ${cell('Realised', signed(sub.realised_pnl, 0), share(sub.realised_pnl),
               pnlClass(sub.realised_pnl), pnlClass(sub.realised_pnl))}
        ${cell('Unrealised', signed(sub.unrealised_pnl, 0), share(sub.unrealised_pnl),
               pnlClass(sub.unrealised_pnl), pnlClass(sub.unrealised_pnl))}
        ${cell('Equity', num(sub.equity, 0), `of ${num(base, 0)}`)}
        ${cell('Cash', num(sub.cash, 0), `of ${num(sub.budget, 0)}`)}
        ${cell('Signals', signals === undefined ? '—' : int(signals), `${int(sub.fills)} fills`)}
    </div>`;
}

function openBotDetail(botId) {
    openBotId = botId;
    showSection('bots', true);
    document.getElementById('botDetail').classList.remove('hidden');
    document.getElementById('botDetailName').textContent = botId;
    signalsLimit = SIGNALS_STEP;
    loadBotHistory(botId);
    loadBotSignals(botId);
}

function closeBotDetail() {
    openBotId = null;
    document.getElementById('botDetail').classList.add('hidden');
}

async function loadBotHistory(botId) {
    let body;
    try { body = await api(`/api/v1/engine/bots/${encodeURIComponent(botId)}/history?limit=200`); }
    catch (e) { return; }
    if (!body.available) return;
    const rows = body.history || [];
    const latest = rows.length ? rows[rows.length - 1] : null;
    const mon = latest ? (latest.monitors || {}) : {};

    document.getElementById('botDetailWhy').textContent =
        mon.last_decision || `${rows.length} report(s) kept of ${body.capacity} slots`;

    /* Every monitor, not just the headline ones. A strategy author who adds a
     * field should see it here without touching this file. */
    document.getElementById('botDetailMonitors').innerHTML =
        Object.entries(mon).filter(([k]) => k !== 'last_decision').map(([k, v]) =>
            `<div><div class="tile-label">${esc(k.replace(/_/g, ' '))}</div>
                 <div class="tile-value">${esc(v)}</div></div>`).join('') ||
        '<p class="muted">This strategy exposes no monitors.</p>';

    drawBotChart(rows);

    const tbody = document.getElementById('botHistoryTable');
    if (!rows.length) { emptyRow(tbody, 4, 'No reports kept.'); return; }
    tbody.innerHTML = rows.slice().reverse().map(r => `<tr>
        <td class="num">${int(r.bar_index)}</td>
        <td class="num">${shortTime(r.market_time)}</td>
        <td class="r num">${num(r.balance, 0)}</td>
        <td class="muted">${esc((r.monitors || {}).last_decision || '')}</td>
    </tr>`).join('');
}

/* ── signals ──────────────────────────────────────────────────────────────── */

const SIGNALS_STEP = 200;
let signalsLimit = SIGNALS_STEP;
const signalsShown = new WeakMap();      // <tbody> -> the rows it was built from

function moreSignals(load) {
    signalsLimit += SIGNALS_STEP;
    load();
}

/* What became of a signal: [status class, word, detail]. */
function signalResult(s) {
    const filled = s.filled_quantity
        ? `${int(s.filled_quantity)} @ ${num(s.filled_price)}` : '';
    switch (s.status) {
    case 'FILLED':    return ['live', 'Filled', filled];
    case 'PARTIAL':   return ['warn', 'Part filled', filled];
    case 'CANCELLED': return ['idle', 'Cancelled', [filled && `filled ${filled} first`, s.message].filter(Boolean).join('; ')];
    case 'REJECTED':  return ['bad', 'Rejected', s.message];
    case 'UNKNOWN':   return ['bad', 'Unknown', s.message];
    case 'NOT_SENT':  return ['idle', 'Not sent', s.message];
    case 'SENT':      return ['warn', 'Sent', 'no answer yet'];
    default:          return ['warn', 'Resting', filled && `${filled} so far`];
    }
}

/* The last bar of a repeated signal, without the date when it is the same day. */
function lastBar(s) {
    const [from, to] = [String(s.time), String(s.updated_at)];
    return from.slice(0, 10) === to.slice(0, 10) ? to.slice(11, 16) : shortTime(to);
}

/* Newest first. Rebuilt only when something changed, so a poll does not
 * disturb a selection or the scroll position. */
function renderSignals(prefix, body, withBot) {
    const tbody = document.getElementById(`${prefix}Table`);
    const rows = body.signals || [];
    const key = JSON.stringify(rows);
    document.getElementById(`${prefix}Note`).textContent = body.total > rows.length
        ? `latest ${int(rows.length)} of ${int(body.total)}` : `${int(body.total)} entries`;
    document.getElementById(`${prefix}More`).classList.toggle('hidden', body.total <= rows.length);
    if (signalsShown.get(tbody) === key) return;
    signalsShown.set(tbody, key);
    if (!rows.length) {
        emptyRow(tbody, withBot ? 7 : 6, 'No signals yet: the strategy has not asked to buy or sell.');
        return;
    }
    tbody.innerHTML = rows.slice().reverse().map(s => {
        const [cls, word, detail] = signalResult(s);
        const repeat = s.count > 1
            ? `<div class="small muted">${int(s.count)} bars, to ${lastBar(s)}</div>` : '';
        return `<tr>
        <td class="num nowrap">${shortTime(s.time)}${repeat}</td>
        ${withBot ? `<td>${esc(s.name)}<div class="small muted mono">${esc(s.symbol)}</div></td>` : ''}
        <td class="strong">${esc(s.action)}</td>
        <td class="r num">${s.quantity ? int(s.quantity) : '—'}</td>
        <td class="r num">${num(s.price)}</td>
        <td>${esc(s.reason || '—')}</td>
        <td><span class="status ${cls}">${word}</span>${detail ? `<div class="small muted">${esc(detail)}</div>` : ''}</td>
    </tr>`;
    }).join('');
}

async function loadBotSignals(botId) {
    let body;
    try { body = await api(`/api/v1/engine/bots/${encodeURIComponent(botId)}/signals?limit=${signalsLimit}`); }
    catch (e) { return; }
    if (body.available && botId === openBotId) renderSignals('botSignals', body, false);
}

/* From the run's own file, so it is there after the run too. */
async function loadRunSignals() {
    const panel = document.getElementById('runSignalsPanel');
    if (!panel || selectedRunId === null) return;
    const runId = selectedRunId;
    let body;
    try { body = await api(`/api/v1/runs/${runId}/signals?limit=${signalsLimit}`); }
    catch (e) { return; }
    if (!panel.isConnected || runId !== selectedRunId) return;
    panel.classList.toggle('hidden', !body.available);      // a run from before the history existed
    if (body.available) renderSignals('runSignals', body, true);
}

/* Colours for whatever a strategy decided to plot. Assigned by position so the
 * same series keeps its colour across polls, and two of them are never the
 * same shade of grey. Price is not in here: it has its own. */
const plotColour = i => chartTheme.plots[i % chartTheme.plots.length];

/* Axis labels for a run of market timestamps, at the coarsest granularity
 * that still tells them apart.
 *
 *   all in one day    HH:MM              a live run is 200 bars = 200 minutes
 *   within one year   MM-DD HH:MM
 *   across years      YY-MM-DD HH:MM
 *
 * Market time, not wall clock: a replay of September 2026 happened this
 * afternoon, and labelling it with this afternoon would make the chart a lie.
 *
 * Sliced from the ISO string rather than parsed into a Date. These stamps come
 * from Python's isoformat() and carry no offset, so handing them to `new Date`
 * invites the browser's timezone into a number that has nothing to do with it.
 * The format is fixed, so the slice is exact.
 *
 * Returns null when there are no usable stamps, which is the caller's signal
 * to fall back to bar numbers -- an empty axis would be worse than a crude one. */
function marketTimeLabels(stamps) {
    const usable = stamps.filter(s => typeof s === 'string' && s.length >= 16);
    if (!usable.length) return null;
    const granularity = new Set(usable.map(s => s.slice(0, 4))).size > 1 ? 'year'
        : new Set(usable.map(s => s.slice(0, 10))).size > 1 ? 'date'
        : 'time';
    return stamps.map(s => {
        if (typeof s !== 'string' || s.length < 16) return '';
        const time = s.slice(11, 16);
        if (granularity === 'time') return time;
        if (granularity === 'date') return `${s.slice(5, 10)} ${time}`;
        return `${s.slice(2, 10)} ${time}`;
    });
}

/* The full stamp for a tooltip, so shortening the axis loses nothing. */
function fullStampTooltip(stamps, extra) {
    return (items) => {
        const i = items[0].dataIndex;
        const stamp = stamps[i];
        const head = (typeof stamp === 'string')
            ? stamp.replace('T', ' ').slice(0, 19) : null;
        const tail = extra ? extra(i) : null;
        return [head, tail].filter(Boolean).join('  ·  ') || '';
    };
}

/* The span of a series, ignoring the nulls a warm-up leaves behind. */
function spanOf(values) {
    const numbers = values.filter(v => typeof v === 'number' && isFinite(v));
    if (!numbers.length) return null;
    return { lo: Math.min(...numbers), hi: Math.max(...numbers) };
}

/* Does this series belong on the price axis?
 *
 * By whether its range overlaps the price's, not by comparing midpoints. A
 * band, a moving average or a breakout level sits inside or beside the price;
 * an oscillator (RSI 0-100, a trend strength) does not come near it. Comparing
 * midpoints with a ratio got RSI right only by luck — at 50 against a 254
 * stock it just cleared the cutoff, and the same strategy on a 60 ETF would
 * have flattened the price into a line.
 *
 * The margin widens the price range by a tenth of its own height, so a band
 * that sits just outside the high and low still shares the axis instead of
 * being exiled for a rounding error. */
function sharesPriceAxis(series, price) {
    if (!series || !price) return true;
    const pad = Math.max((price.hi - price.lo) * 0.1, Math.abs(price.hi) * 0.01);
    return series.hi >= price.lo - pad && series.lo <= price.hi + pad;
}

function drawBotChart(rows) {
    const ctx = document.getElementById('botChart');
    if (!ctx) return;
    const stamps = rows.map(r => r.market_time);
    const labels = marketTimeLabels(stamps) || rows.map(r => int(r.bar_index));

    /* The price is always drawn. It comes from the bot, which is the process
     * that turned master's broadcast into the bar its strategy saw, so it is
     * the price the decisions were actually made against — not whatever the
     * broker would answer now. An indicator chart with no price to read the
     * indicators against is not a chart. */
    const closes = rows.map(r => (typeof r.close === 'number' && r.close > 0)
                                 ? r.close : null);
    const havePrice = closes.some(v => v !== null);

    /* Then whatever the strategy asked for, by name. Collected across the
     * whole window rather than from the last row, so a series that only
     * exists in one regime (the ADX strategy swaps its levels) does not
     * flicker in and out of the legend. */
    const plotKeys = [];
    rows.forEach(r => Object.keys(r.plots || {}).forEach(k => {
        if (!plotKeys.includes(k)) plotKeys.push(k);
    }));

    /* Older bots, and the engine's built-in BaseStrategy bots before they
     * grew plots(), report their bands as monitors instead. Picked up so
     * their chart is no worse than it was. */
    if (!plotKeys.length) {
        ['upper', 'middle', 'lower', 'high', 'low', 'avg_cost'].forEach(k => {
            if (rows.some(r => typeof (r.monitors || {})[k] === 'number')) {
                plotKeys.push(k);
            }
        });
    }

    const priceSpan = spanOf(closes);
    const datasets = [];
    let needsRightAxis = false;

    if (havePrice) {
        datasets.push({
            label: 'close', data: closes, yAxisID: 'y',
            borderColor: () => chartTheme.price, backgroundColor: () => chartTheme.priceFill,
            borderWidth: 1.5, pointRadius: 0, fill: true, tension: 0,
            order: 10,          // drawn behind the indicator lines
        });
    }

    plotKeys.forEach((key, i) => {
        const data = rows.map(r => {
            const v = (r.plots || {})[key];
            if (typeof v === 'number') return v;
            const m = (r.monitors || {})[key];
            return typeof m === 'number' ? m : null;
        });
        /* An oscillator on the price axis would flatten the price into a line.
         * Anything whose range does not reach the price gets the right-hand
         * axis, so a strategy author can plot one without knowing that. */
        const offScale = havePrice
            && !sharesPriceAxis(spanOf(data), priceSpan);
        if (offScale) needsRightAxis = true;
        datasets.push({
            label: key, data, yAxisID: offScale ? 'y2' : 'y',
            borderColor: () => plotColour(i),
            borderWidth: 1.5, pointRadius: 0, fill: false, tension: 0,
            borderDash: offScale ? [] : [4, 3],
            spanGaps: true,     // a warm-up gap is a gap, not a drop to zero
        });
    });

    if (!datasets.length) {
        /* Nothing to draw rather than a misleading line: before the first
         * report there is no price and no indicator. */
        datasets.push({ label: 'waiting for the first bar', data: [],
                        borderColor: () => chartTheme.empty });
    }

    const scales = {
        x: { ticks: { maxTicksLimit: 12 },
             grid: { display: false } },
        y: { position: 'left', grid: { color: () => chartTheme.grid },
             border: { display: false } },
    };
    if (needsRightAxis) {
        scales.y2 = { position: 'right', grid: { display: false },
                      border: { display: false } };
    }

    if (botChart) { botChart.destroy(); }
    botChart = new Chart(ctx, {
        type: 'line', data: { labels, datasets },
        options: {
            responsive: true, maintainAspectRatio: false, animation: false,
            plugins: {
                legend: { position: 'bottom', align: 'start' },
                tooltip: { callbacks: {
                    title: fullStampTooltip(
                        stamps, i => `bar ${int(rows[i].bar_index)}`),
                } },
            },
            scales,
            interaction: { mode: 'index', intersect: false },
        },
    });
}

/* ── runs ─────────────────────────────────────────────────────────────────── */

const RUN_STATUS = {
    starting: 'warn', running: 'live', finished: 'idle', stopped: 'idle', failed: 'bad',
};

let runsShown = [];          // the runs as last fetched
const rowHtml = new WeakMap();   // <tr> -> the markup it was built from

async function loadRuns() {
    const tbody = document.getElementById('runsTable');
    try { runsShown = await api('/api/v1/runs?limit=100'); }
    catch (e) { emptyRow(tbody, 9, e.message); return; }
    if (!runsShown.some(r => r.id === selectedRunId)) selectedRunId = null;
    if (!runsShown.length) {
        emptyRow(tbody, 9, 'No runs yet. Press “New Run”.');
        return;
    }
    renderRuns();
    if (selectedRunId !== null) { loadRunBots(); loadRunSignals(); loadRunLog(); }
}

/* Rows by element id, in order: each run, its error, and the open detail. */
function runRows() {
    return runsShown.flatMap(r => {
        const open = selectedRunId === r.id;
        const errorLines = (r.error || '').split('\n');
        const rows = [[`runRow${r.id}`, `<tr id="runRow${r.id}" class="clickable${open ? ' selected' : ''}" onclick="selectRun(${r.id})">
        <td class="num strong">${r.id}</td>
        <td><span class="status ${RUN_STATUS[r.status] || 'idle'}">${esc(r.status)}</span></td>
        <td>${esc(r.mode)}</td>
        <td class="mono">${esc(r.symbols)}</td>
        <td class="hide-md r num">${int(r.days)}</td>
        <td class="hide-md r num">${int(r.bars_served)}</td>
        <td class="r num ${pnlClass(r.pnl)}">${signed(r.pnl)}</td>
        <td class="hide-lg muted num">${shortTime(r.started_at)}</td>
        <td class="r nowrap">${r.ended_at
            ? `<button class="btn sm quiet" title="Remove from this list; its log stays on disk"
                 onclick="deleteRun(${r.id}, event)">Delete</button>` : ''}</td>
    </tr>`]];
        if (r.error) rows.push([`runError${r.id}`,
            `<tr id="runError${r.id}" class="row-error"><td colspan="9"><details onclick="event.stopPropagation()">`
            + `<summary>${esc(errorLines[errorLines.length - 1])}</summary>`
            + `<div class="row-error-body">${esc(r.error)}</div></details></td></tr>`]);
        if (open) rows.push(['runDetailRow', runDetailRowHtml(r.id)]);
        return rows;
    });
}

/* Replace only the rows whose markup changed. A row left in the document keeps
 * its scroll position, open error and Follow box; one taken out loses them. */
function renderRuns() {
    const tbody = document.getElementById('runsTable');
    const rows = runRows();
    const wanted = new Set(rows.map(([id]) => id));
    [...tbody.children].forEach(tr => { if (!wanted.has(tr.id)) tr.remove(); });
    let at = tbody.firstElementChild;
    for (const [id, html] of rows) {
        let tr = document.getElementById(id);
        if (tr && tr === at) {
            at = at.nextElementSibling;
            if (rowHtml.get(tr) === html) continue;
        }
        if (!tr || rowHtml.get(tr) !== html) {
            if (tr) tr.remove();
            const holder = document.createElement('tbody');
            holder.innerHTML = html;
            tr = holder.firstElementChild;
            rowHtml.set(tr, html);
        }
        tbody.insertBefore(tr, at);          // an unchanged row is moved, not rebuilt
    }
    while (at) { const next = at.nextElementSibling; at.remove(); at = next; }
}

/* The inline detail shown under the selected run: its per-bot results and log.
 * Ids are fixed because only one detail row exists at a time. */
function runDetailRowHtml(runId) {
    return `<tr id="runDetailRow" class="run-detail"><td colspan="9"><div class="run-detail-body">
        <section id="runBotsPanel" class="panel scroll-x hidden">
            <div class="panel-head"><h2 class="panel-title" id="runBotsTitle">Bots</h2></div>
            <table class="tbl"><thead><tr>
                <th>Bot</th><th class="r">Realised</th><th class="r">Unrealised</th>
                <th class="r">P&amp;L</th><th class="r hide-md">Equity</th>
                <th class="r hide-md">Signals</th><th class="r">Fills</th>
                <th class="r hide-md">Round trips</th>
            </tr></thead><tbody id="runBotsTable"></tbody></table>
        </section>
        <section id="runSignalsPanel" class="panel hidden">
            <div class="panel-head"><h2 class="panel-title">Signals</h2>
                <div class="row g12"><span class="small muted" id="runSignalsNote"></span>
                    <button onclick="moreSignals(loadRunSignals)" id="runSignalsMore" class="btn sm hidden">Show older</button></div>
            </div>
            <div class="scroll-box"><table class="tbl tight"><thead><tr><th>Time</th><th>Bot</th><th>Side</th><th class="r">Quantity</th><th class="r">Price</th><th>Reason</th><th>Result</th></tr></thead><tbody id="runSignalsTable"></tbody></table></div>
        </section>
        <section class="panel">
            <div class="panel-head">
                <h2 class="panel-title" id="logTitle">Run ${runId} log</h2>
                <div class="row g12">
                    <label class="check inline small"><input type="checkbox" id="logFollow"> Follow</label>
                    <button onclick="loadRunLog()" class="btn sm">Reload</button>
                </div>
            </div>
            <pre id="runLog" class="log">Loading…</pre>
        </section>
    </div></td></tr>`;
}

function selectRun(runId) {
    /* Click the open run again to collapse it. */
    selectedRunId = selectedRunId === runId && document.getElementById('runDetailRow') ? null : runId;
    signalsLimit = SIGNALS_STEP;
    renderRuns();
    if (selectedRunId !== null) { loadRunBots(); loadRunSignals(); loadRunLog(); }
}

async function deleteRun(runId, event) {
    event.stopPropagation();          // not also select it
    if (!confirm(`Remove run ${runId} from the list?\n\nIts log and report files stay on disk.`)) return;
    try {
        await api(`/api/v1/runs/${runId}/remove`, {method: 'POST'});
    } catch (e) { toast(e.message, 'error'); return; }
    if (selectedRunId === runId) selectedRunId = null;
    toast(`Run ${runId} removed`);
    loadRuns();
}

/* Each bot's result for the selected run, kept after the run ends. */
async function loadRunBots() {
    const panel = document.getElementById('runBotsPanel');
    const tbody = document.getElementById('runBotsTable');
    if (!panel || !tbody || selectedRunId === null) return;
    const runId = selectedRunId;
    let body;
    try { body = await api(`/api/v1/runs/${runId}/bots`); }
    catch (e) { panel.classList.add('hidden'); return; }
    if (!panel.isConnected || runId !== selectedRunId) return;   // closed or reselected meanwhile
    panel.classList.remove('hidden');
    document.getElementById('runBotsTitle').textContent = `Bots in run ${selectedRunId}`;
    if (!body.available) {
        emptyRow(tbody, 8, 'No per-bot results: the run is still going, or it ended before the engine saved them.');
        return;
    }
    const pct = (v, base) => base ? `<div class="small ${pnlClass(v)}">${signed(v / base * 100, 2)}%</div>` : '';
    tbody.innerHTML = body.bots.map(b => {
        const base = b.start_value || b.budget;
        return `<tr>
            <td><div class="strong">${esc(b.name || b.bot_id)}</div>
                <div class="small muted mono">${esc(b.symbol)}${b.stopped ? ' · stopped' : ''}</div></td>
            <td class="r num ${pnlClass(b.realised_pnl)}">${signed(b.realised_pnl, 0)}${pct(b.realised_pnl, base)}</td>
            <td class="r num ${pnlClass(b.unrealised_pnl)}">${signed(b.unrealised_pnl, 0)}${pct(b.unrealised_pnl, base)}</td>
            <td class="r num strong ${pnlClass(b.pnl)}">${signed(b.pnl, 0)}${pct(b.pnl, base)}</td>
            <td class="r num hide-md">${num(b.equity, 0)}<div class="small muted">of ${num(base, 0)}</div></td>
            <td class="r num hide-md">${b.signals === null || b.signals === undefined ? '—' : int(b.signals)}</td>
            <td class="r num">${int(b.fills)}</td>
            <td class="r num hide-md">${int(b.round_trips)}</td>
        </tr>`;
    }).join('') || '<tr><td colspan="8" class="tbl-empty">No bots in this run.</td></tr>';
}

const LOG_LINES = 500;
const logText = new WeakMap();   // log <pre> -> the text it shows

async function loadRunLog() {
    if (selectedRunId === null) return;
    const pre = document.getElementById('runLog');
    if (!pre) return;                       // no detail open (e.g. on another page)
    const runId = selectedRunId;
    let text;
    try { text = await apiText(`/api/v1/runs/${runId}/log?lines=${LOG_LINES}`); }
    catch (e) {
        // A failed poll keeps the log already shown, and where it is scrolled to.
        if (pre.isConnected && !logText.has(pre)) pre.textContent = `Could not read the log: ${e.message}`;
        return;
    }
    if (!pre.isConnected || runId !== selectedRunId) return;     // closed or reselected meanwhile
    if (text !== logText.get(pre)) {
        /* The log is a tail: lines dropped off its top move the rest up. */
        const lineHeight = parseFloat(getComputedStyle(pre).lineHeight);
        const top = pre.scrollTop - droppedLines(logText.get(pre) || '', text) * lineHeight;
        pre.innerHTML = colourLog(text);
        pre.scrollTop = top;
        logText.set(pre, text);
    }
    const follow = document.getElementById('logFollow');
    if (follow && follow.checked) pre.scrollTop = pre.scrollHeight;
}

/* How many lines at the top of `before` are gone from `after`, a later tail of
 * the same file; 0 when the two do not overlap. */
function droppedLines(before, after) {
    for (let at = 0, n = 0; at < before.length; n++) {
        if (after.startsWith(before.slice(at))) return n;
        const eol = before.indexOf('\n', at);
        if (eol < 0) break;
        at = eol + 1;
    }
    return 0;
}

/* A log line by its level tag: [ERR]/[CRT] and [WRN] get a tinted row and a
 * coloured tag; everything else stays as it is. */
const LOG_LEVEL = /^\[(ERR|CRT|WRN)\]/;
function colourLog(text) {
    return String(text).split('\n').map(line => {
        const m = LOG_LEVEL.exec(line);
        if (!m) return esc(line);
        const kind = m[1] === 'WRN' ? 'warn' : 'err';
        return `<span class="log-line ${kind}"><span class="log-tag">${esc(m[0])}</span>`
             + `${esc(line.slice(m[0].length))}</span>`;
    }).join('\n');
}
function openRunModal() {
    document.getElementById('runFormError').textContent = '';
    document.getElementById('runConfirm').checked = false;
    syncRunMode();
    document.getElementById('runModal').classList.add('active');
}

/* A real run has no replay: days, speed and start date mean nothing, and the
 * fund is a cap on a real account rather than the cash of a simulated one. */
function syncRunMode() {
    const real = document.getElementById('runMode').value === 'real';
    document.querySelectorAll('#runForm .sim-only')
        .forEach(el => el.classList.toggle('hidden', real));
    document.querySelectorAll('#runForm .real-only')
        .forEach(el => el.classList.toggle('hidden', !real));
    document.getElementById('runFundLabel').textContent = real ? 'Most to use' : 'Fund';
    document.getElementById('runIntro').textContent = real
        ? 'FinHub attaches to the real arenaxd you started, then starts the engine.'
        : 'FinHub will start the ArenaX server, wait for it, then start the engine.';
}
function closeRunModal() {
    document.getElementById('runModal').classList.remove('active');
}

async function submitRun(event) {
    event.preventDefault();
    const button = document.getElementById('runSubmit');
    const error = document.getElementById('runFormError');
    error.textContent = '';
    const mode = document.getElementById('runMode').value;
    const real = mode === 'real';
    const symbols = document.getElementById('runSymbols').value
                        .split(',').map(s => s.trim()).filter(Boolean);
    const fund = Number(document.getElementById('runFund').value);
    if (real) {
        if (!document.getElementById('runConfirm').checked) {
            error.textContent = 'Tick the acknowledgement first.';
            return;
        }
        if (!confirm(`Start a REAL run on ${symbols.join(', ')}?\n\n` +
                     `Your enabled, checked strategies for these symbols will ` +
                     `place real orders, using at most ${fund.toLocaleString()}.`)) return;
    }
    button.disabled = true;
    button.textContent = real ? 'Attaching to the real server, then starting the engine…'
                              : 'Starting the broker, then the engine…';
    try {
        const run = await api('/api/v1/runs', {
            method: 'POST',
            body: JSON.stringify({
                symbols,
                mode,
                confirm: real,
                interval: document.getElementById('runInterval').value,
                days: Number(document.getElementById('runDays').value),
                fund,
                speed: Number(document.getElementById('runSpeed').value),
                start_date: document.getElementById('runStart').value || '',
            }),
        });
        closeRunModal();
        toast(`Run ${run.id} started`, 'ok');
        selectRun(run.id);
        showSection('dashboard');
        loadRuns();
    } catch (e) {
        error.textContent = e.message;
    } finally {
        button.disabled = false;
        button.textContent = 'Start run';
    }
}

async function stopCurrentRun() {
    let sup;
    try { sup = await api('/api/v1/supervisor'); } catch (e) { return; }
    if (!sup.busy || sup.run_id === null) { toast('Nothing to stop'); return; }
    if (!confirm(`Stop run ${sup.run_id}? The engine cancels its resting ` +
                 `orders on the way out, then the broker is stopped too.`)) return;
    try {
        await api(`/api/v1/runs/${sup.run_id}`, { method: 'DELETE' });
        toast(`Run ${sup.run_id} stopped`, 'ok');
        refreshAll(); loadRuns();
    } catch (e) { toast(e.message, 'error'); }
}

/* ── account, positions, orders ───────────────────────────────────────────── */

async function loadAccount() {
    const tbody = document.getElementById('positionsTable');
    let body;
    try { body = await api('/api/v1/broker/account'); }
    catch (e) { emptyRow(tbody, 7, e.message); return; }

    const positions = body.positions || [];
    document.getElementById('posBalance').textContent = num(body.balance);
    const value = positions.reduce((a, p) => a + (p.market_value || 0), 0);
    const cost = positions.reduce((a, p) => a + (p.avg_cost || 0) * (p.quantity || 0), 0);
    const upnl = positions.reduce((a, p) => a + (p.unrealized_pnl || 0), 0);
    document.getElementById('posValue').textContent = num(value);
    document.getElementById('posCost').textContent = num(cost);
    const upnlEl = document.getElementById('posUpnl');
    upnlEl.textContent = signed(upnl);
    upnlEl.className = `stat-value ${pnlClass(upnl)}`;

    if (!positions.length) {
        emptyRow(tbody, 7, 'No positions. Buy something from Manual Trade, or start a run.');
        return;
    }
    tbody.innerHTML = positions.map(p => {
        const base = (p.avg_cost || 0) * (p.quantity || 0);
        const ret = base ? (p.unrealized_pnl / base) * 100 : null;
        return `<tr>
            <td class="mono strong">${esc(p.symbol)}</td>
            <td class="r num">${int(p.quantity)}</td>
            <td class="r num hide-md">${num(p.avg_cost)}</td>
            <td class="r num">${num(p.current_price)}</td>
            <td class="r num">${num(p.market_value)}</td>
            <td class="r num ${pnlClass(p.unrealized_pnl)}">${signed(p.unrealized_pnl)}</td>
            <td class="r num hide-sm ${pnlClass(ret)}">${ret === null ? '—' : signed(ret) + '%'}</td>
        </tr>`;
    }).join('');
}

/* An order's state as a status dot: done is green, resting is amber, and the
 * two ways of not happening (cancelled, refused) are told apart. */
const ORDER_KIND = {
    FILLED: 'ok', CANCELLED: 'idle', REJECTED: 'bad', PARTIAL: 'info',
};
function orderKind(status) {
    return ORDER_KIND[status] || 'warn';
}
/* The same state as a block, for the result of placing an order. */
function orderNotice(status) {
    return { ok: 'ok', bad: 'bad', warn: 'warn' }[orderKind(status)] || '';
}
const CANCELLABLE = new Set(['PLACED', 'COMMITTED_WAIT_MARKET_OPEN',
    'COMMITTED_WAIT_MATCHING', 'PARTIAL', 'PreSubmitted', 'Submitted',
    'PartFilled']);

async function loadOrders() {
    const tbody = document.getElementById('ordersTable');
    try { ordersShown = await api('/api/v1/broker/orders'); }
    catch (e) { emptyRow(tbody, 8, e.message); return; }
    renderOrders();
}

let ordersShown = { orders: [], parents: {} };   // the broker's last answer
const openParents = new Set();                    // parents whose parts are shown

function toggleParent(parentId) {
    if (!openParents.delete(parentId)) openParents.add(parentId);
    renderOrders();                               // from the last answer: no broker call
}

function renderOrders() {
    const tbody = document.getElementById('ordersTable');
    const orders = ordersShown.orders || [];
    if (!orders.length) { emptyRow(tbody, 8, 'No orders.'); return; }
    /* An order sent as part of a larger request sits under its parent, which
     * is not a broker order itself: its row adds up its parts (server side). */
    const parents = ordersShown.parents || {};
    const parts = {};
    const entries = [];
    for (const o of orders) {
        const pid = o.parent_id;
        if (pid && parents[pid]) {
            if (!parts[pid]) { parts[pid] = []; entries.push({ parent: pid, ...parents[pid] }); }
            parts[pid].push(o);
        } else {
            entries.push(o);
        }
    }
    entries.sort((a, b) => String(b.order_datetime).localeCompare(String(a.order_datetime)));
    tbody.innerHTML = entries.map(e => {
        if (!e.parent) {
            return orderRow(e.id || e.ordno || '', e, CANCELLABLE.has(String(e.status)) ? [e.id] : [], '');
        }
        const open = openParents.has(e.parent);
        const live = parts[e.parent].filter(o => CANCELLABLE.has(String(o.status))).map(o => o.id);
        return orderRow(e.parent, e, live, open ? 'parent-row open' : 'parent-row')
            + (open ? parts[e.parent].map(o => orderRow(o.id || o.ordno || '', o,
                  CANCELLABLE.has(String(o.status)) ? [o.id] : [], 'child-row')).join('') : '');
    }).join('');
}

/* One row of the orders table; `cancel` is the order ids its Cancel button pulls back. */
function orderRow(id, o, cancel, cls) {
    const parent = cls.startsWith('parent-row');
    const qty = parent ? `${int(o.filled_quantity)}/${int(o.quantity)}` : int(o.quantity);
    const caret = parent ? (cls.includes('open') ? '▾' : '▸') : '';
    return `<tr class="${cls}${parent ? ' clickable' : ''}"${parent
            ? ` data-parent="${esc(id)}" onclick="toggleParent(this.dataset.parent)" title="Sent as several orders; click to show them"` : ''}>
        <td class="mono"><span class="caret">${caret}</span>${esc(String(id).slice(0, 8))}</td>
        <td class="num muted">${esc(o.order_datetime)}</td>
        <td class="mono strong">${esc(o.symbol)}</td>
        <td class="${o.action === 'BUY' ? 'side-buy' : 'side-sell'}">${esc(o.action)}</td>
        <td class="r num">${qty}</td>
        <td class="r num">${num(o.price)}</td>
        <td><span class="status ${orderKind(o.status)}">${esc(o.status)}</span></td>
        <td class="r">${cancel.length
            ? `<button onclick="event.stopPropagation(); cancelOrders(${esc(JSON.stringify(cancel))})" class="btn sm danger">Cancel</button>`
            : '<span class="faint">—</span>'}</td>
    </tr>`;
}

async function cancelOrders(ids) {
    if (ids.length === 1) return cancelOne(ids[0]);
    if (!confirm(`Cancel the ${ids.length} open parts of this order?`)) return;
    for (const id of ids) {
        try {
            const res = await api(`/api/v1/broker/orders/${encodeURIComponent(id)}`,
                                  { method: 'DELETE' });
            if (res.status !== 'CANCELLED') {
                toast(`${id.slice(0, 8)}: ${res.status}${res.message ? ` (${res.message})` : ''}`, 'warn');
            }
        } catch (e) { toast(`${id.slice(0, 8)}: ${e.message}`, 'error'); }
    }
    loadOrders(); loadManualOrders();
}

async function cancelOne(orderId) {
    if (!confirm(`Cancel order ${orderId.slice(0, 8)}?`)) return;
    try {
        const res = await api(`/api/v1/broker/orders/${encodeURIComponent(orderId)}`,
                              { method: 'DELETE' });
        toast(`${orderId.slice(0, 8)}: ${res.status}`,
              res.status === 'CANCELLED' ? 'ok' : 'warn');
        loadOrders(); loadManualOrders();
    } catch (e) { toast(e.message, 'error'); }
}

async function cancelAll() {
    /* Spells out that a bot's orders go too. The shell's `cancel` does this
     * with no prompt at all, which is fine at a terminal and not fine behind
     * a button you can hit by accident. */
    if (!confirm('Cancel every order the broker will still cancel?\n\n' +
                 'This includes any resting order a running bot placed. The ' +
                 'bot will be told its order was cancelled, which it handles, ' +
                 'but it is the bot\'s plan you are changing.')) return;
    try {
        const res = await api('/api/v1/broker/orders/cancel-all', { method: 'POST' });
        toast(`${res.cancelled} cancelled of ${res.examined} examined`, 'ok');
        loadOrders(); loadManualOrders();
    } catch (e) { toast(e.message, 'error'); }
}

async function loadManualOrders() {
    const tbody = document.getElementById('manualOrdersTable');
    let rows;
    try { rows = await api('/api/v1/broker/manual-orders?limit=50'); }
    catch (e) { emptyRow(tbody, 7, e.message); return; }
    if (!rows.length) { emptyRow(tbody, 7, 'Nothing placed by hand yet.'); return; }
    /* The time is the broker's, the same market time the table above shows.
     * created_at is FinHub's wall clock, kept as a tooltip; rows recorded
     * before market_time existed have only that, and say so. */
    tbody.innerHTML = rows.map(o => `<tr>
        <td class="num muted"
            title="Recorded by FinHub at ${esc(shortTime(o.created_at))} (FinHub's clock)">${o.market_time
                ? esc(o.market_time)
                : `${shortTime(o.created_at)} <span class="faint small">FinHub clock</span>`}</td>
        <td class="mono">${esc(o.order_id.slice(0, 8))}</td>
        <td class="mono strong">${esc(o.symbol)}</td>
        <td class="${o.action === 'BUY' ? 'side-buy' : 'side-sell'}">${esc(o.action)}</td>
        <td class="r num">${int(o.quantity)}</td>
        <td class="r num">${num(o.price)}</td>
        <td><span class="status ${orderKind(o.status)}"
                ${o.status_live ? '' : 'title="Last known: the broker no longer lists this order"'}>${esc(o.status)}${o.status_live ? '' : ' ?'}</span>
            ${o.message ? `<p class="small faint">At placement: ${esc(o.message)}</p>` : ''}</td>
    </tr>`).join('');
}

/* ── market ───────────────────────────────────────────────────────────────── */

async function loadSnapshots() {
    const tbody = document.getElementById('snapshotTable');
    const symbols = document.getElementById('snapSymbols').value;
    try {
        const body = await api(`/api/v1/broker/snapshot?symbols=${encodeURIComponent(symbols)}`);
        const rows = body.snapshots || [];
        if (!rows.length) { emptyRow(tbody, 7, 'Nothing came back.'); return; }
        tbody.innerHTML = rows.map(s => s.error
            ? `<tr><td class="mono strong">${esc(s.symbol)}</td><td colspan="6" class="bad-text">${esc(s.error)}</td></tr>`
            : `<tr>
                <td class="mono strong">${esc(s.symbol)}</td>
                <td class="num muted">${shortTime(s.timestamp)}</td>
                <td class="r num strong">${num(s.close)}</td>
                <td class="r num">${num(s.open)}</td>
                <td class="r num">${num(s.high)}</td>
                <td class="r num">${num(s.low)}</td>
                <td class="r num">${int(s.volume)}</td>
            </tr>`).join('');
    } catch (e) { emptyRow(tbody, 7, e.message); }
}

async function loadKbars() {
    const symbol = document.getElementById('kbSymbol').value.trim();
    const start = document.getElementById('kbStart').value;
    const end = document.getElementById('kbEnd').value;
    const interval = document.getElementById('kbInterval').value;
    const note = document.getElementById('kbarsNote');
    if (!symbol || !start || !end) { note.textContent = 'Pick a symbol and both dates.'; return; }
    note.textContent = 'Loading…';
    try {
        const body = await api(`/api/v1/broker/kbars?symbol=${encodeURIComponent(symbol)}` +
            `&start=${start}&end=${end}&interval=${interval}`);
        const bars = body.kbars || [];
        note.textContent = `${int(bars.length)} bar(s) · ${start} to ${end}, both dates included.`;
        const ctx = document.getElementById('kbarsChart');
        if (kbarsChart) kbarsChart.destroy();
        kbarsChart = new Chart(ctx, {
            type: 'line',
            data: {
                labels: bars.map(b => shortTime(b.timestamp)),
                datasets: [{
                    label: `${symbol} close`, data: bars.map(b => b.close),
                    borderColor: () => chartTheme.line, borderWidth: 1.5, pointRadius: 0,
                    fill: false, tension: 0,
                }],
            },
            options: {
                responsive: true, maintainAspectRatio: false, animation: false,
                plugins: { legend: { display: false } },
                scales: {
                    x: { ticks: { maxTicksLimit: 10 }, grid: { display: false } },
                    y: { grid: { color: () => chartTheme.grid }, border: { display: false } },
                },
            },
        });
    } catch (e) { note.textContent = e.message; }
}

async function loadClock() {
    const panel = document.getElementById('clockPanel');
    try {
        const body = await api('/api/v1/broker/clock');
        const c = body.clock || {};
        /* Shown as the server sends them. These are naive Asia/Taipei values
         * and new Date() would reinterpret them as UTC, shifting every one by
         * eight hours. */
        const fields = [
            ['Market time', c.mock_current_time],
            ['Timeline origin', c.mock_init_time],
            ['Real time', c.real_current_time],
            ['Playback speed', c.playback_speed ? `${c.playback_speed}×` : '—'],
            ['Paused', c.paused ? 'yes' : 'no'],
            ['Market open', body.market_open ? 'yes' : 'no'],
        ];
        panel.innerHTML = fields.map(([k, v]) =>
            `<div><div class="tile-label">${esc(k)}</div>
                 <div class="tile-value">${esc(shortTime(v) === '—' ? v : shortTime(v))}</div></div>`).join('');
        document.getElementById('clockDisplay').textContent =
            shortTime(c.mock_current_time);
    } catch (e) {
        panel.innerHTML = `<p class="muted">${esc(e.message)}</p>`;
    }
}

/* ── manual trade ─────────────────────────────────────────────────────────── */

async function quoteForOrder() {
    const symbol = document.getElementById('ordSymbol').value.trim();
    const panel = document.getElementById('quotePanel');
    if (!symbol) { panel.textContent = 'Enter a symbol first.'; return; }
    panel.textContent = 'Fetching…';
    /* Same clock as the quote's timestamp; refreshed together so the two
     * times on this page never disagree. */
    loadMarketStatus();
    try {
        const body = await api(`/api/v1/broker/snapshot?symbols=${encodeURIComponent(symbol)}`);
        const s = (body.snapshots || [])[0];
        if (!s || s.error) { panel.textContent = (s && s.error) || 'No price.'; return; }
        panel.innerHTML = `
            <div class="row base g8"><span class="stat-value" style="margin-top:0">${num(s.close)}</span><span class="muted mono">${esc(s.symbol)}</span></div>
            <p class="small muted mt4">${shortTime(s.timestamp)} · day high ${num(s.high)}, low ${num(s.low)}</p>
            <div class="row g8 mt12">
                <button onclick="usePrice(${s.close})" class="btn sm">Use ${num(s.close)}</button>
                <button onclick="usePrice(${(s.close * 1.001).toFixed(2)})" class="btn sm">+0.1%</button>
                <button onclick="usePrice(${(s.close * 0.999).toFixed(2)})" class="btn sm">−0.1%</button>
            </div>`;
    } catch (e) { panel.textContent = e.message; }
}

function usePrice(price) {
    document.getElementById('ordPrice').value = price;
}

async function loadMarketStatus() {
    const el = document.getElementById('tradeMarketStatus');
    try {
        const body = await api('/api/v1/broker/clock');
        const open = body.market_open;
        el.innerHTML = `<span class="status ${open ? 'ok' : 'idle'}">` +
            `${open ? 'Open' : 'Closed'}</span> · market time ` +
            `<b class="mono">${shortTime((body.clock || {}).mock_current_time)}</b>` +
            `<p class="hint">A closed market does not refuse the order. Placed ` +
            `before the open, it waits for the open; placed after the ` +
            `13:30 close, a ROD order expires that day without filling.</p>`;
    } catch (e) { el.textContent = e.message; }
}

async function submitOrder(event) {
    event.preventDefault();
    const button = document.getElementById('ordSubmit');
    const out = document.getElementById('orderResult');
    const confirmed = document.getElementById('ordConfirm').checked;
    if (!confirmed) {
        out.innerHTML = '<p class="warn-text strong">Tick the acknowledgement first.</p>';
        return;
    }
    const payload = {
        symbol: document.getElementById('ordSymbol').value.trim().toUpperCase(),
        action: document.getElementById('ordAction').value,
        price: Number(document.getElementById('ordPrice').value),
        quantity: Number(document.getElementById('ordQty').value),
        lot: document.getElementById('ordLot').value,
        confirm: true,
    };
    if (!confirm(`${payload.action} ${payload.quantity} share(s) of ` +
                 `${payload.symbol} at ${payload.price}?`)) return;
    button.disabled = true;
    out.textContent = 'Placing…';
    try {
        const res = await api('/api/v1/broker/orders',
                              { method: 'POST', body: JSON.stringify(payload) });
        /* A rejection is a 200 with a REJECTED status, not an error: the broker
         * answered, it just said no, and the reason is the useful part. */
        const ok = res.status !== 'REJECTED';
        out.innerHTML = `<div class="notice compact ${orderNotice(res.status)}">
            <div class="notice-title">${esc(res.status)}</div>
            <p>${esc(res.message || '')}</p>
            <p class="small muted mono mt4">${esc(res.order_id)}</p>
        </div>`;
        toast(`${res.status}: ${res.message || payload.symbol}`, ok ? 'ok' : 'warn');
        document.getElementById('ordConfirm').checked = false;
        loadManualOrders();
    } catch (e) {
        out.innerHTML = `<p class="bad-text strong">${esc(e.message)}</p>`;
    } finally { button.disabled = false; }
}

/* ── environment ────────────────────────────────────────────────────────── */
const ENV_LEVEL = {
    danger: 'bad', warning: 'warn', info: '', ok: 'ok',
};
function envRows(rows) {
    return rows.filter(([, v]) => v !== undefined && v !== null && v !== '')
        .map(([k, v]) => `<div><dt>${esc(k)}</dt>` +
                         `<dd>${esc(String(v))}</dd></div>`).join('');
}
function versionOf(v) {
    if (!v || !v.version) return '';
    return v.commit ? `${v.version} (${v.commit}${v.dirty ? ', modified' : ''})` : v.version;
}
async function loadEnvironment() {
    let env;
    try { env = await api('/api/v1/environment'); }
    catch (e) {
        document.getElementById('envChecks').innerHTML =
            `<p class="bad-text strong">${esc(e.message)}</p>`;
        return;
    }
    document.getElementById('envChecks').innerHTML = env.checks.map(c =>
        `<div class="notice compact ${ENV_LEVEL[c.level] ?? ''}">` +
        `<span class="notice-title" style="margin-right:8px">${esc(c.level)}</span>${esc(c.text)}</div>`).join('');

    const ax = env.arenax, info = ax.info || {}, srv = info.server || {}, be = info.backend || {};
    const acct = info.broker_account;
    const sim = acct ? ({true: 'simulation', false: 'PRODUCTION'}[acct.simulation] ?? 'unknown') : '';
    document.getElementById('envArenax').innerHTML = ax.available ? envRows([
        ['URL', ax.url], ['Backend', be.name || ax.backend],
        ['Running', be.running === undefined ? '' : (be.running ? 'yes' : 'no')],
        ['Data', be.data_readiness], ['Version', versionOf(srv)],
        ['Instance', srv.instance], ['PID', srv.pid], ['Started', srv.started_at],
        ['Python', srv.python],
        ['Broker', acct ? `${acct.broker || ''} ${acct.account || ''}`.trim() : ''],
        ['Broker session', acct ? `${sim}${acct.connected ? ', connected' : ', not connected'}` : ''],
        ['Note', ax.reason],
    ]) : envRows([['URL', ax.url], ['Status', ax.reason || 'not reachable']]);

    const en = env.engine, eng = en.engine || {}, cfg = en.config || {};
    document.getElementById('envEngine').innerHTML = en.available ? envRows([
        ['Backend', cfg.backend_mode], ['Broker', cfg.broker],
        ['Symbols', (cfg.symbols || []).join(', ')], ['Session', en.session_id],
        ['Started', en.started_at], ['Version', versionOf(eng)], ['PID', eng.pid],
        ['Bound to ArenaX', eng.arenax_instance || '(not bound)'],
    ]) : envRows([['Status', en.reason || 'not reachable']]);

    const fh = env.finhub;
    document.getElementById('envFinhub').innerHTML = envRows([
        ['URL', fh.url], ['Version', fh.version_string], ['PID', fh.pid],
        ['Started', fh.started_at], ['Python', fh.python],
        ['ArenaX at', fh.arenax_url], ['Engine at', fh.engine_url],
        ['Database', fh.database], ['Run logs', fh.run_log_dir],
        ['Real runs for you', fh.may_trade_real ? 'allowed' : 'not allowed'],
    ]);

    const settings = info.settings || {};
    const names = Object.keys(settings).sort();
    document.getElementById('envSettings').innerHTML = names.length ? names.map(n =>
        `<tr><td class="mono small">${esc(n)}</td>` +
        `<td class="mono small">${esc(JSON.stringify(settings[n].value))}</td>` +
        `<td class="small muted">${esc(settings[n].from)}</td></tr>`).join('')
        : '<tr><td colspan="3" class="tbl-empty">No settings to show.</td></tr>';

    const children = (env.supervisor || {}).children || [];
    document.getElementById('envProcesses').textContent = children.length
        ? children.map(c => `${c.name} (pid ${c.pid}, ${c.alive ? 'running' : 'exited ' + c.exit_code})\n  ${c.argv.join(' ')}`).join('\n\n')
        : 'None. A server you started yourself does not appear here; its settings are above.';
}

/* ── audit ────────────────────────────────────────────────────────────────── */

async function loadAudit() {
    const tbody = document.getElementById('auditTable');
    let rows;
    try { rows = await api('/api/v1/audit?limit=200'); }
    catch (e) { emptyRow(tbody, 4, e.message); return; }
    if (!rows.length) { emptyRow(tbody, 4, 'Nothing logged yet.'); return; }
    tbody.innerHTML = rows.map(r => `<tr>
        <td class="num muted">${shortTime(r.timestamp)}</td>
        <td class="mono small">${esc(r.action)}</td>
        <td class="mono small">${esc(r.target)}</td>
        <td class="hide-lg small muted">${esc(r.details)}</td>
    </tr>`).join('');
}

/* ── polling ──────────────────────────────────────────────────────────────── */

function startPolling() {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(() => {
        if (!document.getElementById('autoRefresh').checked) return;
        if (document.hidden) return;   // no point polling a hidden tab
        const page = currentPage();
        loadStatus();
        loadBrokerLamp();
        if (page === 'dashboard') { loadEquity(); loadRoundTrips(); }
        if (page === 'bots') { loadBots(); }
        /* The clock is arenaxd's own, cheap on every backend. The order lists
         * are not polled: on a real backend each read is a call to the
         * broker, whose API is rate limited. */
        if (page === 'trade') { loadMarketStatus(); }
        /* loadRuns() refreshes the selected run's inline detail and log too. */
        if (page === 'runs') { loadRuns(); }
    }, POLL_MS);
}

/* ── strategies / editor ──────────────────────────────────────────────────────
 *
 * The editor itself is static/vendor/codemirror.bundle.js, which exposes
 * window.FinHubEditor and nothing else (see tools/editor/README.md). It is
 * created on first use rather than at boot, because most visits never open
 * this page and a 460 KB editor should not be mounted for them.
 *
 * Checking costs about a second — it is a subprocess in the CJTrade checkout,
 * most of which is importing TA-Lib — so it runs on save, on demand, and after
 * a long idle pause. Not per keystroke. */

const CHECK_IDLE_MS = 1200;

let editorView = null;
let editorStrategy = null;      // the row being edited, or null
let editorClean = '';           // the source as last saved
let checkTimer = null;

function editorIsDirty() {
    return !!(editorView && editorStrategy
              && FinHubEditor.getValue(editorView) !== editorClean);
}

async function ensureEditor() {
    if (editorView) return editorView;
    if (!window.FinHubEditor) {
        toast('The code editor failed to load. Reload the page.', 'error');
        return null;
    }
    editorView = FinHubEditor.create(
        document.getElementById('editorHost'), '', onEditorChanged);
    /* Completion over the strategy API. Best effort: without it CodeMirror
     * still completes Python keywords and the user's own names, so a failure
     * here must not stop the editor opening. */
    try {
        const ref = await api('/api/v1/strategies/api-reference');
        FinHubEditor.setApi(ref.entries || []);
        if (ref.error) {
            toast('Completion for the strategy API is unavailable: '
                  + ref.error, 'error');
        }
    } catch (e) {
        toast('Could not load the strategy API reference: ' + e.message,
              'error');
    }
    return editorView;
}

function onEditorChanged() {
    const dirty = editorIsDirty();
    document.getElementById('editorDirty').classList.toggle('hidden', !dirty);
    if (!dirty) return;
    /* A stored verdict described the stored text, so it stops applying the
     * moment the text changes. */
    setEditorStatus('Edited. Not checked yet.', 'idle');
    clearTimeout(checkTimer);
    checkTimer = setTimeout(() => checkStrategy(true), CHECK_IDLE_MS);
}

function setEditorStatus(message, kind) {
    const el = document.getElementById('editorStatus');
    el.textContent = message;
    el.className = 'small ' + (
        kind === 'ok' ? 'ok-text strong'
        : kind === 'error' ? 'bad-text strong'
        : kind === 'busy' ? 'muted'
        : 'faint');
}

function setEditorButtons(enabled) {
    ['editorSaveBtn', 'editorCheckBtn', 'editorDeleteBtn'].forEach(
        id => document.getElementById(id).disabled = !enabled);
}

async function loadStrategies(selectId) {
    const host = document.getElementById('strategyList');
    let rows;
    try {
        rows = await api('/api/v1/strategies');
    } catch (e) {
        host.innerHTML = `<p class="tbl-empty bad-text">${esc(e.message)}</p>`;
        return;
    }
    if (!rows.length) {
        host.innerHTML = '<p class="tbl-empty">'
            + 'Nothing yet. Press <b>New strategy</b>.</p>';
        return;
    }
    host.innerHTML = rows.map(s => {
        /* Three states, not two: never checked is not the same as checked and
         * broken, and a tick on unchecked text would be a lie. */
        const mark = s.last_check_ok === 1
            ? '<span class="status ok" title="checked, runnable"></span>'
            : s.last_check_ok === 0
            ? `<span class="status bad" title="${esc(s.last_check_error || 'has errors')}"></span>`
            : '<span class="status idle" title="not checked"></span>';
        const active = editorStrategy && editorStrategy.id === s.id;
        const off = s.enabled === false;
        return `<button onclick="openStrategy(${s.id})"
            class="list-item ${active ? 'active' : ''} ${off ? 'off' : ''}">
            <div class="row g8">${mark}
                <span class="strong truncate">${esc(s.name)}</span>
                ${off ? '<span class="small warn-text fixed">off</span>' : ''}</div>
            <div class="small muted" style="margin-left:14px"><span class="mono">${esc(s.symbol)}</span>
                · ${esc(shortTime(s.updated_at))}</div>
        </button>`;
    }).join('');
    if (selectId) await openStrategy(selectId);
}

async function openStrategy(id) {
    if (editorIsDirty() && !confirm(
            'This strategy has unsaved changes. Discard them?')) {
        return;
    }
    const view = await ensureEditor();
    if (!view) return;
    let s;
    try {
        s = await api(`/api/v1/strategies/${id}`);
    } catch (e) {
        toast(e.message, 'error');
        return;
    }
    editorStrategy = s;
    editorClean = s.source;
    FinHubEditor.setValue(view, s.source);
    FinHubEditor.showDiagnostics(view, []);
    document.getElementById('editorTitle').textContent = s.name;
    document.getElementById('editorSubtitle').textContent =
        `${s.symbol} · strategy #${s.id}`
        + (s.seeded_from ? ` · from the ${s.seeded_from} example` : '');
    document.getElementById('editorDirty').classList.add('hidden');
    document.getElementById('editorParams').classList.add('hidden');
    document.getElementById('editorDiagnostics').classList.add('hidden');
    setEditorButtons(true);
    setEnabledToggle(s.enabled !== false);
    setEditorStatus(
        s.last_check_ok === 1 ? 'Checked and runnable.'
        : s.last_check_ok === 0 ? (s.last_check_error || 'Has errors.')
        : 'Not checked yet.',
        s.last_check_ok === 1 ? 'ok' : s.last_check_ok === 0 ? 'error' : 'idle');
    loadStrategies();            // repaint the list so the active row shows
}

async function checkStrategy(quiet) {
    if (!editorView || !editorStrategy) return;
    clearTimeout(checkTimer);
    setEditorStatus('Checking…', 'busy');
    let result;
    try {
        result = await api('/api/v1/strategies/check', {
            method: 'POST',
            body: JSON.stringify({source: FinHubEditor.getValue(editorView)}),
        });
    } catch (e) {
        setEditorStatus(e.message, 'error');
        if (!quiet) toast(e.message, 'error');
        return;
    }
    renderCheck(result);
    return result;
}

function renderCheck(result) {
    const diags = result.diagnostics || [];
    FinHubEditor.showDiagnostics(editorView, diags);

    const panel = document.getElementById('editorDiagnostics');
    panel.classList.toggle('hidden', diags.length === 0);
    panel.innerHTML = diags.map(d => `
        <div class="small row top ${d.severity === 'warning' ? 'warn-text' : 'bad-text'}">
            <button onclick="gotoLine(${d.line})"
                class="link mono fixed">L${d.line}</button>
            <span>${esc(d.message)}</span>
        </div>`).join('');

    const params = result.params || [];
    const paramBox = document.getElementById('editorParams');
    paramBox.classList.toggle('hidden', params.length === 0);
    document.getElementById('editorParamList').innerHTML = params.map(p => {
        const lo = p.min === undefined || p.min === null ? '—' : p.min;
        const hi = p.max === undefined || p.max === null ? '—' : p.max;
        const bounds = (p.min !== undefined || p.max !== undefined)
            ? ` <span class="faint">(${esc(lo)} … ${esc(hi)})</span>` : '';
        return `<div class="param small">
            <div class="param-name">${esc(p.label)}</div>
            <div class="param-sub">${esc(String(p.default))}
                <span class="faint">${esc(p.kind)}</span>${bounds}</div>
        </div>`;
    }).join('');

    if (result.ok) {
        setEditorStatus(params.length
            ? `No problems. ${params.length} parameter(s) declared.`
            : 'No problems.', 'ok');
    } else {
        const n = diags.filter(d => d.severity !== 'warning').length;
        setEditorStatus(`${n} problem${n === 1 ? '' : 's'} — this will not run.`,
                        'error');
    }
}

function gotoLine(line) {
    if (!editorView) return;
    const doc = editorView.state.doc;
    const at = doc.line(Math.max(1, Math.min(doc.lines, line)));
    editorView.dispatch({selection: {anchor: at.from}, scrollIntoView: true});
    editorView.focus();
}

async function saveStrategy() {
    if (!editorView || !editorStrategy) return;
    const source = FinHubEditor.getValue(editorView);
    const btn = document.getElementById('editorSaveBtn');
    btn.disabled = true;
    try {
        await api(`/api/v1/strategies/${editorStrategy.id}`, {
            method: 'PUT', body: JSON.stringify({source}),
        });
        editorClean = source;
        document.getElementById('editorDirty').classList.add('hidden');
        toast('Saved');
        /* Check the saved text and record the verdict, so the dot in the list
         * means something without anyone pressing Check. */
        renderCheck(await api(
            `/api/v1/strategies/${editorStrategy.id}/check`, {method: 'POST'}));
        loadStrategies();
        loadBots();              // the check dot on its bot card just changed
    } catch (e) {
        toast(e.message, 'error');
    } finally {
        btn.disabled = false;
    }
}

function closeEditor() {
    editorStrategy = null;
    editorClean = '';
    if (editorView) {
        FinHubEditor.setValue(editorView, '');
        FinHubEditor.showDiagnostics(editorView, []);
    }
    document.getElementById('editorTitle').textContent = 'No strategy open';
    document.getElementById('editorSubtitle').textContent =
        'Pick one on the left, or make a new one';
    document.getElementById('editorDirty').classList.add('hidden');
    document.getElementById('editorParams').classList.add('hidden');
    document.getElementById('editorDiagnostics').classList.add('hidden');
    setEditorButtons(false);
    setEditorStatus('Nothing checked yet.', 'idle');
}

async function deleteStrategy() {
    if (!editorStrategy) return;
    if (!confirm(`Delete "${editorStrategy.name}"? This cannot be undone.`)) {
        return;
    }
    try {
        await api(`/api/v1/strategies/${editorStrategy.id}`, {method: 'DELETE'});
    } catch (e) {
        toast(e.message, 'error');
        return;
    }
    toast('Deleted');
    closeEditor();
    loadStrategies();
    /* The bots page lists strategies, so it is now showing one that no longer
     * exists. Repainted here rather than left to the poll, because the poll
     * only runs while that page is the open one. */
    loadBots();
}

/* The templates, from CJTrade. Loaded once per page: adding one over there
 * changes this dropdown with no edit here. */
let templatesLoaded = false;

async function loadTemplates() {
    if (templatesLoaded) return;
    const select = document.getElementById('strategyTemplate');
    try {
        const body = await api('/api/v1/strategies/templates');
        const list = body.templates || [];
        if (!list.length) return;        // keep the hardcoded fallback option
        select.innerHTML = list.map(t =>
            `<option value="${esc(t.kind)}" data-note="${esc(t.note || '')}">
                ${esc(t.label)}</option>`).join('');
        templatesLoaded = true;
        showTemplateNote();
    } catch (e) {
        /* The dropdown keeps its one fallback entry, so a new strategy is
         * still possible without the list. */
        console.warn('could not load the templates:', e.message);
    }
}

function showTemplateNote() {
    const select = document.getElementById('strategyTemplate');
    const option = select.options[select.selectedIndex];
    document.getElementById('strategyTemplateNote').textContent =
        (option && option.dataset.note) || '\u00a0';
}

async function openStrategyModal() {
    document.getElementById('strategyFormError').textContent = '';
    document.getElementById('strategyModal').classList.add('active');
    document.getElementById('strategyName').focus();
    await loadTemplates();
}

function closeStrategyModal() {
    document.getElementById('strategyModal').classList.remove('active');
}

async function submitStrategy(event) {
    event.preventDefault();
    const btn = document.getElementById('strategySubmit');
    const error = document.getElementById('strategyFormError');
    const name = document.getElementById('strategyName').value.trim();
    const symbol = document.getElementById('strategySymbol').value.trim();
    const kind = document.getElementById('strategyTemplate').value;

    error.textContent = '';
    btn.disabled = true;
    btn.textContent = 'Creating…';
    try {
        /* No source: the server fills it in from CJTrade's own template for
         * this kind, which is generated next to the API it demonstrates. */
        const created = await api('/api/v1/strategies', {
            method: 'POST', body: JSON.stringify({name, symbol, kind}),
        });
        closeStrategyModal();
        await loadStrategies(created.id);
        loadBots();              // it belongs on that page from now on
        toast(`Created "${created.name}"`);
    } catch (e) {
        error.textContent = e.message;
    } finally {
        btn.disabled = false;
        btn.textContent = 'Create';
    }
}

/* ── boot ─────────────────────────────────────────────────────────────────── */

window.addEventListener('popstate', () => showSection(currentPage(), false));

/* Chart colours, read from the theme's CSS tokens (style.css). */
let chartTheme = null;
function readChartTheme() {
    const css = getComputedStyle(document.documentElement);
    const v = name => css.getPropertyValue(name).trim();
    chartTheme = {
        line: v('--chart-line'), fill: v('--chart-fill'), grid: v('--chart-grid'),
        price: v('--chart-price'), priceFill: v('--chart-price-fill'),
        empty: v('--rule-2'), plots: v('--chart-plots').split(',').map(c => c.trim()),
        text: v('--muted'), rule: v('--rule'), tip: v('--ink'), tipText: v('--on-ink'),
    };
}
/* Charts share one look: hairline grid, small muted ticks, a square tooltip
 * in the ink colour. Set once here so no chart has to repeat it, and skipped
 * if the Chart.js script did not load (the numbers on the page still work). */
function styleCharts() {
    readChartTheme();
    if (!window.Chart) return;
    const d = Chart.defaults;
    d.font.family = "'IBM Plex Sans', system-ui, sans-serif";
    d.font.size = 11;
    d.color = chartTheme.text;
    d.borderColor = chartTheme.rule;
    d.plugins.tooltip.backgroundColor = chartTheme.tip;
    d.plugins.tooltip.titleColor = chartTheme.tipText;
    d.plugins.tooltip.bodyColor = chartTheme.tipText;
    d.plugins.tooltip.cornerRadius = 3;
    d.plugins.tooltip.padding = 8;
    d.plugins.tooltip.boxPadding = 4;
    d.plugins.legend.labels.usePointStyle = false;
    d.plugins.legend.labels.boxWidth = 16;
    d.plugins.legend.labels.boxHeight = 2;
}
// Colours are scriptable options, so an update re-reads them.
function restyleCharts() {
    styleCharts();
    if (window.Chart) Object.values(Chart.instances).forEach(c => c.update('none'));
}
document.addEventListener('DOMContentLoaded', async () => {
    styleCharts();
    syncThemeToggle();
    if (!token()) { window.location.href = '/login'; return; }
    bindSidebar();

    try {
        const me = await api('/api/v1/auth/me');
        document.getElementById('currentUserDisplay').textContent = me.username;
        document.getElementById('userAvatar').textContent = (me.username || '?').slice(0, 2);
        document.getElementById('userAvatar').dataset.tip = me.username;
    } catch (e) { return; }   // api() already redirected on a 401

    document.getElementById('runForm').addEventListener('submit', submitRun);
    document.getElementById('runMode').addEventListener('change', syncRunMode);
    document.getElementById('orderForm').addEventListener('submit', submitOrder);
    document.getElementById('strategyForm').addEventListener('submit', submitStrategy);

    // Default the kbars range to the last 30 days.
    const today = new Date();
    const prior = new Date(today.getTime() - 30 * 86400000);
    document.getElementById('kbEnd').value = today.toISOString().slice(0, 10);
    document.getElementById('kbStart').value = prior.toISOString().slice(0, 10);

    showSection(currentPage(), false);
    await refreshAll();
    loadClock();
    startPolling();
});
