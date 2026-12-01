/* ============================================================
   Cricket AI — Admin Console (STANDALONE)
   ------------------------------------------------------------
   Ye User App (Index.HTML / script.js) se poori tarah ALAG file
   hai — apna khud ka HTML/JS, apna khud ka login form.

   Kaise CONNECTED hai User App se:
   1. Same backend API (API_BASE) aur same database — Admin jo
      match-team publish karta hai, woh User App ke "Match Teams" page
      par subscription ke hisaab se match se 30 minute pehle unlock hoti hai.
      Koi extra sync/cron
      nahi chahiye — dono apps sirf ek hi backend ko hit karte hain.
   2. Same localStorage token keys use karta hai jo User App use
      karta hai — agar wahi browser mein pehle se ek admin-role
      account User App mein login hai, ye console use khud-ba-khud
      pehchaan leta hai (single sign-on jaisa feel).
   ============================================================ */

const API_BASE = (typeof window !== 'undefined' && window.CRICKET_API_BASE) || (
  typeof window !== 'undefined' && ['localhost', '127.0.0.1'].includes(window.location.hostname)
    ? 'http://127.0.0.1:8000'
    : ''
);

/* ---- Same keys as frontend/script.js (User App) — isliye session shared hai ---- */
const TOKEN_KEY = 'cricketai_access_token';
const REFRESH_KEY = 'cricketai_refresh_token';
const ADMIN_TOKEN_KEY = 'cricketai_admin_token';
const ROLE_OPTIONS = ['BAT', 'BOWL', 'AR', 'WK'];

function getToken() { return localStorage.getItem(TOKEN_KEY); }
function getRefreshToken() { return localStorage.getItem(REFRESH_KEY); }
function setTokens(access, refresh) {
  if (access) localStorage.setItem(TOKEN_KEY, access);
  if (refresh) localStorage.setItem(REFRESH_KEY, refresh);
}
function clearTokens() {
  localStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem(REFRESH_KEY);
}
function authHeaders() {
  const t = getToken();
  return t ? { Authorization: `Bearer ${t}` } : {};
}
function getAdminToken() { return localStorage.getItem(ADMIN_TOKEN_KEY); }
function setAdminToken(t) { if (t) localStorage.setItem(ADMIN_TOKEN_KEY, t); }
function clearAdminToken() { localStorage.removeItem(ADMIN_TOKEN_KEY); }

/* ---------------------------------------------------------------
   Fetch helpers
--------------------------------------------------------------- */
const API_TIMEOUT_MS = 60000;

async function apiRequest(method, path, payload, opts = {}) {
  const doFetch = () => {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), opts._timeoutMs || API_TIMEOUT_MS);
    return fetch(`${API_BASE}${path}`, {
      method,
      headers: {
        ...(payload !== undefined ? { 'Content-Type': 'application/json' } : {}),
        Accept: 'application/json',
        ...authHeaders(),
      },
      body: payload !== undefined ? JSON.stringify(payload) : undefined,
      signal: controller.signal,
    }).catch(err => {
      if (err.name === 'AbortError') {
        throw new Error(`Timed out waiting for ${path} (backend not responding after ${(opts._timeoutMs || API_TIMEOUT_MS) / 1000}s)`);
      }
      throw err;
    }).finally(() => clearTimeout(timer));
  };

  let res = await doFetch();

  if (res.status === 401 && getRefreshToken() && !opts._retried) {
    try {
      const rr = await fetch(`${API_BASE}/auth/refresh`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ refresh_token: getRefreshToken() }),
      });
      const rBody = await rr.json().catch(() => null);
      if (rr.ok && rBody) {
        const data = rBody.data !== undefined ? rBody.data : rBody;
        setTokens(data.access_token, data.refresh_token);
        return apiRequest(method, path, payload, { ...opts, _retried: true });
      } else {
        clearTokens();
      }
    } catch (e) { /* ignore, fall through to error below */ }
  }

  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const msg = (body && body.detail && body.detail.message) || (body && body.message) || `HTTP ${res.status}`;
    throw new Error(msg);
  }
  return body && body.data !== undefined ? body.data : body;
}

async function apiGet(path) { return apiRequest('GET', path); }
async function apiPost(path, payload, opts = {}) { return apiRequest('POST', path, payload === undefined ? {} : payload, opts); }

/* Admin-only requests — same as apiRequest but also attaches x-admin-token */
async function apiAdminRequest(method, path, payload) {
  const res = await fetch(`${API_BASE}${path}`, {
    method,
    headers: {
      ...(payload !== undefined ? { 'Content-Type': 'application/json' } : {}),
      Accept: 'application/json',
      ...authHeaders(),
      'x-admin-token': getAdminToken() || '',
    },
    body: payload !== undefined ? JSON.stringify(payload) : undefined,
  });
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const msg = (body && body.detail && body.detail.message) || (body && body.message) || `HTTP ${res.status}`;
    throw new Error(msg);
  }
  return body && body.data !== undefined ? body.data : body;
}
async function adminGet(path) { return apiAdminRequest('GET', path); }
async function adminPost(path, payload) { return apiAdminRequest('POST', path, payload === undefined ? {} : payload); }
async function adminDelete(path) { return apiAdminRequest('DELETE', path); }

/* ---------------------------------------------------------------
   Small utils
--------------------------------------------------------------- */
function initials(name) {
  if (!name) return '?';
  const parts = name.trim().split(/\s+/);
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}
function el(id) { return document.getElementById(id); }
function setText(id, text) { const e = el(id); if (e) e.textContent = text; }
function fmtNum(n, digits = 1) {
  if (n === null || n === undefined || Number.isNaN(n)) return '—';
  return typeof n === 'number' ? (Number.isInteger(n) ? n : n.toFixed(digits)) : n;
}
function safe(v, fallback = '—') { return (v === null || v === undefined || v === '') ? fallback : v; }
function esc(s) {
  return String(s === null || s === undefined ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}
function fmtDate(d) {
  if (!d) return '—';
  try { return new Date(d).toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' }); }
  catch (e) { return d; }
}
function showInlineError(id, msg) {
  const e = el(id);
  if (!e) return;
  e.style.display = 'block';
  e.textContent = msg;
}
function hideInlineError(id) {
  const e = el(id);
  if (e) e.style.display = 'none';
}
function loadingRow(msg) { return `<div class="loading-row">${esc(msg)}</div>`; }
function emptyHint(msg) { return `<div class="empty-hint">${esc(msg)}</div>`; }
function errorRow(msg) { return `<div class="inline-error" style="display:block">${esc(msg)}</div>`; }
function statCard(label, value, sub) {
  return `<div class="venue-stat"><span>${esc(label)}</span><b>${esc(value)}</b>${sub ? `<span>${esc(sub)}</span>` : ''}</div>`;
}

function showUnexpectedAdminError() {
  const banner = el('apiStatusBanner');
  if (!banner || banner.dataset.unexpectedErrorShown === 'true') return;
  banner.dataset.unexpectedErrorShown = 'true';
  banner.className = 'api-banner err-banner';
  banner.textContent = 'An unexpected admin-console error occurred. Refresh the page and try again.';
  banner.style.display = 'block';
}

window.addEventListener('error', (event) => {
  console.error('Unhandled admin-console error:', event.error || event.message);
  showUnexpectedAdminError();
});

window.addEventListener('unhandledrejection', (event) => {
  console.error('Unhandled admin-console promise rejection:', event.reason);
  showUnexpectedAdminError();
});

/* ---------------------------------------------------------------
   Global admin state
--------------------------------------------------------------- */
const state = { currentUser: null, pendingTwoFaToken: null };
const adminState = {
  subOffset: 0, subLimit: 25, subTotal: 0,
  authOffset: 0, authLimit: 25, authTotal: 0,
  payOffset: 0, payLimit: 25, payTotal: 0,
  errOffset: 0, errLimit: 25, errTotal: 0,
  auditOffset: 0, auditLimit: 25, auditTotal: 0,
  numTeams: 30, g2LastTeams: [], g2Match: {}, g2Cursor: 0,
  userOffset: 0, userLimit: 25, userTotal: 0, selectedUserId: null, selectedUser: null,
  matchStatus: '', editingMatchId: null, editingAdminMatchTeamId: null,
};
const pageLoadedOnce = new Set();

function isAdminUser() { return !!(state.currentUser && state.currentUser.role === 'admin'); }

/* ---------------------------------------------------------------
   Login (JWT — same /auth/* endpoints as the User App)
--------------------------------------------------------------- */
async function doAdminLogin() {
  hideInlineError('adminLoginError');
  const identifier = el('adminLoginIdentifier').value.trim();
  const password = el('adminLoginPassword').value;
  if (!identifier || !password) { showInlineError('adminLoginError', 'Username/email/phone aur password dono chahiye.'); return; }
  try {
    const data = await apiPost('/auth/login', { identifier, password, device_name: 'Admin Console' });
    if (data.requires_2fa) {
      state.pendingTwoFaToken = data.two_fa_token;
      const code = prompt('2FA is ON for this account — authenticator app se 6-digit code daalo:');
      if (!code) return;
      const data2 = await apiPost('/auth/2fa/login-verify', { two_fa_token: state.pendingTwoFaToken, code, device_name: 'Admin Console' });
      setTokens(data2.access_token, data2.refresh_token);
    } else {
      setTokens(data.access_token, data.refresh_token);
    }
    await restoreSession();
  } catch (e) {
    showInlineError('adminLoginError', e.message);
  }
}

async function doAdminForgotSendOtp() {
  hideInlineError('adminLoginError');
  const email = el('adminForgotEmail').value.trim();
  if (!email) { showInlineError('adminLoginError', 'Email required.'); return; }
  const btn = el('adminForgotSendOtpBtn');
  const original = btn.textContent;
  btn.disabled = true; btn.textContent = 'Sending…';
  try {
    const data = await apiPost('/auth/password/forgot', { email });
    el('adminForgotStep2').style.display = 'block';
    el('adminLoginError').className = 'inline-success';
    showInlineError('adminLoginError', `✅ ${data.message || 'Reset OTP bhej diya gaya hai.'}`);
  } catch (e) {
    el('adminLoginError').className = 'inline-error';
    showInlineError('adminLoginError', e.message);
  } finally {
    btn.disabled = false; btn.textContent = original;
  }
}

async function doAdminForgotReset() {
  hideInlineError('adminLoginError');
  el('adminLoginError').className = 'inline-error';
  const email = el('adminForgotEmail').value.trim();
  const otp = el('adminForgotOtp').value.trim();
  const new_password = el('adminForgotNewPassword').value;
  if (!email || !otp || !new_password) {
    showInlineError('adminLoginError', 'Email, OTP aur naya password teeno chahiye.');
    return;
  }
  try {
    const data = await apiPost('/auth/password/reset', { email, otp, new_password });
    setTokens(data.access_token, data.refresh_token);
    el('adminForgotPanel').style.display = 'none';
    el('adminForgotStep2').style.display = 'none';
    await restoreSession();
  } catch (e) {
    showInlineError('adminLoginError', e.message);
  }
}

async function restoreSession() {
  if (getToken()) {
    try {
      const me = await apiGet('/auth/me');
      state.currentUser = me;
    } catch (e) {
      clearTokens();
      state.currentUser = null;
    }
  }
  updateAdminChrome();
  await renderAdminGate();
}

function updateAdminChrome() {
  const loggedIn = !!state.currentUser;
  const nameLabel = el('userNameLabel'), planLabel = el('userPlanLabel'), avatar = el('userAvatar');
  const topbarLogout = el('adminTopbarLogoutBtn');
  topbarLogout.style.display = loggedIn ? 'inline-flex' : 'none';
  if (loggedIn) {
    const u = state.currentUser;
    nameLabel.textContent = u.full_name || u.username;
    planLabel.textContent = u.role === 'admin' ? 'Admin' : 'Not an admin account';
    avatar.textContent = initials(u.full_name || u.username);
  } else {
    nameLabel.textContent = 'Not logged in';
    planLabel.textContent = 'Admin login required';
    avatar.textContent = '?';
  }
}

function doAdminLogout() {
  clearTokens();
  state.currentUser = null;
  updateAdminChrome();
  renderAdminGate();
}

/* ---------------------------------------------------------------
   Gate: login -> role check -> admin-token check -> panel
--------------------------------------------------------------- */
async function renderAdminGate() {
  const loginBox = el('adminLoginBox');
  const denied = el('adminAccessDenied');
  const gate = el('adminTokenGate');
  const panel = el('adminPanelBox');

  if (!state.currentUser) {
    loginBox.style.display = 'block'; denied.style.display = 'none';
    gate.style.display = 'none'; panel.style.display = 'none';
    return;
  }
  loginBox.style.display = 'none';

  if (!isAdminUser()) {
    denied.style.display = 'block'; gate.style.display = 'none'; panel.style.display = 'none';
    return;
  }
  denied.style.display = 'none';

  const token = getAdminToken();
  if (!token) {
    gate.style.display = 'block';
    panel.style.display = 'none';
    return;
  }

  try {
    await adminGet('/admin/seasons');
    gate.style.display = 'none';
    panel.style.display = 'block';
    showAdminTab('overview');
    loadAdminOverview();
  } catch (e) {
    clearAdminToken();
    gate.style.display = 'block';
    panel.style.display = 'none';
    if (el('adminTokenGateError')) {
      showInlineError('adminTokenGateError', 'Stored admin token is invalid or expired. Please enter the correct token.');
    }
  }
}

/* ---------------------------------------------------------------
   Setup — event wiring
--------------------------------------------------------------- */
function setupAdminConsole() {
  el('adminLoginBtn').addEventListener('click', doAdminLogin);
  el('adminLoginPassword').addEventListener('keydown', (e) => { if (e.key === 'Enter') doAdminLogin(); });
  el('adminTopbarLogoutBtn').addEventListener('click', doAdminLogout);
  el('adminSignupLink').addEventListener('click', () => {
    el('adminSignupPanel').style.display = 'block';
    el('adminForgotPanel').style.display = 'none';
    hideInlineError('adminLoginError');
  });
  el('adminBackToLoginFromSignup').addEventListener('click', () => {
    el('adminSignupPanel').style.display = 'none';
    hideInlineError('adminLoginError');
  });
  el('adminForgotPasswordLink').addEventListener('click', () => {
    el('adminForgotPanel').style.display = 'block';
    el('adminSignupPanel').style.display = 'none';
    el('adminForgotEmail').value = el('adminLoginIdentifier').value.includes('@') ? el('adminLoginIdentifier').value.trim() : '';
    el('adminForgotEmail').focus();
  });
  el('adminBackToLoginLink').addEventListener('click', () => {
    el('adminForgotPanel').style.display = 'none';
    el('adminForgotStep2').style.display = 'none';
    hideInlineError('adminLoginError');
  });
  el('adminForgotSendOtpBtn').addEventListener('click', doAdminForgotSendOtp);
  el('adminForgotResetBtn').addEventListener('click', doAdminForgotReset);
  el('adminAccessDeniedLogoutBtn').addEventListener('click', doAdminLogout);
  el('adminLogoutBtn').addEventListener('click', doAdminLogout);

  document.querySelectorAll('.pw-toggle-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      const input = el(btn.dataset.target);
      if (!input) return;
      input.type = input.type === 'password' ? 'text' : 'password';
      btn.textContent = input.type === 'password' ? '👁' : '🙈';
    });
  });

  el('adminTokenSaveBtn').addEventListener('click', async () => {
    const v = el('adminTokenInputField').value.trim();
    hideInlineError('adminTokenGateError');
    if (!v) { showInlineError('adminTokenGateError', 'Token daalo pehle.'); return; }
    setAdminToken(v);
    try {
      await adminGet('/admin/seasons');
      renderAdminGate();
      showAdminTab('overview');
      loadAdminOverview();
    } catch (e) {
      clearAdminToken();
      showInlineError('adminTokenGateError', `Token invalid lag raha hai: ${e.message}`);
    }
  });

  el('adminTokenClearBtn').addEventListener('click', () => {
    clearAdminToken();
    renderAdminGate();
  });

  document.querySelectorAll('[data-admintab]').forEach(tab => {
    tab.addEventListener('click', () => showAdminTab(tab.dataset.admintab));
  });

  el('adminOverviewRefreshBtn').addEventListener('click', loadAdminOverview);
  el('adminRevenueRefreshBtn').addEventListener('click', loadAdminRevenue);
  el('adminPredLogsRefreshBtn').addEventListener('click', loadAdminPredLogs);
  el('adminWalRefreshBtn').addEventListener('click', loadAdminWalStatus);
  el('adminModelRefreshBtn').addEventListener('click', loadAdminModelStatus);
  el('adminSeasonsRefreshBtn').addEventListener('click', loadAdminSeasons);

  el('adminSubLoadBtn').addEventListener('click', () => { adminState.subOffset = 0; loadAdminSubscriptions(); });
  el('adminSubPrevBtn').addEventListener('click', () => { adminState.subOffset = Math.max(0, adminState.subOffset - adminState.subLimit); loadAdminSubscriptions(); });
  el('adminSubNextBtn').addEventListener('click', () => { adminState.subOffset += adminState.subLimit; loadAdminSubscriptions(); });

  el('adminUserSearchBtn').addEventListener('click', () => { adminState.userOffset = 0; loadAdminUserDirectory(); });
  el('adminUserSearchInput').addEventListener('keydown', (e) => { if (e.key === 'Enter') { adminState.userOffset = 0; loadAdminUserDirectory(); } });
  el('adminUserStatusFilter').addEventListener('change', () => { adminState.userOffset = 0; loadAdminUserDirectory(); });
  el('adminUserDirectoryRefreshBtn').addEventListener('click', loadAdminUserDirectory);
  el('adminUserPrevBtn').addEventListener('click', () => { adminState.userOffset = Math.max(0, adminState.userOffset - adminState.userLimit); loadAdminUserDirectory(); });
  el('adminUserNextBtn').addEventListener('click', () => { adminState.userOffset += adminState.userLimit; loadAdminUserDirectory(); });
  el('adminUserDirectoryTable').addEventListener('click', onAdminUserDirectoryClick);
  el('adminUserDetailsCloseBtn').addEventListener('click', () => { el('adminUserDetailsPanel').style.display = 'none'; });
  el('adminUserToggleBlockBtn').addEventListener('click', toggleAdminUserBlock);
  el('adminUserResetPasswordBtn').addEventListener('click', resetAdminUserPassword);
  el('adminUserDeleteBtn').addEventListener('click', deleteAdminUser);

  el('adminAuthPrevBtn').addEventListener('click', () => { adminState.authOffset = Math.max(0, adminState.authOffset - adminState.authLimit); loadAdminAuthUsers(); });
  el('adminAuthNextBtn').addEventListener('click', () => { adminState.authOffset += adminState.authLimit; loadAdminAuthUsers(); });

  el('adminPayLoadBtn').addEventListener('click', () => { adminState.payOffset = 0; loadAdminPayments(); });
  el('adminPayPrevBtn').addEventListener('click', () => { adminState.payOffset = Math.max(0, adminState.payOffset - adminState.payLimit); loadAdminPayments(); });
  el('adminPayNextBtn').addEventListener('click', () => { adminState.payOffset += adminState.payLimit; loadAdminPayments(); });

  el('adminErrPrevBtn').addEventListener('click', () => { adminState.errOffset = Math.max(0, adminState.errOffset - adminState.errLimit); loadAdminErrorLogs(); });
  el('adminErrNextBtn').addEventListener('click', () => { adminState.errOffset += adminState.errLimit; loadAdminErrorLogs(); });
  el('adminAuditRefreshBtn').addEventListener('click', () => { adminState.auditOffset = 0; loadAdminAuditLogs(); });
  el('adminAuditActionInput').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') { adminState.auditOffset = 0; loadAdminAuditLogs(); }
  });
  el('adminAuditPrevBtn').addEventListener('click', () => {
    adminState.auditOffset = Math.max(0, adminState.auditOffset - adminState.auditLimit);
    loadAdminAuditLogs();
  });
  el('adminAuditNextBtn').addEventListener('click', () => {
    adminState.auditOffset += adminState.auditLimit;
    loadAdminAuditLogs();
  });
  el('adminDataValidationRefreshBtn').addEventListener('click', loadAdminDataValidation);

  el('adminCacheClearAllBtn').addEventListener('click', () => runAdminAction(
    () => adminPost('/admin/cache/clear', {}), 'adminCacheResult', 'Saara cache clear kiya.'));
  el('adminCacheClearOneBtn').addEventListener('click', () => {
    const name = el('adminCachePlayerInput').value.trim();
    if (!name) { el('adminCacheResult').textContent = 'Player name daalo.'; return; }
    runAdminAction(() => adminPost('/admin/cache/clear', { player_name: name }), 'adminCacheResult', `'${name}' ka cache clear kiya.`);
  });
  el('adminCachePruneBtn').addEventListener('click', () => runAdminAction(
    () => adminPost('/admin/cache/prune', {}), 'adminCacheResult', 'Expired cache prune kiya.'));

  el('adminBackupBtn').addEventListener('click', () => runAdminAction(
    () => adminPost('/admin/backup', {}), 'adminMaintResult', 'Backup ban gaya.'));
  el('adminRecalcBtn').addEventListener('click', () => {
    if (!confirm('Poore DB ke fantasy points recalculate karoge? Large DB pe slow ho sakta hai.')) return;
    runAdminAction(() => adminPost('/admin/recalculate-fp', {}), 'adminMaintResult', 'Fantasy points recalculate ho gaye.');
  });

  el('adminSubTable').addEventListener('click', onAdminSubTableClick);
  el('adminAuthUsersTable').addEventListener('click', onAdminAuthTableClick);

  el('adminMatchCreateNewBtn').addEventListener('click', () => openAdminMatchForm());
  el('adminMatchSaveBtn').addEventListener('click', saveAdminMatch);
  el('adminMatchCancelBtn').addEventListener('click', () => {
    el('adminMatchFormCard').style.display = 'none';
    el('adminMatchId').disabled = false;
    resetAdminMatchForm();
  });
  el('adminMatchStatusTabs').addEventListener('click', (event) => {
    const tab = event.target.closest('[data-matchstatus]');
    if (!tab) return;
    el('adminMatchStatusTabs').querySelectorAll('.tt-tab').forEach(item => item.classList.remove('active'));
    tab.classList.add('active');
    adminState.matchStatus = tab.dataset.matchstatus === 'all' ? '' : tab.dataset.matchstatus;
    loadAdminMatches();
  });
  el('adminMatchesTable').addEventListener('click', onAdminMatchesClick);

  el('amtRefreshBtn').addEventListener('click', loadAdminMatchTeamsTable);
  el('amtAuditRefreshBtn').addEventListener('click', loadAdminMatchTeamsAudit);
  el('amtPublishBtn').addEventListener('click', publishAdminMatchTeam);
  el('amtCancelEditBtn').addEventListener('click', cancelAdminMatchTeamEdit);
  if (el('adminAutoGenerateBtn')) el('adminAutoGenerateBtn').addEventListener('click', adminAutoGenerateTeam);
  if (el('adminHistoryBtn')) el('adminHistoryBtn').addEventListener('click', loadAdminBestTeamHistory);

  const setAdminTeamCount = count => {
    const val = parseInt(count, 10) || 30;
    adminState.numTeams = val;
    ['adminGenTtTabs', 'adminMbTtTabs'].forEach(tabId => {
      const tabs = el(tabId);
      if (!tabs) return;
      tabs.querySelectorAll('.tt-tab').forEach(tab => {
        tab.classList.toggle('active', parseInt(tab.dataset.admintt, 10) === val);
      });
    });
  };
  ['adminGenTtTabs', 'adminMbTtTabs'].forEach(tabId => {
    const tabs = el(tabId);
    if (!tabs) return;
    tabs.querySelectorAll('.tt-tab').forEach(tab => {
      tab.addEventListener('click', () => setAdminTeamCount(tab.dataset.admintt));
    });
  });

  const modeTabs = el('adminGenModeTabs');
  if (modeTabs) {
    modeTabs.querySelectorAll('.tt-tab').forEach(tab => {
      tab.addEventListener('click', () => {
        modeTabs.querySelectorAll('.tt-tab').forEach(t => t.classList.remove('active'));
        tab.classList.add('active');
        const isAi = tab.dataset.genmode === 'ai';
        if (el('adminGenModeAi')) el('adminGenModeAi').style.display = isAi ? 'block' : 'none';
        if (el('adminGenModeManual')) el('adminGenModeManual').style.display = isAi ? 'none' : 'block';
      });
    });
  }

  if (el('adminMbTeam1AutoBtn')) {
    el('adminMbTeam1AutoBtn').addEventListener('click', () => autofillAdminManualSquadFromAI('adminMbTeam1Name', 'adminMbTeam1List', 'adminMbTeam1AutoStatus', 'adminMbTeam1AutoBtn'));
  }
  if (el('adminMbTeam2AutoBtn')) {
    el('adminMbTeam2AutoBtn').addEventListener('click', () => autofillAdminManualSquadFromAI('adminMbTeam2Name', 'adminMbTeam2List', 'adminMbTeam2AutoStatus', 'adminMbTeam2AutoBtn'));
  }

  if (el('adminMbTeam1BulkBtn')) {
    el('adminMbTeam1BulkBtn').addEventListener('click', () => handleAdminBulkAddPlayers('adminMbTeam1List', 'adminMbTeam1Bulk', 'adminMbTeam1Status', 'adminMbTeam1BulkBtn'));
  }
  if (el('adminMbTeam2BulkBtn')) {
    el('adminMbTeam2BulkBtn').addEventListener('click', () => handleAdminBulkAddPlayers('adminMbTeam2List', 'adminMbTeam2Bulk', 'adminMbTeam2Status', 'adminMbTeam2BulkBtn'));
  }
  if (el('adminMbTeam1AddBtn')) {
    el('adminMbTeam1AddBtn').addEventListener('click', () => addAdminManualPlayerRow('adminMbTeam1List'));
  }
  if (el('adminMbTeam2AddBtn')) {
    el('adminMbTeam2AddBtn').addEventListener('click', () => addAdminManualPlayerRow('adminMbTeam2List'));
  }
  if (el('adminMbGenerateBtn')) {
    el('adminMbGenerateBtn').addEventListener('click', adminBuildManualTeam);
  }
  if (el('amtDeleteAllBtn')) {
    el('amtDeleteAllBtn').addEventListener('click', adminDeleteAllMatchTeams);
  }
  if (el('adminClearGenTeamsBtn')) {
    el('adminClearGenTeamsBtn').addEventListener('click', adminClearGenTeams);
  }
  if (el('amtPublishAllBtn')) {
    el('amtPublishAllBtn').addEventListener('click', adminPublishAllGeneratedTeams);
  }
  if (el('adminPublishAllGenBtn')) {
    el('adminPublishAllGenBtn').addEventListener('click', adminPublishAllGeneratedTeams);
  }

  // Seed 11 initial rows for team 1 & team 2 if empty
  const t1List = el('adminMbTeam1List');
  const t2List = el('adminMbTeam2List');
  if (t1List && !t1List.children.length) {
    for (let i = 0; i < 11; i++) addAdminManualPlayerRow('adminMbTeam1List');
  }
  if (t2List && !t2List.children.length) {
    for (let i = 0; i < 11; i++) addAdminManualPlayerRow('adminMbTeam2List');
  }

  el('amtTable').addEventListener('click', onAdminMatchTeamsTableClick);
  el('adminPublishedPitchCloseBtn').addEventListener('click', () => { el('adminPublishedPitchCard').style.display = 'none'; });

  el('hamburgerBtn').addEventListener('click', () => {
    el('sidebar').classList.toggle('open');
    el('sidebarScrim').classList.toggle('open');
  });
  el('sidebarScrim').addEventListener('click', () => {
    el('sidebar').classList.remove('open');
    el('sidebarScrim').classList.remove('open');
  });
}

async function runAdminAction(fn, resultElId, successMsg) {
  const box = el(resultElId);
  box.textContent = 'Working…';
  try {
    const data = await fn();
    const extra = data.rows_deleted !== undefined ? ` (${data.rows_deleted} rows)`
      : data.rows_updated !== undefined ? ` (${data.rows_updated} rows)`
      : data.backup_path ? ` → ${data.backup_path}`
      : '';
    box.textContent = `✅ ${successMsg}${extra}`;
  } catch (e) {
    box.textContent = `❌ ${e.message}`;
  }
}

function matchDateInputValue(value) {
  if (!value) return '';
  return matchDateInputValueInIst(value) || String(value).slice(0, 16);
}

function resetAdminMatchForm() {
  adminState.editingMatchId = null;
  setText('adminMatchFormTitle', 'Create Match');
  setText('adminMatchSaveBtn', 'Save Match');
  ['adminMatchId', 'adminMatchTeam1', 'adminMatchTeam2', 'adminMatchDate', 'adminMatchVenue', 'adminMatchSeries', 'adminMatchCity', 'adminMatchNotes']
    .forEach(id => { el(id).value = ''; });
  el('adminMatchType').value = 'T20';
  el('adminMatchStatus').value = 'upcoming';
  hideInlineError('adminMatchFormMsg');
}

function openAdminMatchForm(match = null) {
  el('adminMatchFormCard').style.display = 'block';
  if (!match) { resetAdminMatchForm(); return; }
  adminState.editingMatchId = match.match_id;
  setText('adminMatchFormTitle', 'Edit Match');
  setText('adminMatchSaveBtn', 'Update Match');
  el('adminMatchId').value = match.match_id || '';
  el('adminMatchId').disabled = true;
  el('adminMatchTeam1').value = match.team1 || '';
  el('adminMatchTeam2').value = match.team2 || '';
  el('adminMatchDate').value = matchDateInputValue(match.match_date);
  el('adminMatchVenue').value = match.venue || '';
  el('adminMatchSeries').value = match.series_name || '';
  const matchType = String(match.match_type || 'T20').trim().toUpperCase();
  el('adminMatchType').value = ['T20', 'ODI', 'TEST'].includes(matchType) ? matchType : 'T20';
  el('adminMatchStatus').value = match.status || 'upcoming';
  el('adminMatchCity').value = match.city || '';
  el('adminMatchNotes').value = match.notes || '';
}

async function loadAdminMatches() {
  const table = el('adminMatchesTable');
  table.innerHTML = '<tbody><tr><td>Loading…</td></tr></tbody>';
  try {
    const query = adminState.matchStatus ? `?status=${encodeURIComponent(adminState.matchStatus)}` : '';
    const data = await adminGet(`/admin/matches${query}`);
    const matches = data.matches || [];
    table.innerHTML = matches.length
      ? `<thead><tr><th>Match</th><th>Date / Time</th><th>Venue</th><th>Series</th><th>Format</th><th>Status</th><th></th></tr></thead><tbody>${matches.map(m => `
          <tr>
            <td><b>${esc(m.team1)} vs ${esc(m.team2)}</b><br><span class="card-sub">${esc(m.match_id)}</span></td>
            <td>${fmtDate(m.match_date)}</td>
            <td>${esc(m.venue || '—')}</td>
            <td>${esc(m.series_name || '—')}</td>
            <td>${esc(m.match_type || '—')}</td>
            <td><span class="badge-pill ${m.status === 'live' ? 'badge-red' : m.status === 'completed' ? 'badge-blue' : m.status === 'cancelled' ? 'badge-gold' : 'badge-green'}">${esc(m.status || '—')}</span></td>
            <td style="white-space:nowrap"><button class="dr-btn" data-action="edit-match" data-match='${esc(JSON.stringify(m))}' style="width:auto">Edit</button> ${['upcoming', 'live'].includes(m.status) ? `<button class="dr-btn danger" data-action="cancel-match" data-match='${esc(JSON.stringify(m))}' style="width:auto">Cancel</button>` : ''} <button class="dr-btn danger" data-action="delete-match" data-id="${esc(m.match_id)}" style="width:auto">Delete</button></td>
          </tr>`).join('')}</tbody>`
      : '<tbody><tr><td>No matches found.</td></tr></tbody>';
  } catch (e) { table.innerHTML = `<tbody><tr><td>${errorRow(e.message)}</td></tr></tbody>`; }
}

async function saveAdminMatch() {
  hideInlineError('adminMatchFormMsg');
  const payload = {
    match_id: el('adminMatchId').value.trim(), team1: el('adminMatchTeam1').value.trim(), team2: el('adminMatchTeam2').value.trim(),
    match_date: el('adminMatchDate').value, venue: el('adminMatchVenue').value.trim(), series_name: el('adminMatchSeries').value.trim(),
    match_type: (el('adminMatchType').value || 'T20').trim().toUpperCase(), status: el('adminMatchStatus').value, city: el('adminMatchCity').value.trim(), notes: el('adminMatchNotes').value.trim(),
  };
    if (!payload.match_id || !payload.team1 || !payload.team2 || !payload.match_date) {
    showInlineError('adminMatchFormMsg', 'Match ID, Team 1, Team 2 aur date/time required hain.'); return;
  }
  try {
      if (adminState.editingMatchId) await apiAdminRequest('PUT', `/admin/matches/${encodeURIComponent(adminState.editingMatchId)}`, payload);
    else await adminPost('/admin/matches', payload);
    el('adminMatchId').disabled = false;
    el('adminMatchFormCard').style.display = 'none';
    resetAdminMatchForm();
    await loadAdminMatches();
  } catch (e) { showInlineError('adminMatchFormMsg', e.message); }
}

function onAdminMatchesClick(e) {
  const edit = e.target.closest('[data-action="edit-match"]');
  const cancel = e.target.closest('[data-action="cancel-match"]');
  const del = e.target.closest('[data-action="delete-match"]');
  if (edit) openAdminMatchForm(JSON.parse(edit.dataset.match));
  if (cancel && confirm('Is match ko cancel karein?')) {
    const match = JSON.parse(cancel.dataset.match);
    apiAdminRequest('PUT', `/admin/matches/${encodeURIComponent(match.match_id)}`, {
      match_id: match.match_id, team1: match.team1, team2: match.team2, match_date: match.match_date,
      venue: match.venue || '', series_name: match.series_name || '', match_type: match.match_type || 'T20',
      status: 'cancelled', city: match.city || '', notes: match.notes || '',
    }).then(loadAdminMatches).catch(err => alert(err.message));
  }
  if (del && confirm(`Match ${del.dataset.id} permanently delete karein?`)) {
    adminDelete(`/admin/matches/${encodeURIComponent(del.dataset.id)}`).then(loadAdminMatches).catch(err => alert(err.message));
  }
}

function showAdminTab(name) {
  el('sidebar').classList.remove('open');
  el('sidebarScrim').classList.remove('open');
  document.querySelectorAll('[data-admintab]').forEach(t => t.classList.toggle('active', t.dataset.admintab === name));
  document.querySelectorAll('.admin-tab-panel').forEach(p => p.style.display = 'none');
  const map = { overview: 'adminTabOverview', users: 'adminTabUsers', payments: 'adminTabPayments', matches: 'adminTabMatches', matchteams: 'adminTabMatchTeams', system: 'adminTabSystem' };
  el(map[name]).style.display = 'block';
  setText('pageTitle', { overview: 'Overview', users: 'Users', payments: 'Payments & Revenue', matches: 'Match Management', matchteams: 'Match Teams', system: 'System' }[name] || 'Admin Panel');
  if (name === 'users' && !pageLoadedOnce.has('admin-users')) { pageLoadedOnce.add('admin-users'); loadAdminUserDirectory(); loadAdminSubscriptions(); loadAdminAuthUsers(); }
  if (name === 'payments' && !pageLoadedOnce.has('admin-payments')) { pageLoadedOnce.add('admin-payments'); loadAdminRevenue(); }
  if (name === 'matches' && !pageLoadedOnce.has('admin-matches')) { pageLoadedOnce.add('admin-matches'); loadAdminMatches(); }
  if (name === 'matchteams' && !pageLoadedOnce.has('admin-matchteams')) { pageLoadedOnce.add('admin-matchteams'); loadAdminMatchTeamsTable(); }
  if (name === 'system' && !pageLoadedOnce.has('admin-system')) {
    pageLoadedOnce.add('admin-system');
    loadAdminPredLogs(); loadAdminWalStatus(); loadAdminModelStatus(); loadAdminSeasons();
    loadAdminErrorLogs(); loadAdminAuditLogs(); loadAdminDataValidation();
  }
}

/* ---------------------------------------------------------------
   Match Teams — publish teams into the subscriber User Section
   (this is the live "connection point" to the User App)
--------------------------------------------------------------- */
async function loadAdminMatchTeamsTable() {
  const table = el('amtTable');
  table.querySelector('tbody').innerHTML = '<tr><td>Loading…</td></tr>';
  try {
    const data = await adminGet('/admin/match-teams');
    const teams = data.teams || [];
    if (!teams.length) {
      table.querySelector('tbody').innerHTML = '<tr><td>Koi team published nahi hai.</td></tr>';
      loadAdminMatchTeamsAudit();
      return;
    }
    table.innerHTML = `
      <thead><tr><th>Match</th><th>Match Date</th><th>Unlocks Before</th><th>Captain</th><th>Status</th><th>Action</th></tr></thead>
      <tbody>
        ${teams.map(t => `
          <tr>
            <td>${esc(safe(t.match_label, `${t.team1 || ''} vs ${t.team2 || ''}`))}</td>
            <td>${t.match_date ? new Date(t.match_date).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata' }) : '—'}</td>
            <td>30 min before</td>
            <td>${esc(safe(t.captain, '—'))}</td>
            <td>${esc(t.status)}</td>
            <td>
              <button class="dr-btn" data-viewpitchamt='${esc(JSON.stringify(t))}'>View Pitch</button>
              <button class="dr-btn" data-editamt='${esc(JSON.stringify(t))}'>Edit</button>
              ${t.status === 'active' ? `<button class="dr-btn" data-archiveamt="${t.id}">Hide</button>` : ''}
              <button class="dr-btn danger" data-deleteamt="${t.id}">Delete</button>
            </td>
          </tr>`).join('')}
      </tbody>`;
    loadAdminMatchTeamsAudit();
  } catch (e) {
    table.querySelector('tbody').innerHTML = `<tr><td>${esc(e.message)}</td></tr>`;
  }
}

async function loadAdminMatchTeamsAudit() {
  const table = el('amtAuditTable');
  table.innerHTML = '<tbody><tr><td>Loading…</td></tr></tbody>';
  try {
    const data = await adminGet('/admin/match-teams/audit?limit=100');
    const entries = data.entries || [];
    table.innerHTML = entries.length
      ? `<thead><tr><th>When</th><th>Action</th><th>Team</th><th>Admin</th><th>IP</th></tr></thead><tbody>${
          entries.map(entry => {
            let detail = {};
            try { detail = typeof entry.detail === 'string' ? JSON.parse(entry.detail) : (entry.detail || {}); } catch (e) { detail = {}; }
            return `<tr>
              <td>${fmtDate(entry.created_at)}</td>
              <td>${esc(String(entry.action || '').replace('admin_match_team_', ''))}</td>
              <td>#${esc(detail.team_id || '—')} · ${esc(detail.match_label || detail.team_name || '—')}</td>
              <td>${esc(entry.performed_by || 'admin')}</td>
              <td>${esc(entry.ip_address || '—')}</td>
            </tr>`;
          }).join('')
        }</tbody>`
      : '<tbody><tr><td>No match-team actions recorded yet.</td></tr></tbody>';
  } catch (e) {
    table.innerHTML = `<tbody><tr><td>${errorRow(e.message)}</td></tr></tbody>`;
  }
}

function onAdminMatchTeamsTableClick(e) {
  const pitchBtn = e.target.closest('[data-viewpitchamt]');
  const editBtn = e.target.closest('[data-editamt]');
  const delBtn = e.target.closest('[data-deleteamt]');
  const archBtn = e.target.closest('[data-archiveamt]');
  if (pitchBtn) {
    renderPublishedAdminPitch(JSON.parse(pitchBtn.dataset.viewpitchamt));
  } else if (editBtn) {
    editAdminMatchTeam(JSON.parse(editBtn.dataset.editamt));
  } else if (delBtn) {
    if (!confirm('Ye published team permanently delete karoge?')) return;
    adminDelete(`/admin/match-teams/${delBtn.dataset.deleteamt}`)
      .then(loadAdminMatchTeamsTable)
      .catch(err => alert(`Delete failed: ${err.message}`));
  } else if (archBtn) {
    adminPost(`/admin/match-teams/${archBtn.dataset.archiveamt}/archive`, {})
      .then(loadAdminMatchTeamsTable)
      .catch(err => alert(`Hide failed: ${err.message}`));
  }
}

async function adminDeleteAllMatchTeams() {
  if (!confirm('⚠️ Kya aap saari published teams ek sath delete karna chahte hain?\n(Match samapt hone ke baad pashchat saare published teams clear ho jayenge)')) {
    return;
  }
  const btn = el('amtDeleteAllBtn');
  const oldText = btn ? btn.textContent : '';
  if (btn) { btn.textContent = '⏳ Deleting All…'; btn.disabled = true; }
  try {
    const res = await adminDelete('/admin/match-teams/all');
    alert(`✅ ${(res && res.deleted_count) || 0} published teams safaltapoorvak delete ho gayi hain!`);
    loadAdminMatchTeamsTable();
  } catch (e) {
    alert(`Delete All failed: ${e.message}`);
  } finally {
    if (btn) { btn.textContent = oldText; btn.disabled = false; }
  }
}

function adminClearGenTeams() {
  adminState.g2LastTeams = [];
  adminState.g2Cursor = 0;
  adminState.g2Match = null;
  renderAdminRecommendedTeams([], -1);
  const pitchField = el('adminPitchField');
  if (pitchField) pitchField.innerHTML = '<div class="pf-placeholder">Generate team above to render interactive pitch visualizer.</div>';
  const rating = el('adminTeamRating'); if (rating) rating.textContent = '—';
  const credits = el('adminCreditsLeft'); if (credits) credits.textContent = '—';
  const totalCreds = el('adminTotalCredits'); if (totalCreds) totalCreds.textContent = '— / —';
  ['adminCountWK', 'adminCountBAT', 'adminCountAR', 'adminCountBOWL'].forEach(id => {
    const elem = el(id); if (elem) elem.textContent = '—';
  });
  const capAvatar = el('adminCapAvatar'); if (capAvatar) capAvatar.textContent = '—';
  const capName = el('adminCapName'); if (capName) capName.textContent = '—';
  const vcAvatar = el('adminVcAvatar'); if (vcAvatar) vcAvatar.textContent = '—';
  const vcName = el('adminVcName'); if (vcName) vcName.textContent = '—';
}

function renderPublishedAdminPitch(team) {
  const players = (team.players || []).map(player => {
    if (typeof player === 'string') return { player, role: 'BAT', credit: 8.5 };
    return { player: player.name || player.player || '', role: player.role || 'BAT', credit: player.credit || player.dream11_credit || 8.5 };
  }).filter(player => player.player);
  const groups = groupByRole(players);
  el('adminPublishedPitchTitle').textContent = `${team.name || 'Published Team'} · ${team.match_label || ''}`;
  el('adminPublishedPitchField').innerHTML = ['WK', 'BAT', 'AR', 'BOWL'].map(role => `
    <div class="pitch-role-row pitch-role-${role.toLowerCase()}"><div class="pf-role-label">${roleLabel(role)}</div>
      <div class="pf-row">${(groups[role] || []).map(player => pfPlayerHtml(player, team.captain, team.vice_captain)).join('')}</div>
    </div>`).join('');
  el('adminPublishedPitchCard').style.display = 'block';
  el('adminPublishedPitchCard').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

// Helpers for pitch visualizer in Admin

const COLOR_PALETTE = ['#3b82f6', '#10b981', '#f59e0b', '#ef4444', '#8b5cf6', '#ec4899', '#06b6d4', '#84cc16'];
function colorForName(name) {
  if (!name) return '#6b7280';
  let hash = 0;
  for (let i = 0; i < name.length; i++) hash = name.charCodeAt(i) + ((hash << 5) - hash);
  return COLOR_PALETTE[Math.abs(hash) % COLOR_PALETTE.length];
}

function normalizeRole(r) {
  if (!r) return 'BAT';
  const val = String(r).trim().toUpperCase();
  if (val === 'WK' || val.includes('KEEP') || val.includes('WICKET') || val.includes('WK')) {
    return 'WK';
  }
  if (val === 'AR' || val.includes('ALL') || val.includes('ROUND') || val.includes('ALLROUND')) {
    return 'AR';
  }
  if (val === 'BOWL' || val.includes('BOWL') || val.includes('SPIN') || val.includes('PACE') || val.includes('FAST') || val.includes('SEAM')) {
    return 'BOWL';
  }
  if (val === 'BAT' || val.includes('BAT') || val.includes('WILLOW')) {
    return 'BAT';
  }
  return 'BAT';
}

function groupByRole(players) {
  const g = { WK: [], BAT: [], AR: [], BOWL: [] };
  (players || []).forEach(p => {
    const r = normalizeRole(p.role);
    if (!g[r]) g[r] = [];
    g[r].push(p);
  });
  Object.keys(g).forEach(role => {
    g[role] = sortPlayersForPitch(g[role], role);
  });
  return g;
}

function getPitchPositionValue(player, role) {
  const roleKey = String(role || '').toUpperCase();
  const candidateKeys = roleKey === 'BOWL'
    ? ['bowling_order', 'batting_order', 'position', 'battingPosition', 'expected_batting_position']
    : ['batting_order', 'battingPosition', 'batting_position', 'position', 'expected_batting_position', 'bowling_order'];

  for (const key of candidateKeys) {
    const value = Number(player?.[key] ?? player?.[key.toLowerCase()] ?? 0);
    if (Number.isFinite(value) && value > 0) return value;
  }

  if (roleKey === 'WK') return 3;
  if (roleKey === 'BAT') return 5;
  if (roleKey === 'AR') return 7;
  if (roleKey === 'BOWL') return 9;
  return 99;
}

function sortPlayersForPitch(players, role) {
  return [...(players || [])].sort((a, b) => {
    const aPos = getPitchPositionValue(a, role);
    const bPos = getPitchPositionValue(b, role);
    if (aPos !== bPos) return aPos - bPos;

    const aPts = Number(a.adjusted_pts ?? a.predicted_pts ?? a.pts ?? a.credit ?? 0);
    const bPts = Number(b.adjusted_pts ?? b.predicted_pts ?? b.pts ?? b.credit ?? 0);
    if (aPts !== bPts) return bPts - aPts;

    return String(a.player || a.name || '').localeCompare(String(b.player || b.name || ''));
  });
}

function shortPlayerName(fullName) {
  if (!fullName) return 'Player';
  const parts = fullName.trim().split(/\s+/);
  if (parts.length === 1) return parts[0];
  if (parts.length >= 2) {
    if (parts[0].length === 1) return `${parts[0]} ${parts[1]}`;
    return `${parts[0][0]} ${parts[parts.length - 1]}`;
  }
  return fullName;
}

function roleLabel(role) {
  return { WK: 'WICKET-KEEPERS', BAT: 'BATTERS', AR: 'ALL-ROUNDERS', BOWL: 'BOWLERS' }[role] || role;
}

function pfPlayerHtml(p, captain, vc) {
  const name = p.player || p.name || 'Player';
  const isCap = name.toLowerCase() === (captain || '').toLowerCase();
  const isVc = name.toLowerCase() === (vc || '').toLowerCase();
  const tag = isCap ? 'C' : isVc ? 'VC' : null;
  const bg = colorForName(name);
  const isDark = (p.team || '').toLowerCase().includes('aus') || (name.charCodeAt(0) % 3 === 0);

  return `
    <div class="pf-player">
      <div class="pf-avatar" style="background:${bg}">
        ${initials(name)}
        ${tag ? `<span class="pf-tag ${tag === 'VC' ? 'vc' : ''}">${tag}</span>` : ''}
        <span class="pf-dt-tag">DT</span>
      </div>
      <div class="pf-name-box ${isDark ? 'dark' : ''}" title="${esc(name)}">${esc(shortPlayerName(name))}</div>
      <div class="pf-subtext">${p.pts !== undefined ? fmtNum(p.pts, 0) + ' Pts' : fmtNum(p.credit || 8.5, 1) + ' Cr'}</div>
    </div>`;
}

function renderAdminGeneratedTeam(team) {
  const detailed = team.detailed || (team.players || []).map(p => ({ player: typeof p === 'string' ? p : p.name, role: p.role || 'BAT', credit: p.credit || 8.5 }));
  const groups = groupByRole(detailed);
  const captain = team.captain || (detailed[0] ? detailed[0].player : '');
  const vc = team.vice_captain || (detailed[1] ? detailed[1].player : '');

  const pitchEl = el('adminPitchField');
  if (pitchEl) {
    pitchEl.innerHTML = `<div style="display:flex;justify-content:flex-end;margin-bottom:10px">
      <button class="dr-btn danger" type="button" onclick="deleteSelectedAdminTeam()"${team.id ? '' : ' disabled'}>🗑 Delete Selected Team</button>
    </div>` + ['WK', 'BAT', 'AR', 'BOWL'].map(role => {
      const ordered = sortPlayersForPitch(groups[role] || [], role);
      return `
      <div class="pitch-role-row pitch-role-${role.toLowerCase()}"><div class="pf-role-label">${roleLabel(role)}</div>
      <div class="pf-row">${ordered.map(p => pfPlayerHtml(p, captain, vc)).join('')}</div></div>
    `;
    }).join('');
  }

  const ts = team.team_summary || {};
  const creditsUsed = ts.credits_used || detailed.reduce((acc, curr) => acc + (curr.credit || 8.5), 0);
  const budgetCap = ts.budget_cap || 100;
  const expPoints = ts.total_exp_points || team.projected_points || 0;

  setText('adminCreditsLeft', `${(budgetCap - creditsUsed).toFixed(1)}`);
  setText('adminTeamRating', `${Math.round(expPoints)}`);
  setText('adminTotalCredits', `${creditsUsed.toFixed(1)} / ${budgetCap}`);

  const roles = ts.roles || {
    WK: (groups.WK || []).length,
    BAT: (groups.BAT || []).length,
    AR: (groups.AR || []).length,
    BOWL: (groups.BOWL || []).length,
  };
  setText('adminCountWK', roles.WK || 0);
  setText('adminCountBAT', roles.BAT || 0);
  setText('adminCountAR', roles.AR || 0);
  setText('adminCountBOWL', roles.BOWL || 0);

  const capAv = el('adminCapAvatar');
  if (capAv) { capAv.textContent = initials(captain); capAv.style.background = colorForName(captain); }
  const vcAv = el('adminVcAvatar');
  if (vcAv) { vcAv.textContent = initials(vc); vcAv.style.background = colorForName(vc); }

  setText('adminCapName', captain || '—');
  setText('adminVcName', vc || '—');

  const venue = (adminState.g2Match && adminState.g2Match.venue) || el('adminGenTeam1').value.trim() || 'Standard Venue Pitch';
  const realInsightText = el('adminRealDataText');
  if (realInsightText) {
    const pitchType = (ts && ts.pitch_type) || (venue.toLowerCase().includes('wankhede') || venue.toLowerCase().includes('chinnaswamy') ? 'Batting Pitch (Avg Score 175+)' : 'Balanced Pitch (Good Pace & Spin Support)');
    const capRec = captain ? `Recommended Captain: <b>${esc(captain)}</b>` : '';
    const vcRec = vc ? `Recommended VC: <b>${esc(vc)}</b>` : '';
    realInsightText.innerHTML = `📍 Venue: <b>${esc(venue)}</b> — ${pitchType}.<br>💡 ${capRec}${capRec && vcRec ? ' | ' : ''}${vcRec}. Projected Points: <b>${Math.round(expPoints)} pts</b>.`;
  }
}

async function deleteSelectedAdminTeam() {
  const teams = adminState.g2LastTeams || [];
  const index = adminState.g2Cursor;
  const team = teams[index];
  if (!team) return;
  if (!confirm(`Team ${index + 1} permanently delete karein?`)) return;

  try {
    if (team.id) await adminDelete(`/admin/match-teams/${encodeURIComponent(team.id)}`);
    teams.splice(index, 1);
    adminState.g2LastTeams = teams;
    if (!teams.length) {
      adminState.g2Cursor = 0;
      el('adminPitchField').innerHTML = '<div class="pf-placeholder">No generated team selected.</div>';
      renderAdminRecommendedTeams([], -1);
      return;
    }
    const nextIndex = Math.min(index, teams.length - 1);
    selectAdminTeam(nextIndex);
  } catch (e) {
    alert(`Team delete failed: ${e.message}`);
  }
}

function renderAdminRecommendedTeams(variants, selectedIdx = -1) {
  const grid = el('adminRecTeamsGrid');
  if (!grid) return;
  if (!variants || !variants.length) {
    grid.innerHTML = '<div class="rec-placeholder">Generate teams above to view line-ups.</div>';
    return;
  }

  grid.innerHTML = variants.map((v, i) => `
    <div class="rec-team-card${i === selectedIdx ? ' rt-selected' : ''}" onclick="selectAdminTeam(${i})" style="cursor:pointer">
      <div class="rt-top"><span class="rt-name">Team ${v.team_no || (i + 1)}</span>${v.confidence !== undefined ? `<span class="rt-conf">${v.confidence}%</span>` : ''}</div>
      <div class="rt-tag">${esc(safe(v.team_style, safe(v.note, 'AI Line-up')))}${v.projected_points !== undefined ? ` · ${Math.round(v.projected_points)} pts` : ''}</div>
      <div class="rt-avatars">
        ${(v.best_xi || []).slice(0, 4).map(name => `<div class="rt-avatar" style="background:${colorForName(name)}">${initials(name)}</div>`).join('')}
        ${(v.best_xi || []).length > 4 ? `<div class="rt-avatar rt-more">+${v.best_xi.length - 4}</div>` : ''}
      </div>
    </div>`).join('');
}

function selectAdminTeam(idx) {
  const teams = adminState.g2LastTeams || [];
  if (!teams[idx]) return;
  adminState.g2Cursor = idx;
  const team = teams[idx];

  renderAdminGeneratedTeam(team);
  renderAdminRecommendedTeams(teams, idx);

  const match = adminState.g2Match || {};
  const t1 = match.team1 || el('adminGenTeam1').value.trim();
  const t2 = match.team2 || el('adminGenTeam2').value.trim();
  const venue = match.venue || el('adminGenVenue').value.trim();
  const contest = match.contestType || el('adminGenContest').value;

  const playersList = team.best_xi || (team.detailed || []).map(p => p.player || p.name) || (team.players || []);
  const captain = team.captain || playersList[0] || '';
  const vc = team.vice_captain || playersList[1] || '';

  el('amtMatchLabel').value = `${t1} vs ${t2}`;
  el('amtTeam1').value = t1;
  el('amtTeam2').value = t2;
  if (venue) el('amtVenue').value = venue;
  el('amtTeamName').value = team.team_style ? `Admin XI - ${team.team_style}` : `Admin Pick (Team ${idx + 1})`;
  el('amtCaptain').value = captain;
  el('amtViceCaptain').value = vc;
  el('amtPlayers').value = playersList.join(', ');
  el('amtNotes').value = `Generated via Cricket AI ML Engine (${contest}). Pitch & Venue optimized. Team ${idx + 1} of ${teams.length}.`;

  if (!el('amtMatchDate').value) {
    const future = new Date(Date.now() + 60 * 60 * 1000 + 330 * 60 * 1000);
    el('amtMatchDate').value = future.toISOString().slice(0, 16);
  }
}

async function autoPublishGeneratedAdminTeams(teams, match, source) {
  const future = new Date(Date.now() + 60 * 60 * 1000);
  const matchDate = future.toISOString();
  const teamList = Array.isArray(teams) ? teams : [];
  if (!teamList.length) return;

  const payloadList = teamList.map((team, index) => {
    const detailedPlayers = team.detailed || [];
    const playersList = team.best_xi || detailedPlayers.map(p => p.player || p.name) || (team.players || []);
    const captain = team.captain || playersList[0] || '';
    const viceCaptain = team.vice_captain || playersList[1] || '';
    return {
      match_label: `${match.team1} vs ${match.team2}`,
      team1: match.team1,
      team2: match.team2,
      venue: match.venue || '',
      match_date: matchDate,
      name: team.team_style ? `Admin ${source} XI ${index + 1} (${team.team_style})` : `Admin ${source} XI ${index + 1}`,
      captain,
      vice_captain: viceCaptain,
      players: detailedPlayers.length
        ? detailedPlayers.map(player => ({ name: player.player || player.name, role: normalizeRole(player.role), credit: player.credit || player.dream11_credit || 8.5 }))
        : playersList.map(player => typeof player === 'string' ? ({ name: player }) : player),
      notes: `Auto-published via ${source} generator (${match.contestType || 'Grand League'}). Team ${index + 1} of ${teamList.length}.`,
    };
  });

  try {
    const res = await adminPost('/admin/match-teams/bulk', { teams: payloadList });
    const publishedList = (res && res.teams) || [];
    publishedList.forEach((publishedTeam, index) => {
      if (publishedTeam && publishedTeam.id !== undefined && teamList[index]) {
        teamList[index].id = publishedTeam.id;
      }
    });
    loadAdminMatchTeamsTable();
  } catch (e) {
    console.warn('Batch auto-publish failed:', e);
  }
}

async function adminPublishAllGeneratedTeams() {
  const teams = adminState.g2LastTeams || [];
  if (!teams.length) {
    alert('Koi generated team nahi hai. Pehle teams generate karo!');
    return;
  }

  const match = adminState.g2Match || {};
  const t1 = match.team1 || el('amtTeam1').value.trim() || el('adminGenTeam1').value.trim() || 'Team 1';
  const t2 = match.team2 || el('amtTeam2').value.trim() || el('adminGenTeam2').value.trim() || 'Team 2';
  const venue = match.venue || el('amtVenue').value.trim() || el('adminGenVenue').value.trim() || '';

  if (!confirm(`🚀 Saari ${teams.length} generated teams ek sath publish karoge?`)) return;

  const btn1 = el('amtPublishAllBtn');
  const btn2 = el('adminPublishAllGenBtn');
  if (btn1) btn1.disabled = true;
  if (btn2) btn2.disabled = true;

  try {
    await autoPublishGeneratedAdminTeams(teams, { team1: t1, team2: t2, venue }, 'Bulk');
    alert(`✅ Saari ${teams.length} teams safaltapoorvak users ke liye publish ho gayi hain!`);
    loadAdminMatchTeamsTable();
  } catch (e) {
    alert(`Publish All failed: ${e.message}`);
  } finally {
    if (btn1) btn1.disabled = false;
    if (btn2) btn2.disabled = false;
  }
}

async function adminAutoGenerateTeam() {
  hideInlineError('adminGenMsg');
  const t1 = el('adminGenTeam1').value.trim();
  const t2 = el('adminGenTeam2').value.trim();
  const venue = el('adminGenVenue').value.trim();
  const matchType = el('adminGenMatchType').value;
  const contestType = el('adminGenContest').value;
  const numTeams = adminState.numTeams || 30;

  if (!t1 || !t2) {
    showInlineError('adminGenMsg', 'Team 1 aur Team 2 dono enter karo (e.g. India vs Pakistan / MI vs CSK).');
    return;
  }

  const btn = el('adminAutoGenerateBtn');
  const oldText = btn.textContent;
  btn.textContent = numTeams > 1 ? `⏳ Generating ${numTeams} teams…` : '⏳ AI Computing Optimal XI…';
  btn.disabled = true;

  try {
    const payload = {
      team1: t1,
      team2: t2,
      venue,
      match_type: matchType,
      contest_type: contestType,
      num_teams: numTeams,
      fresh_batch: true,
      must_include: (el('adminGenMustInclude').value || '').split(',').map(s => s.trim()).filter(Boolean),
      must_exclude: (el('adminGenMustExclude').value || '').split(',').map(s => s.trim()).filter(Boolean),
    };

    const data = await apiPost('/fantasy/team/multiple', payload);
    const teams = (data && data.teams) || (Array.isArray(data) ? data : []);
    if (!teams.length) throw new Error('No team could be generated for this matchup.');

    adminState.g2LastTeams = teams;
    adminState.g2Match = { team1: t1, team2: t2, venue, matchType, contestType };
    selectAdminTeam(0);
    await autoPublishGeneratedAdminTeams(teams, adminState.g2Match, 'AI');
    selectAdminTeam(adminState.g2Cursor);

    btn.textContent = `✅ ${teams.length} AI team(s) generated & published to users!`;
    setTimeout(() => { btn.textContent = oldText; btn.disabled = false; }, 2500);
  } catch (e) {
    showInlineError('adminGenMsg', e.message);
    btn.textContent = oldText;
    btn.disabled = false;
  }
}

async function loadAdminBestTeamHistory() {
  hideInlineError('adminGenMsg');
  const t1 = el('adminGenTeam1').value.trim();
  const t2 = el('adminGenTeam2').value.trim();
  const venue = el('adminGenVenue').value.trim();

  if (!t1 || !t2) {
    showInlineError('adminGenMsg', 'Team 1 aur Team 2 enter karo.');
    return;
  }

  const btn = el('adminHistoryBtn');
  const oldText = btn.textContent;
  btn.textContent = '⏳ Analyzing History…';
  btn.disabled = true;

  try {
    const data = await apiPost('/fantasy/best-team-history', { team1: t1, team2: t2, venue, platform: 'DREAM11' }) || {};
    const playersList = (data.players || []).map(p => typeof p === 'string' ? p : (p.player_name || p.name)).filter(Boolean);
    const captain = data.captain || playersList[0] || '';
    const vc = data.vice_captain || playersList[1] || '';

    const singleTeam = {
      team_no: 1,
      team_style: 'Historical Data Optimal',
      captain,
      vice_captain: vc,
      best_xi: playersList,
      detailed: playersList.map(name => ({ player: name, role: 'BAT', credit: 8.5 })),
      projected_points: 880
    };

    adminState.g2LastTeams = [singleTeam];
    adminState.g2Match = { team1: t1, team2: t2, venue, contestType: 'Historical' };
    selectAdminTeam(0);
    await autoPublishGeneratedAdminTeams([singleTeam], adminState.g2Match, 'Historical');

    btn.textContent = '✅ Historical XI generated & published to users!';
    setTimeout(() => { btn.textContent = oldText; btn.disabled = false; }, 2500);
  } catch (e) {
    showInlineError('adminGenMsg', e.message);
    btn.textContent = oldText;
    btn.disabled = false;
  }
}

/* ---------------------------------------------------------------
   Admin Manual Team Builder Functions
--------------------------------------------------------------- */
function adminManualPlayerRowHtml(idx) {
  return `
    <div class="manual-player-row" data-idx="${idx}">
      <div class="player-combo-wrap" style="position:relative;flex:1">
        <input class="select-field" placeholder="Player name" data-field="name" autocomplete="off" style="width:100%">
        <div class="player-suggest" style="display:none;position:absolute;top:100%;left:0;right:0;z-index:99;background:#1e1b4b;border:1px solid #6366f1;border-radius:6px;max-height:200px;overflow-y:auto;box-shadow:0 10px 25px rgba(0,0,0,0.5)"></div>
      </div>
      <select class="select-field" data-field="role" style="width:85px">
        ${ROLE_OPTIONS.map(r => `<option value="${r}">${r}</option>`).join('')}
      </select>
      <input class="select-field" type="number" step="0.5" min="4" max="12" value="8.5" data-field="credit" style="width:70px">
      <button type="button" class="manual-player-remove" title="Remove player">×</button>
    </div>`;
}

function setupAdminPlayerNameAutocomplete(row) {
  const input = row.querySelector('[data-field="name"]');
  const roleSel = row.querySelector('[data-field="role"]');
  const creditInput = row.querySelector('[data-field="credit"]');
  const box = row.querySelector('.player-suggest');
  if (!input || !box) return;

  let activeIdx = -1;
  let debounceTimer = null;
  let lastResults = [];

  function hideSuggestions() { box.style.display = 'none'; activeIdx = -1; }

  function renderSuggestions(players) {
    lastResults = players;
    activeIdx = -1;
    if (!players.length) {
      box.innerHTML = `<div class="venue-suggest-empty" style="padding:8px 12px;color:#94a3b8;font-size:12px">No DB match found</div>`;
    } else {
      box.innerHTML = players.map((p, i) => {
        const name = p.player_name || p.name;
        const team = p.team || p.current_team || '';
        const role = normalizeRole(p.role);
        return `
        <div class="venue-suggest-item" data-idx="${i}" style="padding:8px 12px;cursor:pointer;border-bottom:1px solid rgba(255,255,255,0.05);display:flex;justify-content:space-between">
          <span style="color:#e2e8f0;font-weight:500">${esc(name)}</span>
          <span class="vs-city" style="color:#a78bfa;font-size:11px">${esc(team)}${team && role ? ' · ' : ''}${esc(role)}</span>
        </div>`;
      }).join('');
    }
    box.style.display = 'block';
  }

  function selectPlayer(p) {
    const name = p.player_name || p.name;
    input.value = name;
    if (roleSel) roleSel.value = normalizeRole(p.role);
    if (creditInput && p.dream11_credit) creditInput.value = Number(p.dream11_credit).toFixed(1);
    hideSuggestions();
  }

  input.addEventListener('input', () => {
    const q = input.value.trim();
    clearTimeout(debounceTimer);
    if (q.length < 2) { hideSuggestions(); return; }
    debounceTimer = setTimeout(async () => {
      try {
        const data = await apiGet(`/players/search?q=${encodeURIComponent(q)}&limit=8`);
        if (input.value.trim() === q) renderSuggestions((data && data.players) || []);
      } catch (e) {
        hideSuggestions();
      }
    }, 250);
  });

  input.addEventListener('focus', () => {
    if (lastResults.length && input.value.trim().length >= 2) renderSuggestions(lastResults);
  });

  input.addEventListener('blur', () => {
    setTimeout(hideSuggestions, 150);
    const q = input.value.trim();
    if (q.length >= 2) {
      apiGet(`/players/search?q=${encodeURIComponent(q)}&limit=3`).then(data => {
        const players = (data && data.players) || [];
        const best = findBestPlayerMatch(q, players);
        if (best) {
          const rawRole = best.role || best.player_role;
          let normR = normalizeRole(rawRole);
          if (!rawRole || normR === 'BAT') {
            const fallback = autoDetectKnownPlayerRole(q);
            if (fallback !== 'BAT') normR = fallback;
          }
          if (roleSel && normR) roleSel.value = normR;
          if (creditInput && best.dream11_credit) creditInput.value = Number(best.dream11_credit).toFixed(1);
        } else {
          const fallback = autoDetectKnownPlayerRole(q);
          if (roleSel && fallback) roleSel.value = fallback;
        }
      }).catch(() => {});
    }
  });

  box.addEventListener('mousedown', (e) => {
    const item = e.target.closest('.venue-suggest-item');
    if (!item) return;
    e.preventDefault();
    selectPlayer(lastResults[Number(item.dataset.idx)]);
  });
}

function addAdminManualPlayerRow(listId) {
  const list = el(listId);
  if (!list) return null;
  const idx = list.children.length;
  list.insertAdjacentHTML('beforeend', adminManualPlayerRowHtml(idx));
  const row = list.lastElementChild;
  row.querySelector('.manual-player-remove').addEventListener('click', () => row.remove());
  setupAdminPlayerNameAutocomplete(row);
  return row;
}

function fillAdminManualPlayerRow(row, data) {
  row.querySelector('[data-field="name"]').value = data.name;
  row.querySelector('[data-field="role"]').value = data.role;
  row.querySelector('[data-field="credit"]').value = data.credit;
}

function setAdminManualPlayerList(listId, players) {
  const list = el(listId);
  if (!list) return;
  list.innerHTML = '';
  (players || []).forEach(p => {
    const row = addAdminManualPlayerRow(listId);
    fillAdminManualPlayerRow(row, { name: p.name || p.player || '', role: normalizeRole(p.role), credit: p.credit || 8.5 });
  });
}

async function autofillAdminManualSquadFromAI(nameInputId, listId, statusId, btnId) {
  const nameInput = el(nameInputId);
  const statusEl = el(statusId);
  const btn = btnId ? el(btnId) : null;
  const teamName = (nameInput.value || '').trim();

  if (!teamName) {
    statusEl.className = 'bulk-player-status bulk-status-warn';
    statusEl.textContent = 'Pehle team ka naam enter karo ya list se select karo.';
    return;
  }

  if (btn) btn.disabled = true;
  statusEl.className = 'bulk-player-status bulk-status-loading';
  statusEl.textContent = `${teamName} ka squad AI database se fetch kiya ja raha hai…`;

  try {
    const data = await apiGet(`/players/${encodeURIComponent(teamName)}/team`);
    const byRole = (data && data.by_role) || {};
    const players = [];
    Object.keys(byRole).forEach(role => {
      (byRole[role] || []).forEach(p => {
        players.push({ name: p.name || p.player_name, role: normalizeRole(role), credit: p.dream11_credit || 8.5 });
      });
    });

    if (!players.length) {
      statusEl.className = 'bulk-player-status bulk-status-warn';
      statusEl.textContent = `"${teamName}" ka squad database me nahi mila — team select/type karo.`;
      return;
    }

    setAdminManualPlayerList(listId, players);
    statusEl.className = 'bulk-player-status bulk-status-ok';
    statusEl.textContent = `✓ ${players.length} players AI DB se auto-fill ho gaye (real roles + Dream11 credits ke saath)!`;
  } catch (e) {
    statusEl.className = 'bulk-player-status bulk-status-warn';
    statusEl.textContent = `Squad fetch error: ${e.message}`;
  } finally {
    if (btn) btn.disabled = false;
  }
}

function parsePlayerLine(line) {
  let raw = (line || '').replace(/^\s*\d+[.)]\s*/, '').trim();
  if (!raw) return null;

  let parts = raw.includes(',') ? raw.split(',') : (raw.includes(' - ') ? raw.split(' - ') : null);
  if (parts && parts.length >= 2) {
    let namePart = parts[0].trim();
    let rolePart = parts[1].trim();
    let creditPart = parts[2] ? parseFloat(parts[2].trim()) : null;
    let explicitRole = normalizeRole(rolePart);
    let cleanName = namePart
      .replace(/[\(\[\{][^\)\]\}]*[\)\]\}]/g, '')
      .replace(/\b(c|vc|capt|captain|vice-captain)\b/gi, '')
      .replace(/[†*]/g, '')
      .replace(/\s+/g, ' ')
      .trim();
    return {
      raw,
      cleanName: cleanName || namePart,
      explicitRole: explicitRole || null,
      explicitCredit: creditPart || null,
      hasExplicitDetails: true
    };
  }

  let inferredRole = null;
  if (/\b(wk|keeper|wicketkeeper|wk\/c|c\/wk)\b|[†]/i.test(raw)) {
    inferredRole = 'WK';
  } else if (/\b(ar|allrounder|all-rounder|all rounder)\b/i.test(raw)) {
    inferredRole = 'AR';
  } else if (/\b(bowl|bowler)\b/i.test(raw)) {
    inferredRole = 'BOWL';
  } else if (/\b(bat|batsman|batter)\b/i.test(raw)) {
    inferredRole = 'BAT';
  }

  let cleanName = raw
    .replace(/[\(\[\{][^\)\]\}]*[\)\]\}]/g, '')
    .replace(/\b(c|vc|capt|captain|vice-captain)\b/gi, '')
    .replace(/[†*]/g, '')
    .replace(/\s+/g, ' ')
    .trim();

  return {
    raw,
    cleanName: cleanName || raw,
    inferredRole,
    explicitCredit: null,
    hasExplicitDetails: false
  };
}

function autoDetectKnownPlayerRole(name) {
  if (!name) return 'BAT';
  const n = String(name).trim().toLowerCase();

  // Wicketkeepers
  if (/\b(richa ghosh|dhoni|pant|samson|rahul|ishan kishan|de kock|buttler|pooran|klaasen|salt|gurbaz|bairstow|litton|healy|mooney|yastika|nuzhat|sanjeewani|amy jones|bryce|carey|latham|shai hope|kusal mendis|gour|kamalini)\b/i.test(n) || n.includes('gurbaz') || n.includes('ishan kishan') || n.includes('richa ghosh')) {
    return 'WK';
  }
  // Bowlers
  if (/\b(arshdeep|varun chakravarthy|chakravarthy|bumrah|siraj|shami|chahal|kuldeep|natarajan|hazlewood|rabada|starc|cummins|boult|southee|shaheen|rauf|amir|farooqi|spin|bowl|spinner|pacer|renuka|sadhu|ranasinghe|kulasuriya|priyadharshani|vaidya|eclestone|cross|wong|schutt|brown)\b/i.test(n) || n.includes('arshdeep') || n.includes('c varun') || n.includes('cv varun') || n.includes('farooqi')) {
    return 'BOWL';
  }
  // Allrounders
  if (/\b(athapaththu|dilhari|harmanpreet|smriti|mandhana|shafali|deepti|gardner|sciver|perry|matthews|kerr|devine|tahuhu|haley|hardik|pandya|jadeja|axar|maxwell|stoinis|russell|narine|sam curran|livingstone|moeen|shakib|hasaranga|sundar|washington|dube|cam green|marsh|parnell|shankar|naib|omarzai|nabi|abhishek sharma)\b/i.test(n) || n.includes('naib') || n.includes('omarzai') || n.includes('nabi') || n.includes('a sharma')) {
    return 'AR';
  }
  // Batters
  if (/\b(tilak varma|t varma|rohit|kohli|babar|jaiswal|gill|iyer|gaikwad|warner|head|smith|rahul|rinku)\b/i.test(n) || n.includes('t varma') || n.includes('tilak varma')) {
    return 'BAT';
  }

  return 'BAT';
}

function findBestPlayerMatch(cleanName, players) {
  if (!players || !players.length) return null;
  const qNorm = cleanName.toLowerCase().replace(/[^a-z0-9 ]/g, '').trim();
  const qTokens = qNorm.split(/\s+/).filter(Boolean);
  if (!qTokens.length) return players[0];

  const qLastName = qTokens[qTokens.length - 1];

  for (const p of players) {
    const candName = (p.player_name || p.name || '').trim();
    const cNorm = candName.toLowerCase().replace(/[^a-z0-9 ]/g, '').trim();
    if (cNorm === qNorm) return p;
  }

  for (const p of players) {
    const candName = (p.player_name || p.name || '').trim();
    const cNorm = candName.toLowerCase().replace(/[^a-z0-9 ]/g, '').trim();
    const cTokens = cNorm.split(/\s+/).filter(Boolean);
    if (!cTokens.length) continue;
    const cLastName = cTokens[cTokens.length - 1];

    if (qLastName === cLastName) {
      return p;
    }
  }

  for (const p of players) {
    const candName = (p.player_name || p.name || '').trim();
    const cNorm = candName.toLowerCase().replace(/[^a-z0-9 ]/g, '').trim();
    if (cNorm.includes(qNorm) || qNorm.includes(cNorm)) {
      return p;
    }
  }

  return players[0];
}

async function resolveBulkPlayerAdmin(line) {
  const parsed = parsePlayerLine(line);
  if (!parsed || !parsed.cleanName) return null;

  if (parsed.hasExplicitDetails) {
    return {
      name: parsed.cleanName,
      role: normalizeRole(parsed.explicitRole || autoDetectKnownPlayerRole(parsed.cleanName)),
      credit: parsed.explicitCredit || 8.5,
      matched: true
    };
  }

  try {
    const data = await apiGet(`/players/search?q=${encodeURIComponent(parsed.cleanName)}&limit=5`);
    const players = (data && data.players) || [];
    const best = findBestPlayerMatch(parsed.cleanName, players);

    if (best) {
      const rawRole = best.role || best.player_role || best.role_name;
      let finalRole = normalizeRole(rawRole);
      if (!rawRole || finalRole === 'BAT') {
        const fallback = autoDetectKnownPlayerRole(parsed.cleanName);
        if (fallback !== 'BAT') finalRole = fallback;
      }
      return {
        name: best.name || best.player_name || parsed.cleanName,
        role: finalRole || 'BAT',
        credit: best.dream11_credit ? Number(best.dream11_credit).toFixed(1) : 8.5,
        matched: true,
      };
    } else {
      const fallbackRole = parsed.inferredRole || autoDetectKnownPlayerRole(parsed.cleanName);
      return {
        name: parsed.cleanName,
        role: fallbackRole || 'BAT',
        credit: 8.5,
        matched: false,
      };
    }
  } catch (e) {
    const fallbackRole = parsed.inferredRole || autoDetectKnownPlayerRole(parsed.cleanName);
    return {
      name: parsed.cleanName,
      role: fallbackRole || 'BAT',
      credit: 8.5,
      matched: false,
    };
  }
}

async function handleAdminBulkAddPlayers(listId, textareaId, statusId, btnId) {
  const textarea = el(textareaId);
  const statusEl = el(statusId);
  const btn = btnId ? el(btnId) : null;
  const lines = Array.from(new Set(
    textarea.value.split('\n').map(s => s.trim()).filter(Boolean)
  ));
  if (!lines.length) return;

  if (btn) btn.disabled = true;
  statusEl.className = 'bulk-player-status bulk-status-loading';
  statusEl.textContent = `Matching ${lines.length} player${lines.length > 1 ? 's' : ''}...`;

  const results = (await Promise.all(lines.map(resolveBulkPlayerAdmin))).filter(Boolean);

  const list = el(listId);
  let emptyRows = Array.from(list.querySelectorAll('.manual-player-row'))
    .filter(r => !r.querySelector('[data-field="name"]').value.trim());

  results.forEach(data => {
    let row = emptyRows.shift();
    if (!row) row = addAdminManualPlayerRow(listId);
    fillAdminManualPlayerRow(row, data);
  });

  const matchedCount = results.filter(r => r.matched).length;
  const unmatchedCount = results.length - matchedCount;
  if (unmatchedCount === 0) {
    statusEl.className = 'bulk-player-status bulk-status-ok';
    statusEl.textContent = `✓ ${matchedCount} player${matchedCount > 1 ? 's' : ''} added — role & credit auto-filled.`;
  } else {
    statusEl.className = 'bulk-player-status bulk-status-warn';
    statusEl.textContent = `✓ ${matchedCount} matched, ⚠ ${unmatchedCount} not found in DB (added with default BAT/8.5).`;
  }
  textarea.value = '';
  if (btn) btn.disabled = false;
}

function getAdminManualSquad(listId) {
  const list = el(listId);
  if (!list) return [];
  const rows = Array.from(list.querySelectorAll('.manual-player-row'));
  return rows.map(r => {
    const name = r.querySelector('[data-field="name"]').value.trim();
    const role = r.querySelector('[data-field="role"]').value;
    const credit = parseFloat(r.querySelector('[data-field="credit"]').value) || 8.5;
    return name ? { name, role, credit } : null;
  }).filter(Boolean);
}

async function adminBuildManualTeam() {
  hideInlineError('adminMbMsg');
  const t1Name = el('adminMbTeam1Name').value.trim();
  const t2Name = el('adminMbTeam2Name').value.trim();
  const t1Players = getAdminManualSquad('adminMbTeam1List');
  const t2Players = getAdminManualSquad('adminMbTeam2List');

  if (!t1Name || !t2Name) {
    showInlineError('adminMbMsg', 'Team 1 aur Team 2 ka naam enter karo.');
    return;
  }
  if (!t1Players.length || !t2Players.length) {
    showInlineError('adminMbMsg', 'Dono teams ke kam se kam players paste / add karo.');
    return;
  }
  const suppliedNames = [...t1Players, ...t2Players]
    .map(player => player.name.trim().replace(/\s+/g, ' ').toLowerCase());
  const uniqueCount = new Set(suppliedNames).size;
  if (t1Players.length < 11 || t2Players.length < 11 || uniqueCount < 22) {
    showInlineError(
      'adminMbMsg',
      `Kam se kam 22 unique players do — Team 1: ${t1Players.length}, Team 2: ${t2Players.length}, unique: ${uniqueCount}.`,
    );
    return;
  }

  const btn = el('adminMbGenerateBtn');
  const oldText = btn.textContent;
  btn.textContent = '⏳ Computing Manual Best XI…';
  btn.disabled = true;

  try {
    const payload = {
      team1_name: t1Name,
      team2_name: t2Name,
      team1_players: t1Players,
      team2_players: t2Players,
      venue: el('adminMbVenue').value.trim(),
      match_type: el('adminMbMatchType').value,
      contest_type: el('adminMbContest').value,
      must_include: (el('adminMbMustInclude').value || '').split(',').map(s => s.trim()).filter(Boolean),
      must_exclude: (el('adminMbMustExclude').value || '').split(',').map(s => s.trim()).filter(Boolean),
      num_teams: adminState.numTeams || 1
    };

    const data = await apiPost('/fantasy/team/manual', payload, {
      _timeoutMs: payload.num_teams >= 40 ? 180000 : API_TIMEOUT_MS,
    });
    const teams = (data && data.teams) || (Array.isArray(data) ? data : [data]);
    if (!teams.length) throw new Error('No valid team could be generated from manual squad.');

    adminState.g2LastTeams = teams;
    adminState.g2Match = { team1: t1Name, team2: t2Name, venue: payload.venue, contestType: payload.contest_type };
    selectAdminTeam(0);
    await autoPublishGeneratedAdminTeams(teams, adminState.g2Match, 'Manual');
    selectAdminTeam(adminState.g2Cursor);

    btn.textContent = `✅ ${teams.length} manual team(s) generated & published to users!`;
    setTimeout(() => { btn.textContent = oldText; btn.disabled = false; }, 2500);
  } catch (e) {
    showInlineError('adminMbMsg', e.message);
    btn.textContent = oldText;
    btn.disabled = false;
  }
}

function matchDateInputValueInIst(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  return new Date(date.getTime() + 330 * 60 * 1000).toISOString().slice(0, 16);
}

function editAdminMatchTeam(team) {
  adminState.editingAdminMatchTeamId = team.id;
  el('amtMatchLabel').value = team.match_label || '';
  el('amtTeam1').value = team.team1 || '';
  el('amtTeam2').value = team.team2 || '';
  el('amtVenue').value = team.venue || '';
  el('amtMatchDate').value = matchDateInputValueInIst(team.match_date);
  el('amtTeamName').value = team.name || 'Admin Pick';
  el('amtCaptain').value = team.captain || '';
  el('amtViceCaptain').value = team.vice_captain || '';
  const players = typeof team.players === 'string' ? JSON.parse(team.players) : team.players || [];
  el('amtPlayers').value = JSON.stringify(players, null, 2);
  el('amtNotes').value = team.notes || '';
  el('amtPublishBtn').textContent = 'Save Team Changes';
  el('amtCancelEditBtn').style.display = 'inline-block';
  el('amtMatchLabel').scrollIntoView({ behavior: 'smooth', block: 'center' });
}

function cancelAdminMatchTeamEdit() {
  adminState.editingAdminMatchTeamId = null;
  el('amtPublishBtn').textContent = '🚀 Publish Current XI to Users';
  el('amtCancelEditBtn').style.display = 'none';
}

async function publishAdminMatchTeam() {
  hideInlineError('amtPublishMsg');
  const matchLabel = el('amtMatchLabel').value.trim();
  const matchDateLocal = el('amtMatchDate').value;
  const playersRaw = el('amtPlayers').value.trim();

  if (!matchLabel) { showInlineError('amtPublishMsg', 'Match label chahiye (e.g. MI vs CSK).'); return; }
  if (!matchDateLocal) { showInlineError('amtPublishMsg', 'Match date/time chahiye.'); return; }
  let players = [];
  try {
    players = playersRaw.startsWith('[')
      ? JSON.parse(playersRaw)
      : playersRaw.split(',').map(p => p.trim()).filter(Boolean).map(name => ({ name }));
    if (!Array.isArray(players)) throw new Error('Players must be a JSON array or comma-separated names.');
  } catch (e) {
    showInlineError('amtPublishMsg', `Players format invalid: ${e.message}`);
    return;
  }

  const payload = {
    match_label: matchLabel,
    team1: el('amtTeam1').value.trim(),
    team2: el('amtTeam2').value.trim(),
    venue: el('amtVenue').value.trim(),
    match_date: matchDateLocal,
    name: el('amtTeamName').value.trim() || 'Admin Pick',
    captain: el('amtCaptain').value.trim(),
    vice_captain: el('amtViceCaptain').value.trim(),
    players,
    notes: el('amtNotes').value.trim(),
  };

  try {
    if (adminState.editingAdminMatchTeamId) {
      await apiAdminRequest('PUT', `/admin/match-teams/${adminState.editingAdminMatchTeamId}`, payload);
    } else {
      await adminPost('/admin/match-teams', payload);
    }
    ['amtMatchLabel', 'amtTeam1', 'amtTeam2', 'amtVenue', 'amtMatchDate', 'amtTeamName', 'amtCaptain', 'amtViceCaptain', 'amtPlayers', 'amtNotes']
      .forEach(id => { el(id).value = ''; });
    cancelAdminMatchTeamEdit();
    loadAdminMatchTeamsTable();
  } catch (e) {
    showInlineError('amtPublishMsg', e.message);
  }
}

/* ---- Overview tab ---- */
async function loadAdminOverview() {
  const box = el('adminOverviewCards');
  box.innerHTML = loadingRow('Loading…');
  try {
    const d = await adminGet('/admin/dashboard');
    const rev = d.revenue || {};
    const db = d.database_status || {};
    const rc = db.row_counts || {};
    const api = d.api_status || {};
    const teams = d.team_summary || {};
    const accuracy = d.prediction_accuracy || {};
    const backtest = d.backtest_score || {};
    const backtestModel = backtest.new_matchup_model || backtest.model || {};
    const predictionValue = accuracy.rmse !== undefined ? `RMSE ${fmtNum(accuracy.rmse, 2)} · MAE ${fmtNum(accuracy.mae, 2)}` : '—';
    const backtestValue = backtestModel.overall_accuracy_pct !== undefined ? `${fmtNum(backtestModel.overall_accuracy_pct, 1)}%` : '—';

    box.innerHTML = [
      statCard('Data Status', d.data_status || 'Healthy'),
      statCard('Model Status', d.model_status || 'Not ready'),
      statCard('Last Training', d.last_training ? fmtDate(d.last_training) : '—'),
      statCard('Last Data Update', d.last_data_update ? fmtDate(d.last_data_update) : '—'),
      statCard('Prediction Accuracy', predictionValue, accuracy.completed ? `${accuracy.completed} scored` : ''),
      statCard('Backtest Score', backtestValue, backtestModel.top11_overlap_pct !== undefined ? `Top 11 ${fmtNum(backtestModel.top11_overlap_pct, 1)}%` : ''),
      statCard('API Status', api.status || '—', `v${safe(api.version, '—')} · up ${fmtNum(api.uptime_seconds || 0, 0)}s`),
      statCard('Database Status', db.status === 'ok' ? 'Connected (PostgreSQL)' : (db.status || '—'), rc.matches ? `${fmtNum(rc.matches, 0)} matches · ${fmtNum(rc.players, 0)} players` : ''),
      statCard('Failed Matches', d.failed_matches ?? 0),
      statCard('Missing Players', d.missing_players ?? 0),
      statCard('Total Teams Generated', teams.total_teams_generated ?? 0),
      statCard("Today's Teams Generated", teams.todays_teams_generated ?? 0),
      statCard('Published Teams', teams.published_teams ?? 0),
      statCard('Pending Matches', teams.pending_matches ?? 0),
      statCard('Upcoming Matches', teams.upcoming_matches ?? 0),
      statCard('Total Users', d.total_users ?? 0),
      statCard('Active Subscriptions', d.active_subscriptions ?? 0),
      statCard('Paid Active', d.paid_active_subscriptions ?? 0),
      statCard('Revenue Today', `₹${safe(rev.today_revenue_inr, 0)}`),
      statCard('Revenue (Month)', `₹${safe(rev.month_revenue_inr, 0)}`),
      statCard('Revenue (Total)', `₹${safe(rev.total_revenue_inr, 0)}`),
    ].join('');

    const health = await adminGet('/admin/health-extended').catch(() => null);
    if (health) {
      const au = health.active_users || {};
      const ah = health.api_health || {};
      box.innerHTML += [
        statCard('Active (24h)', au.last_24h ?? 0),
        statCard('Active (7d)', au.last_7d ?? 0),
        statCard('API Requests', ah.requests_total ?? 0),
        statCard('API Error Rate', `${ah.error_rate_pct ?? 0}%`),
      ].join('');
    }
  } catch (e) {
    box.innerHTML = errorRow(e.message);
  }

  const subBox = el('adminSubAnalyticsCards');
  const planTable = el('adminPlanDistTable');
  subBox.innerHTML = loadingRow('Loading…');
  try {
    const h = await adminGet('/admin/health-extended');
    const sa = h.subscription_analytics || {};
    subBox.innerHTML = [
      statCard('MRR', `₹${safe(sa.mrr_inr, 0)}`),
      statCard('ARR', `₹${safe(sa.arr_inr, 0)}`),
      statCard('Conversion Rate', `${safe(sa.conversion_rate_pct, 0)}%`),
      statCard('Cancellations (30d)', sa.cancellations_30d ?? 0),
    ].join('');
    const dist = sa.plan_distribution || [];
    planTable.innerHTML = dist.length
      ? `<thead><tr><th>Plan</th><th>Active Users</th></tr></thead><tbody>${
          dist.map(r => `<tr><td>${esc(r.plan)}</td><td class="num">${safe(r.n, 0)}</td></tr>`).join('')
        }</tbody>`
      : '<tbody><tr><td>No data.</td></tr></tbody>';
  } catch (e) {
    subBox.innerHTML = errorRow(e.message);
  }
}

/* ---- Users tab: Directory + details ---- */
async function loadAdminUserDirectory() {
  const table = el('adminUserDirectoryTable');
  table.innerHTML = '<tbody><tr><td>Loading…</td></tr></tbody>';
  try {
    const params = new URLSearchParams({ limit: adminState.userLimit, offset: adminState.userOffset });
    const search = el('adminUserSearchInput').value.trim();
    if (search) params.set('search', search);
    const d = await apiGet(`/auth/users?${params.toString()}`);
    const statusFilter = el('adminUserStatusFilter').value;
    const users = (d.users || []).filter(u => !statusFilter || (statusFilter === 'active' ? u.is_active : !u.is_active));
    adminState.userTotal = d.total || 0;
    table.innerHTML = users.length
      ? `<thead><tr><th>User</th><th>Email</th><th>Status</th><th>Last Login</th><th>Joined</th><th></th></tr></thead><tbody>${
          users.map(u => `<tr>
            <td><b>${esc(u.full_name || u.username)}</b><br><span class="card-sub">@${esc(u.username)} · #${esc(u.id)}</span></td>
            <td>${esc(u.email)}</td>
            <td><span class="badge-pill ${u.is_active ? 'badge-green' : 'badge-red'}">${u.is_active ? 'Active' : 'Blocked'}</span></td>
            <td>${fmtDate(u.last_login_at) || 'Never'}</td>
            <td>${fmtDate(u.created_at)}</td>
            <td><button class="dr-btn" data-action="view-user" data-id="${u.id}" style="width:auto">Details</button></td>
          </tr>`).join('')}
        </tbody>`
      : '<tbody><tr><td>No users found.</td></tr></tbody>';
    setText('adminUserPageLabel', `${adminState.userOffset + 1}–${adminState.userOffset + users.length} of ${adminState.userTotal}`);
  } catch (e) {
    table.innerHTML = `<tbody><tr><td>${errorRow(e.message)}</td></tr></tbody>`;
  }
}

function renderAdminUserDetails(d) {
  adminState.selectedUser = d;
  adminState.selectedUserId = d.id;
  setText('adminUserDetailsTitle', `${d.full_name || d.username} · User #${d.id}`);
  el('adminUserDetailsPanel').style.display = 'block';
  el('adminUserDetailCards').innerHTML = [
    statCard('Account Status', d.is_active ? 'Active' : 'Blocked'),
    statCard('Subscription', `${d.subscription?.plan || 'free'} · ${d.subscription?.status || 'active'}`),
    statCard('Credits', d.credits ?? 0, 'API credits remaining today'),
    statCard('Teams Generated', d.teams_generated ?? 0, `${d.teams_generated_today ?? 0} today`),
    statCard('Last Login', fmtDate(d.last_login_at) || 'Never'),
  ].join('');
  const blockBtn = el('adminUserToggleBlockBtn');
  blockBtn.textContent = d.is_active ? 'Block Account' : 'Unblock Account';
  blockBtn.className = d.is_active ? 'dr-btn danger' : 'dr-btn';
  el('adminUserPaymentsTable').innerHTML = d.payments?.length
    ? `<thead><tr><th>Date</th><th>Amount</th><th>Status</th><th>Order</th></tr></thead><tbody>${d.payments.map(p => `<tr><td>${fmtDate(p.created_at)}</td><td>₹${safe(p.amount_inr ?? p.amount, 0)}</td><td>${esc(p.payment_status || '—')}</td><td>${esc(p.razorpay_order_id || '—')}</td></tr>`).join('')}</tbody>`
    : '<tbody><tr><td>No payment history.</td></tr></tbody>';
  el('adminUserLoginTable').innerHTML = d.login_history?.length
    ? `<thead><tr><th>Last Used</th><th>Device</th><th>IP</th><th>Status</th></tr></thead><tbody>${d.login_history.map(s => `<tr><td>${fmtDate(s.last_used_at)}</td><td>${esc(s.device_name || 'Unknown')}</td><td>${esc(s.ip_address || '—')}</td><td>${s.is_revoked ? 'Revoked' : 'Active'}</td></tr>`).join('')}</tbody>`
    : '<tbody><tr><td>No login sessions.</td></tr></tbody>';
  setText('adminUserActivitySummary', `Joined ${fmtDate(d.created_at) || '—'} · ${d.login_attempts?.length || 0} recent login attempts recorded · Email ${d.email_verified ? 'verified' : 'unverified'}`);
  el('adminUserAttemptsTable').innerHTML = d.login_attempts?.length
    ? `<thead><tr><th>Time</th><th>Identifier</th><th>IP</th><th>Result</th></tr></thead><tbody>${d.login_attempts.map(a => `<tr><td>${fmtDate(a.created_at)}</td><td>${esc(a.identifier)}</td><td>${esc(a.ip_address || '—')}</td><td><span class="badge-pill ${a.success ? 'badge-green' : 'badge-red'}">${a.success ? 'Success' : 'Failed'}</span></td></tr>`).join('')}</tbody>`
    : '<tbody><tr><td>No login activity recorded.</td></tr></tbody>';
}

async function openAdminUserDetails(userId) {
  try {
    const d = await apiGet(`/auth/users/${encodeURIComponent(userId)}/details`);
    renderAdminUserDetails(d);
  } catch (e) { alert(e.message); }
}

async function resetAdminUserPassword() {
  const d = adminState.selectedUser;
  if (!d) return;
  if (!confirm(`Send password reset OTP to ${d.email}?`)) return;
  try {
    await apiPost('/auth/password/forgot', { email: d.email });
    const otp = prompt(`OTP sent to ${d.email}. Enter OTP:`);
    if (!otp) return;
    const newPassword = prompt('Enter new password (min 8 chars, letter + number):');
    if (!newPassword) return;
    const result = await apiPost('/auth/password/reset', { email: d.email, otp: otp.trim(), new_password: newPassword });
    alert(result.message || 'Password reset successfully.');
  } catch (e) { alert(e.message); }
}

async function toggleAdminUserBlock() {
  const d = adminState.selectedUser;
  if (!d) return;
  const action = d.is_active ? 'deactivate' : 'activate';
  if (!confirm(`${d.is_active ? 'Block' : 'Unblock'} ${d.username}?`)) return;
  try {
    await apiPost(`/auth/users/${d.id}/${action}`, undefined);
    await openAdminUserDetails(d.id);
    await loadAdminUserDirectory();
  } catch (e) { alert(e.message); }
}

async function deleteAdminUser() {
  const d = adminState.selectedUser;
  if (!d || !confirm(`Permanently delete ${d.username} and all account data?`)) return;
  try {
    await apiRequest('DELETE', `/auth/users/${d.id}`);
    el('adminUserDetailsPanel').style.display = 'none';
    await loadAdminUserDirectory();
  } catch (e) { alert(e.message); }
}

function onAdminUserDirectoryClick(e) {
  const btn = e.target.closest('[data-action="view-user"]');
  if (btn) openAdminUserDetails(btn.dataset.id);
}

/* ---- Users tab: Subscriptions ---- */
async function loadAdminSubscriptions() {
  const table = el('adminSubTable');
  table.innerHTML = '<tbody><tr><td>Loading…</td></tr></tbody>';
  try {
    const params = new URLSearchParams();
    const search = el('adminSubSearchInput').value.trim();
    const plan = el('adminSubPlanFilter').value;
    const status = el('adminSubStatusFilter').value;
    if (search) params.set('search', search);
    if (plan) params.set('plan', plan);
    if (status) params.set('status', status);
    params.set('limit', adminState.subLimit);
    params.set('offset', adminState.subOffset);
    const d = await adminGet(`/admin/users?${params.toString()}`);
    adminState.subTotal = d.total || 0;
    const users = d.users || [];
    table.innerHTML = users.length
      ? `<thead><tr><th>User ID</th><th>Plan</th><th>Status</th><th>Expiry</th><th></th></tr></thead><tbody>${
          users.map(u => `
            <tr>
              <td>${esc(safe(u.user_id))}</td>
              <td>${esc(safe(u.plan))}</td>
              <td><span class="badge-pill ${u.status === 'active' ? 'badge-green' : u.status === 'cancelled' ? 'badge-red' : 'badge-gold'}">${esc(safe(u.status))}</span></td>
              <td>${fmtDate(u.expires_at)}</td>
              <td>${u.status === 'active' ? `<button class="dr-btn danger" data-action="cancel-sub" data-userid="${esc(u.user_id)}" style="width:auto">Cancel</button>` : ''}</td>
            </tr>`).join('')
        }</tbody>`
      : '<tbody><tr><td>Koi subscription nahi mila.</td></tr></tbody>';
    setText('adminSubPageLabel', `${adminState.subOffset + 1}–${adminState.subOffset + users.length} of ${adminState.subTotal}`);
  } catch (e) {
    table.innerHTML = `<tbody><tr><td>${errorRow(e.message)}</td></tr></tbody>`;
  }
}

function onAdminSubTableClick(e) {
  const btn = e.target.closest('[data-action="cancel-sub"]');
  if (!btn) return;
  const userId = btn.dataset.userid;
  if (!confirm(`${userId} ka subscription cancel karein?`)) return;
  adminPost(`/admin/users/${encodeURIComponent(userId)}/cancel`, {})
    .then(() => loadAdminSubscriptions())
    .catch(err => alert(err.message));
}

/* ---- Users tab: Auth Users (JWT role management) ---- */
async function loadAdminAuthUsers() {
  const table = el('adminAuthUsersTable');
  table.innerHTML = '<tbody><tr><td>Loading…</td></tr></tbody>';
  try {
    const d = await apiGet(`/auth/users?limit=${adminState.authLimit}&offset=${adminState.authOffset}`);
    adminState.authTotal = d.total || 0;
    const users = d.users || [];
    table.innerHTML = users.length
      ? `<thead><tr><th>Username</th><th>Email</th><th>Role</th><th>Active</th><th></th></tr></thead><tbody>${
          users.map(u => `
            <tr>
              <td>${esc(u.username)}</td>
              <td>${esc(u.email)}</td>
              <td><span class="badge-pill ${u.role === 'admin' ? 'badge-gold' : 'badge-blue'}">${esc(u.role)}</span></td>
              <td><span class="badge-pill ${u.is_active ? 'badge-green' : 'badge-red'}">${u.is_active ? 'active' : 'inactive'}</span></td>
              <td style="white-space:nowrap">
                <button class="dr-btn" data-action="toggle-role" data-id="${u.id}" data-role="${u.role === 'admin' ? 'user' : 'admin'}" style="width:auto">
                  Make ${u.role === 'admin' ? 'User' : 'Admin'}
                </button>
                <button class="dr-btn ${u.is_active ? 'danger' : ''}" data-action="toggle-active" data-id="${u.id}" data-active="${u.is_active ? '0' : '1'}" style="width:auto">
                  ${u.is_active ? 'Deactivate' : 'Activate'}
                </button>
              </td>
            </tr>`).join('')
        }</tbody>`
      : '<tbody><tr><td>Koi user nahi mila.</td></tr></tbody>';
    setText('adminAuthPageLabel', `${adminState.authOffset + 1}–${adminState.authOffset + users.length} of ${adminState.authTotal}`);
  } catch (e) {
    table.innerHTML = `<tbody><tr><td>${errorRow(e.message)}</td></tr></tbody>`;
  }
}

function onAdminAuthTableClick(e) {
  const roleBtn = e.target.closest('[data-action="toggle-role"]');
  const activeBtn = e.target.closest('[data-action="toggle-active"]');
  if (roleBtn) {
    const id = roleBtn.dataset.id, role = roleBtn.dataset.role;
    if (!confirm(`User #${id} ko '${role}' bana dein?`)) return;
    apiPost(`/auth/users/${id}/role?role=${role}`, undefined)
      .then(() => loadAdminAuthUsers()).catch(err => alert(err.message));
  } else if (activeBtn) {
    const id = activeBtn.dataset.id, makeActive = activeBtn.dataset.active === '1';
    apiPost(`/auth/users/${id}/${makeActive ? 'activate' : 'deactivate'}`, undefined)
      .then(() => loadAdminAuthUsers()).catch(err => alert(err.message));
  }
}

/* ---- Payments & Revenue tab ---- */
async function loadAdminRevenue() {
  const cards = el('adminRevenueCards');
  cards.innerHTML = loadingRow('Loading…');
  try {
    const r = await adminGet('/admin/revenue');
    cards.innerHTML = [
      statCard('Total Revenue', `₹${safe(r.total_revenue_inr, 0)}`, `${safe(r.total_paid_transactions, 0)} txns`),
      statCard('This Month', `₹${safe(r.month_revenue_inr, 0)}`, `${safe(r.month_transactions, 0)} txns`),
      statCard('Today', `₹${safe(r.today_revenue_inr, 0)}`, `${safe(r.today_transactions, 0)} txns`),
    ].join('');

    const byPlan = r.by_plan || [];
    el('adminRevenueByPlanTable').innerHTML = byPlan.length
      ? `<thead><tr><th>Plan</th><th>Txns</th><th>Revenue</th></tr></thead><tbody>${
          byPlan.map(p => `<tr><td>${esc(p.plan)}</td><td class="num">${safe(p.transactions, 0)}</td><td class="num">₹${safe(p.revenue_inr, 0)}</td></tr>`).join('')
        }</tbody>`
      : '<tbody><tr><td>No data.</td></tr></tbody>';

    const byStatus = r.by_status || [];
    el('adminRevenueByStatusTable').innerHTML = byStatus.length
      ? `<thead><tr><th>Status</th><th>Count</th></tr></thead><tbody>${
          byStatus.map(s => `<tr><td>${esc(s.payment_status)}</td><td class="num">${safe(s.n, 0)}</td></tr>`).join('')
        }</tbody>`
      : '<tbody><tr><td>No data.</td></tr></tbody>';

    const trend = r.daily_trend_30d || [];
    const maxRev = Math.max(1, ...trend.map(t => t.revenue_inr || 0));
    el('adminRevenueTrendBox').innerHTML = trend.length
      ? trend.map(t => `
          <div class="row-between" style="gap:10px;margin-bottom:6px">
            <span class="card-sub" style="width:90px;flex:none">${fmtDate(t.date)}</span>
            <div style="flex:1;background:var(--panel2);border-radius:6px;overflow:hidden;height:16px">
              <div style="width:${Math.round((t.revenue_inr / maxRev) * 100)}%;height:100%;background:var(--purple)"></div>
            </div>
            <span class="card-sub" style="width:110px;flex:none;text-align:right">₹${safe(t.revenue_inr, 0)} (${safe(t.transactions, 0)})</span>
          </div>`).join('')
      : emptyHint('Last 30 din mein koi paid transaction nahi.');
  } catch (e) {
    cards.innerHTML = errorRow(e.message);
  }
  loadAdminPayments();
}

async function loadAdminPayments() {
  const table = el('adminPaymentsTable');
  table.innerHTML = '<tbody><tr><td>Loading…</td></tr></tbody>';
  try {
    const params = new URLSearchParams();
    const status = el('adminPayStatusFilter').value;
    const search = el('adminPaySearchInput').value.trim();
    if (status) params.set('status', status);
    if (search) params.set('search', search);
    params.set('limit', adminState.payLimit);
    params.set('offset', adminState.payOffset);
    const d = await adminGet(`/admin/payments?${params.toString()}`);
    adminState.payTotal = d.total || 0;
    const payments = d.payments || [];
    table.innerHTML = payments.length
      ? `<thead><tr><th>Order ID</th><th>User</th><th>Plan</th><th>Amount</th><th>Status</th><th>Date</th></tr></thead><tbody>${
          payments.map(p => `
            <tr>
              <td>${esc(safe(p.razorpay_order_id))}</td>
              <td>${esc(safe(p.user_id))}</td>
              <td>${esc(safe(p.plan))}</td>
              <td class="num">₹${safe(p.amount_inr, 0)}</td>
              <td><span class="badge-pill ${p.payment_status === 'PAID' ? 'badge-green' : p.payment_status === 'FAILED' || p.payment_status === 'SIGNATURE_FAILED' ? 'badge-red' : 'badge-gold'}">${esc(safe(p.payment_status))}</span></td>
              <td>${fmtDate(p.created_at)}</td>
            </tr>`).join('')
        }</tbody>`
      : '<tbody><tr><td>Koi payment nahi mila.</td></tr></tbody>';
    setText('adminPayPageLabel', `${adminState.payOffset + 1}–${adminState.payOffset + payments.length} of ${adminState.payTotal}`);
  } catch (e) {
    table.innerHTML = `<tbody><tr><td>${errorRow(e.message)}</td></tr></tbody>`;
  }
}

/* ---- System tab ---- */
async function loadAdminPredLogs() {
  const box = el('adminPredLogsCards');
  box.innerHTML = loadingRow('Loading…');
  try {
    const d = await adminGet('/admin/logs');
    box.innerHTML = [
      statCard('Total Predictions', d.total ?? 0),
      statCard('Pending', d.pending ?? 0),
      statCard('Completed', d.completed ?? 0),
      statCard('Avg MAE', d.avg_mae ?? '—'),
    ].join('');
  } catch (e) {
    box.innerHTML = errorRow(e.message);
  }
}

async function loadAdminWalStatus() {
  const box = el('adminWalStatusCards');
  box.innerHTML = loadingRow('Loading…');
  try {
    const d = await adminGet('/admin/wal-status');
    box.innerHTML = [
      statCard('DB Status', d.status === 'ok' ? 'Connected' : (d.status || '—')),
      statCard('DB Engine', d.db_type || '—', d.wal_lsn ? `LSN: ${String(d.wal_lsn).slice(0, 14)}` : ''),
      statCard('DB Size', `${safe(d.db_size_mb, 0)} MB`),
      statCard('Total Matches', d.matches_count !== undefined ? fmtNum(d.matches_count, 0) : '—'),
      statCard('Total Players', d.players_count !== undefined ? fmtNum(d.players_count, 0) : '—'),
      statCard('Player Stats Rows', d.player_stats_count !== undefined ? fmtNum(d.player_stats_count, 0) : '—'),
      statCard('Ball-by-Ball Rows', d.balls_count !== undefined ? fmtNum(d.balls_count, 0) : '—'),
    ].join('');
  } catch (e) {
    box.innerHTML = errorRow(e.message);
  }
}

async function loadAdminModelStatus() {
  const box = el('adminModelCards');
  box.innerHTML = loadingRow('Loading…');
  try {
    const d = await adminGet('/admin/model-status');
    const bat = d.batting_model || {};
    const bowl = d.bowling_model || {};
    const fmtTrained = (t) => t ? fmtDate(t) : 'Never';
    box.innerHTML = [
      statCard('Overall Status', d.trained ? 'Trained' : 'Not Trained'),
      statCard('Batting Model', bat.ready ? 'Ready' : 'Not Ready', bat.version ? `v${bat.version}` : '—'),
      statCard('Bowling Model', bowl.ready ? 'Ready' : 'Not Ready', bowl.version ? `v${bowl.version}` : '—'),
      statCard('Batting Last Trained', fmtTrained(bat.last_trained), bat.size_mb ? `${bat.size_mb} MB` : ''),
      statCard('Bowling Last Trained', fmtTrained(bowl.last_trained), bowl.size_mb ? `${bowl.size_mb} MB` : ''),
      statCard('XGBoost', (d.dependencies || {}).xgboost ? 'Available' : 'Missing'),
    ].join('');

    const featTable = (rows) => rows && rows.length
      ? `<thead><tr><th>Feature</th><th>Importance</th></tr></thead><tbody>${
          rows.map(r => `<tr><td>${esc(r.feature)}</td><td class="num">${safe(r.importance, 0)}</td></tr>`).join('')
        }</tbody>`
      : '<tbody><tr><td>Model not trained yet.</td></tr></tbody>';
    const tf = d.top_features || {};
    el('adminModelBatFeaturesTable').innerHTML = featTable(tf.batting);
    el('adminModelBowlFeaturesTable').innerHTML = featTable(tf.bowling);
  } catch (e) {
    box.innerHTML = errorRow(e.message);
    el('adminModelBatFeaturesTable').innerHTML = `<tbody><tr><td>${errorRow(e.message)}</td></tr></tbody>`;
    el('adminModelBowlFeaturesTable').innerHTML = '<tbody><tr><td>—</td></tr></tbody>';
  }
}

async function loadAdminSeasons() {
  const table = el('adminSeasonsTable');
  table.innerHTML = '<tbody><tr><td>Loading…</td></tr></tbody>';
  try {
    const d = await adminGet('/admin/seasons');
    const seasons = d.seasons || [];
    table.innerHTML = seasons.length
      ? `<thead><tr><th>Season</th><th>Matches</th></tr></thead><tbody>${
          seasons.map(s => `<tr><td>${esc(s.season)}</td><td class="num">${safe(s.match_count, 0)}</td></tr>`).join('')
        }</tbody>`
      : '<tbody><tr><td>No seasons found.</td></tr></tbody>';
  } catch (e) {
    table.innerHTML = `<tbody><tr><td>${errorRow(e.message)}</td></tr></tbody>`;
  }
}

async function loadAdminErrorLogs() {
  const table = el('adminErrorLogsTable');
  table.innerHTML = '<tbody><tr><td>Loading…</td></tr></tbody>';
  try {
    const d = await adminGet(`/admin/error-logs?limit=${adminState.errLimit}&offset=${adminState.errOffset}`);
    adminState.errTotal = d.total || 0;
    setText('adminErrorLogsCount', `${d.total ?? 0} total · ${d.last_24h ?? 0} in last 24h`);
    const logs = d.logs || [];
    table.innerHTML = logs.length
      ? `<thead><tr><th>Time</th><th>Path</th><th>Method</th><th>Status</th><th>Message</th></tr></thead><tbody>${
          logs.map(l => `
            <tr>
              <td style="white-space:nowrap">${fmtDate(l.created_at)}</td>
              <td>${esc(safe(l.path))}</td>
              <td>${esc(safe(l.method))}</td>
              <td class="num">${safe(l.status_code)}</td>
              <td>${esc(safe(l.message))}</td>
            </tr>`).join('')
        }</tbody>`
      : '<tbody><tr><td>Koi error log nahi mila 🎉</td></tr></tbody>';
  } catch (e) {
    table.innerHTML = `<tbody><tr><td>${errorRow(e.message)}</td></tr></tbody>`;
  }
}

async function loadAdminAuditLogs() {
  const table = el('adminAuditLogsTable');
  table.innerHTML = '<tbody><tr><td>Loading…</td></tr></tbody>';
  try {
    const params = new URLSearchParams({
      limit: String(adminState.auditLimit),
      offset: String(adminState.auditOffset),
    });
    const action = el('adminAuditActionInput').value.trim();
    if (action) params.set('action', action);
    const report = await adminGet(`/admin/audit-logs?${params.toString()}`);
    const entries = report.logs || [];
    adminState.auditTotal = report.total || 0;
    const from = adminState.auditTotal ? adminState.auditOffset + 1 : 0;
    const to = Math.min(adminState.auditOffset + adminState.auditLimit, adminState.auditTotal);
    setText('adminAuditCount', `${adminState.auditTotal} actions`);
    setText('adminAuditPageLabel', `${from}–${to} of ${adminState.auditTotal}`);
    el('adminAuditPrevBtn').disabled = adminState.auditOffset === 0;
    el('adminAuditNextBtn').disabled = adminState.auditOffset + adminState.auditLimit >= adminState.auditTotal;
    table.innerHTML = entries.length
      ? `<thead><tr><th>When</th><th>Action</th><th>Actor</th><th>Details</th><th>IP</th></tr></thead><tbody>${
          entries.map(entry => {
            const detail = String(entry.detail || '');
            return `<tr>
              <td style="white-space:nowrap">${fmtDate(entry.created_at)}</td>
              <td>${esc(entry.action || '—')}</td>
              <td>${esc(entry.performed_by || 'system')}</td>
              <td title="${esc(detail)}">${esc(detail.length > 240 ? `${detail.slice(0, 237)}…` : detail)}</td>
              <td>${esc(entry.ip_address || '—')}</td>
            </tr>`;
          }).join('')
        }</tbody>`
      : '<tbody><tr><td>No admin activity recorded.</td></tr></tbody>';
  } catch (error) {
    table.innerHTML = `<tbody><tr><td>${errorRow(error.message)}</td></tr></tbody>`;
  }
}

async function loadAdminDataValidation() {
  const cards = el('adminDataQualityCards');
  const table = el('adminIPLSeasonCoverageTable');
  cards.innerHTML = '<div class="loading-row">Checking database…</div>';
  table.innerHTML = '<tbody><tr><td>Loading…</td></tr></tbody>';
  try {
    const report = await adminGet('/admin/data-validation?sample_limit=100');
    const cardValues = [
      ['Matches', report.total_matches],
      ['Deliveries', report.total_deliveries],
      ['Player master', report.total_players],
      ['Completed matches missing balls', report.completed_matches_missing_deliveries],
      ['Duplicate delivery groups', report.duplicate_delivery_groups],
      ['Possible duplicate matches', report.possible_duplicate_match_groups],
      ['Names missing from master', report.player_names_missing_from_master],
    ];
    cards.innerHTML = cardValues
      .map(([label, value]) => statCard(label, fmtNum(value, 0)))
      .join('');
    const seasons = report.ipl_season_coverage || [];
    table.innerHTML = seasons.length
      ? `<thead><tr><th>Season</th><th>Matches</th><th>With deliveries</th><th>Deliveries</th></tr></thead><tbody>${
          seasons.map(season => `<tr>
            <td>${esc(season.season || '—')}</td>
            <td class="num">${esc(fmtNum(season.match_count, 0))}</td>
            <td class="num">${esc(fmtNum(season.matches_with_deliveries, 0))}</td>
            <td class="num">${esc(fmtNum(season.delivery_count, 0))}</td>
          </tr>`).join('')
        }</tbody>`
      : '<tbody><tr><td>No IPL seasons found in the database.</td></tr></tbody>';
  } catch (error) {
    cards.innerHTML = errorRow(error.message);
    table.innerHTML = `<tbody><tr><td>${errorRow(error.message)}</td></tr></tbody>`;
  }
}

async function loadAdminTeamsDatalist() {
  const teamDatalist = el('adminTeamsList');
  const venueDatalist = el('adminVenuesList');

  if (teamDatalist) {
    try {
      const data = await apiGet('/teams/list');
      const teams = (data && data.teams) || (Array.isArray(data) ? data : []);
      if (teams.length) {
        teamDatalist.innerHTML = teams.map(t => {
          const name = typeof t === 'string' ? t : t.name;
          return `<option value="${esc(name)}">`;
        }).join('');
      }
    } catch (e) {
      console.warn('Could not load real DB teams list:', e);
    }
  }

  if (venueDatalist) {
    try {
      const data = await apiGet('/venues');
      const venues = (data && data.venues) || (Array.isArray(data) ? data : []);
      if (venues.length) {
        venueDatalist.innerHTML = venues.map(v => {
          const name = typeof v === 'string' ? v : v.name;
          return `<option value="${esc(name)}">`;
        }).join('');
      }
    } catch (e) {
      console.warn('Could not load real DB venues list:', e);
    }
  }
}

function initAdminThemeManager() {
  const toggleBtn = document.getElementById('themeToggleBtn');

  function getTheme() {
    return document.documentElement.getAttribute('data-theme') || localStorage.getItem('cricket_theme') || 'light';
  }

  function applyTheme(theme, save = true) {
    document.documentElement.setAttribute('data-theme', theme);
    if (save) {
      try { localStorage.setItem('cricket_theme', theme); } catch(e) {}
    }
    if (toggleBtn) {
      toggleBtn.innerHTML = theme === 'light' ? '🌙' : '☀️';
      toggleBtn.title = theme === 'light' ? 'Switch to Dark Mode' : 'Switch to Light Mode';
    }
  }

  const currentTheme = getTheme();
  applyTheme(currentTheme, false);

  if (toggleBtn) {
    toggleBtn.addEventListener('click', () => {
      const nextTheme = getTheme() === 'light' ? 'dark' : 'light';
      applyTheme(nextTheme, true);
    });
  }
}

/* ---------------------------------------------------------------
   Boot
--------------------------------------------------------------- */
document.addEventListener('DOMContentLoaded', async () => {
  initAdminThemeManager();
  setupAdminConsole();
  loadAdminTeamsDatalist();
  try {
    await apiGet('/health');
    const b = el('apiStatusBanner');
    if (b) b.style.display = 'none';
  } catch (e) {
    const b = el('apiStatusBanner');
    if (b) {
      b.textContent = `⚠️ Backend not reachable at ${API_BASE}. Start it with: PYTHONPATH=. uvicorn backend.api:app --reload --port 8000`;
      b.style.display = 'block';
    }
  }
  await restoreSession();
});
