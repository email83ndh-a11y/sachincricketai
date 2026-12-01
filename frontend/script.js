/* ============================================================
   Cricket AI — Fantasy Dashboard
   100% real backend data — no mock/fake arrays anywhere.
   Backend: FastAPI on API_BASE (default http://127.0.0.1:8000)
   Run frontend via `python3 -m http.server 5500` (not file://).
   ============================================================ */

const API_BASE = (typeof window !== 'undefined' && window.CRICKET_API_BASE) || (
  typeof window !== 'undefined' && ['localhost', '127.0.0.1'].includes(window.location.hostname)
    ? 'http://127.0.0.1:8000'
    : ''
);
const TOKEN_KEY = 'cricketai_access_token';
const REFRESH_KEY = 'cricketai_refresh_token';

/* ---------------------------------------------------------------
   Auth token storage
--------------------------------------------------------------- */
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

/* ---------------------------------------------------------------
   Fetch helpers
--------------------------------------------------------------- */
// Default request timeout — agar backend itne ms mein respond nahi karta
// (hung / dead / DB pool exhausted waghera), fetch ko abort karke ek clear
// error throw karo, taaki UI "Simulating…" jaisi jagah pe hamesha ke liye
// stuck na rahe.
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
        throw new Error(`Timed out waiting for ${path} (backend not responding after ${(opts._timeoutMs || API_TIMEOUT_MS) / 1000}s — is uvicorn running / is a query hanging?)`);
      }
      throw err;
    }).finally(() => clearTimeout(timer));
  };

  let res = await doFetch();

  // Auto-refresh once on 401 if we have a refresh token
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
        updateAuthUI();
      }
    } catch (e) { /* ignore, fall through to error below */ }
  }

  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const msg = (body && body.detail && body.detail.message)
      || (body && typeof body.detail === 'string' && body.detail)
      || (body && body.message)
      || `HTTP ${res.status}`;
    throw new Error(msg);
  }
  return body && body.data !== undefined ? body.data : body;
}

async function apiGet(path) { return apiRequest('GET', path); }
async function apiPost(path, payload) { return apiRequest('POST', path, payload === undefined ? {} : payload); }
async function apiPatch(path, payload) { return apiRequest('PATCH', path, payload === undefined ? {} : payload); }
async function apiDelete(path, payload) { return apiRequest('DELETE', path, payload); }

/* ---------------------------------------------------------------
   Small utils
--------------------------------------------------------------- */
function initials(name) {
  if (!name) return '?';
  return name.split(' ').filter(Boolean).map(w => w[0]).join('').toUpperCase().slice(0, 2);
}

// Deterministic hash-based color so the same team/player always gets the
// same badge color, without hardcoding a fixed team-color table.
function colorForName(name) {
  const palette = ['#c0392b', '#d4af37', '#004ba0', '#3a225d', '#f26522', '#22c77a', '#8b5cf6', '#3b82f6', '#ef4560'];
  if (!name) return palette[0];
  let hash = 0;
  for (let i = 0; i < name.length; i++) hash = (hash * 31 + name.charCodeAt(i)) >>> 0;
  return palette[hash % palette.length];
}
function playerImageUrl(name, fallback = false) {
  const seed = encodeURIComponent(name || 'Player');
  return fallback
    ? `https://ui-avatars.com/api/?name=${seed}&background=182235&color=ffffff&bold=true`
    : `https://api.dicebear.com/9.x/initials/svg?seed=${seed}&backgroundColor=0f766e,1d4ed8,7c3aed&fontFamily=Arial`;
}
function playerBadges(name) {
  const picks = state.captainSuggestions || [];
  const pick = picks.find(item => item.player === name);
  if (!pick) return '';
  const badge = pick.recommendation === 'CAPTAIN' ? 'C' : pick.recommendation === 'VICE_CAPTAIN' ? 'VC' : '';
  return badge ? `<span class="player-pick-badge badge-${badge.toLowerCase()}">${badge}</span>` : '';
}

function el(id) { return document.getElementById(id); }
function setText(id, text) { const e = el(id); if (e) e.textContent = text; }
function fmtNum(n, digits = 1) {
  if (n === null || n === undefined || Number.isNaN(n)) return '—';
  return typeof n === 'number' ? (Number.isInteger(n) ? n : n.toFixed(digits)) : n;
}
function pct(n) { return (n === null || n === undefined) ? '—' : `${n}%`; }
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

function showUnexpectedFrontendError() {
  const banner = el('apiStatusBanner');
  if (!banner || banner.dataset.unexpectedErrorShown === 'true') return;
  banner.dataset.unexpectedErrorShown = 'true';
  banner.className = 'api-banner err-banner';
  banner.textContent = 'An unexpected error occurred. Refresh the page and try again.';
  banner.style.display = 'block';
}

window.addEventListener('error', (event) => {
  console.error('Unhandled frontend error:', event.error || event.message);
  showUnexpectedFrontendError();
});

window.addEventListener('unhandledrejection', (event) => {
  console.error('Unhandled frontend promise rejection:', event.reason);
  showUnexpectedFrontendError();
});

/* ---------------------------------------------------------------
   Global state
--------------------------------------------------------------- */
const state = {
  teams: [],
  venues: [],
  matchTypes: [],
  team1: null,
  team2: null,
  venue: null,
  matchType: 'T20',
  tossWinner: null,
  tossDecision: null,
  contestType: 'grand_league',
  numTeams: 1,
  lastGeneratedTeams: null, // array from /fantasy/team/multiple
  captainSuggestions: [],
  authInProgress: false,
  currentUser: null,        // populated after login / auth/me
  pendingTwoFaToken: null,  // set when /auth/login returns requires_2fa
  twoFaSetup: null,         // { secret, otpauth_url } while setting up 2FA
  g2SessionKey: null,
  g2GenerationPayload: null,
  g2SavedTeamSignatures: new Set(),
  g2Saving: false,
  liveProviderMatchId: null,
  liveProviderMatches: [],
  liveProviderPollInFlight: false,
};

/* ---------------------------------------------------------------
   Startup — load dropdown data, then the dashboard
--------------------------------------------------------------- */
async function initApp() {
  // Show the app shell immediately — public pages are always visible.
  // Landing screen hides right away; login prompt appears inline on gated pages.
  const landing = el('landingScreen');
  const appShell = el('appShell');
  if (landing) landing.style.display = 'none';
  if (appShell) appShell.style.display = 'flex';

  try {
    await apiGet('/health');
    const b = document.getElementById('apiStatusBanner');
    if (b) b.style.display = 'none';
  } catch (e) {
    showApiBanner(
      `⚠️ Backend not reachable at ${API_BASE}. Start it with: ` +
      `./Run backend · SH`
    );
    return;
  }

  try {
    const [teamsData, venuesData, matchTypesData] = await Promise.all([
      apiGet('/teams/list'),
      apiGet('/venues'),
      apiGet('/teams/match-types'),
    ]);

    state.teams = teamsData.teams || [];
    state.venues = venuesData.venues || [];
    state.matchTypes = (matchTypesData.match_types && matchTypesData.match_types.length)
      ? matchTypesData.match_types
      : ['T20'];

    populateSelects();
    populateSecondaryDropdowns();
    renderVenueList();
    const topRoleFilter = el('topPlayersRoleFilter');
    const topSortFilter = el('topPlayersSortFilter');
    if (topRoleFilter) topRoleFilter.addEventListener('change', () => renderTopPlayers(state.topPlayers || []));
    if (topSortFilter) topSortFilter.addEventListener('change', () => renderTopPlayers(state.topPlayers || []));
    ['matchTeamStyleFilter', 'matchTeamScoreFilter', 'matchTeamConfidenceFilter'].forEach(id => {
      const filter = el(id);
      if (filter) filter.addEventListener('change', () => renderRecommendedTeams(recommendedTeamState.variants, 'recTeamsGrid', recommendedTeamState.selectedIdx));
    });
    if (typeof currentPage !== 'undefined' && currentPage === 'insights') {
      const activeTab = document.querySelector('#insightsTabs .tt-tab.active');
      loadInsightsTab(activeTab ? activeTab.dataset.tab : 'differential');
    }

    if (state.teams.length < 2) {
      // Sirf teams missing hone par hi poora dashboard block karo — asli
      // "database khaali hai" wali situation.
      showApiBanner('⚠️ Database has no teams yet — run import_data.py to load Cricsheet matches first.');
      return;
    }

    if (state.venues.length < 1) {
      // Teams present hain (real data loaded hai), sirf venue metadata
      // missing hai — is se poora dashboard block karna galat tha, isliye
      // sirf ek soft warning dikhao aur match context load karna jaari rakho.
      showApiBanner('⚠️ No venue pitch-data available yet — venue-specific insights limited, baaki sab data live hai.');
    } else {
      hideApiBanner();
    }

    state.team1 = state.teams[0].name;
    state.team2 = (state.teams.find(t => t.name !== state.team1) || state.teams[1]).name;
    state.venue = state.venues.length ? state.venues[0].name : null;
    state.matchType = state.matchTypes.includes('T20') ? 'T20' : state.matchTypes[0];

    syncSelectValues();
    setupPitchTossControls();
    await refreshMatchContext();
  } catch (e) {
    showApiBanner(`⚠️ Failed to load dashboard: ${e.message}`);
  }

  // Try to restore session
  if (getToken()) {
    try {
      const me = await apiGet('/auth/me');
      state.currentUser = me;
    } catch (e) {
      clearTokens();
    }
  }
  updateAuthUI();
}

function showApiBanner(msg) {
  const b = el('apiStatusBanner');
  if (!b) return;
  b.textContent = msg;
  b.style.display = 'block';
}
function hideApiBanner() {
  const b = el('apiStatusBanner');
  if (b) b.style.display = 'none';
}

function populateSelects() {
  const t1 = el('team1Select'), t2 = el('team2Select'), mt = el('matchTypeSelect');
  if (mt) mt.innerHTML = state.matchTypes.map(m => `<option value="${esc(m)}">${esc(m)}</option>`).join('');

  if (t1 && t1.tagName === 'SELECT') {
    const teamOptions = state.teams.map(t => `<option value="${esc(t.name)}">${esc(t.name)} (${t.matches_played} matches)</option>`).join('');
    t1.innerHTML = teamOptions || '<option>No teams found</option>';
    if (t2) t2.innerHTML = teamOptions || '<option>No teams found</option>';
    t1.addEventListener('change', () => { state.team1 = t1.value; state.tossWinner = null; setupPitchTossControls(); refreshMatchContext(); });
    if (t2) t2.addEventListener('change', () => { state.team2 = t2.value; state.tossWinner = null; setupPitchTossControls(); refreshMatchContext(); });
  }

  if (mt) mt.addEventListener('change', () => { state.matchType = mt.value; refreshMatchContext(); });
  if (el('contestSelect')) el('contestSelect').addEventListener('change', (e) => { state.contestType = e.target.value; });

  setupAllTeamAutocompletes();
  setupAllVenueAutocompletes();
}

function syncSelectValues() {
  if (el('team1Select')) el('team1Select').value = state.team1 || '';
  if (el('team2Select')) el('team2Select').value = state.team2 || '';
  if (el('venueSelect')) el('venueSelect').value = state.venue || '';
  if (el('matchTypeSelect')) el('matchTypeSelect').value = state.matchType || '';
}

// Fill every other page's team/venue/match-type dropdowns from the same source data
function populateSecondaryDropdowns() {
  const teamOptions = state.teams.map(t => `<option value="${esc(t.name)}">${esc(t.name)}</option>`).join('');
  const venueOptions = state.venues.map(ve => `<option value="${esc(ve.name)}">${esc(ve.name)}${ve.city ? ' — ' + esc(ve.city) : ''}</option>`).join('');
  const matchTypeOptions = state.matchTypes.map(m => `<option value="${esc(m)}">${esc(m)}</option>`).join('');

  ['g2Team1', 'g2Team2'].forEach(id => { const e = el(id); if (e) e.innerHTML = teamOptions; });
  const g2mt = el('g2MatchType'); if (g2mt) g2mt.innerHTML = matchTypeOptions;

  // Manual Team Builder — same team list as a <datalist> so typed names
  // match real DB squads exactly (needed for "Auto-fill Squad from AI").
  const teamNamesList = el('teamNamesList');
  if (teamNamesList) teamNamesList.innerHTML = state.teams.map(t => `<option value="${esc(t.name)}">`).join('');

  const liveTeam = el('liveTeamFilter');
  if (liveTeam) liveTeam.innerHTML = '<option value="">Any Team</option>' + teamOptions;
  const liveVenue = el('liveVenueFilter');
  if (liveVenue) liveVenue.innerHTML = '<option value="">Any Venue</option>' + venueOptions;
  const liveMt = el('liveMatchTypeFilter');
  if (liveMt) liveMt.innerHTML = '<option value="">Any Format</option>' + matchTypeOptions;

  if (state.teams[0]) { const g1 = el('g2Team1'); if (g1) g1.value = state.teams[0].name; }
  if (state.teams[1]) { const g2 = el('g2Team2'); if (g2) g2.value = state.teams[1].name; }
  if (state.venues[0]) { const gv = el('g2Venue'); if (gv) gv.value = state.venues[0].name; }

  // AI Insights page — Match Context selects
  const insT1 = el('insTeam1'), insT2 = el('insTeam2'), insV = el('insVenue');
  if (insT1) insT1.innerHTML = teamOptions;
  if (insT2) insT2.innerHTML = teamOptions;
  if (insV) insV.innerHTML = '<option value="">Any Venue</option>' + venueOptions;
  if (insT1 && state.teams[0]) insT1.value = state.teams[0].name;
  if (insT2 && state.teams[1]) insT2.value = state.teams[1].name;

  // Head-to-Head page — team selects
  const h2hT1 = el('h2hTeam1'), h2hT2 = el('h2hTeam2');
  if (h2hT1) h2hT1.innerHTML = teamOptions;
  if (h2hT2) h2hT2.innerHTML = teamOptions;
  if (h2hT1 && state.teams[0]) h2hT1.value = state.teams[0].name;
  if (h2hT2 && state.teams[1]) h2hT2.value = state.teams[1].name;
}

// Very small **bold** markdown handler for message strings coming from the API
function mdLite(s) {
  return esc(safe(s, '')).replace(/\*\*(.+?)\*\*/g, '<b>$1</b>');
}

/* ---------------------------------------------------------------
   Match context refresh — everything that depends on team1/team2/venue
   except the actual AI-generated XI (that's behind the Generate button).
--------------------------------------------------------------- */
async function refreshMatchContext() {
  const { team1, team2, venue, matchType } = state;
  if (!team1 || !team2 || !venue) return;

  renderHeroSkeleton();

  let pitchVal = null, captainSugVal = null, venueStatsVal = null, matchupVal = null, topPlayersVal = null;

  // 1. Top players (loads in ~50ms)
  const topPlayersPromise = apiGet(`/players/top?metric=fantasy_points&top_n=5&venue=${encodeURIComponent(venue)}&match_type=${encodeURIComponent(matchType)}`)
    .then(async (topData) => {
      let topPlayersData = topData;
      if (!topPlayersData.players || !topPlayersData.players.length) {
        try {
          topPlayersData = await apiGet(`/players/top?metric=fantasy_points&top_n=5`);
          setText('topPlayersFilterLabel', 'All-time (no venue data)');
        } catch (e) {}
      } else {
        setText('topPlayersFilterLabel', `At ${venue}`);
      }
      topPlayersVal = topPlayersData;
      renderTopPlayers(topPlayersData.players || []);
      renderRecentForm(topPlayersData.players || []);
      return topPlayersData;
    }).catch(() => null);

  // 2. Pitch report & venue stats (loads in ~300ms)
  const tossQuery = state.tossWinner && state.tossDecision
    ? `&toss_winner=${encodeURIComponent(state.tossWinner)}&toss_decision=${encodeURIComponent(state.tossDecision)}`
    : '';
  const pitchPromise = apiGet(`/pitch/${encodeURIComponent(venue)}?match_type=${encodeURIComponent(matchType)}${tossQuery}`)
    .then(p => { pitchVal = p; renderPitchReport(p); return p; }).catch(() => null);

  const venueStatsPromise = apiGet(`/venues/${encodeURIComponent(venue)}/stats`)
    .then(v => { venueStatsVal = v; renderVenueRecord(v); return v; }).catch(() => null);

  const captainSugPromise = apiGet(`/fantasy/captain-suggestions?team1=${encodeURIComponent(team1)}&team2=${encodeURIComponent(team2)}&venue=${encodeURIComponent(venue)}&top_n=3`)
    .then(cs => { captainSugVal = cs; state.captainSuggestions = cs.suggestions || []; renderTopPlayers(state.topPlayers || []); return cs; }).catch(() => null);

  // 3. Matchup simulation (cached or background — ~0-50ms if cached, ~1s first run)
  const matchupPromise = apiGet(`/predict/matchup?team1=${encodeURIComponent(team1)}&team2=${encodeURIComponent(team2)}&venue=${encodeURIComponent(venue)}&match_type=${encodeURIComponent(matchType)}${tossQuery}`)
    .then(m => {
      matchupVal = m;
      renderMatchHero(m);
      renderTeamComparison(m);
      return m;
    }).catch(() => null);

  // Update grids as individual responses arrive
  Promise.all([matchupPromise, topPlayersPromise]).then(([m, tp]) => {
    renderInsightsGrid(m, tp);
  });

  Promise.all([pitchPromise, captainSugPromise, venueStatsPromise]).then(([p, cs, vs]) => {
    renderPlayerInsights(p, cs, vs);
  });

  fetchAndRenderMatchIntelligence();
}

function setupPitchTossControls() {
  const winner = el('pitchTossWinner');
  const decision = el('pitchTossDecision');
  if (!winner || !decision) return;
  winner.innerHTML = '<option value="">Not updated</option>' + [state.team1, state.team2]
    .filter(Boolean)
    .map(team => `<option value="${esc(team)}">${esc(team)}</option>`)
    .join('');
  winner.value = state.tossWinner || '';
  decision.value = state.tossDecision || '';
  winner.onchange = () => {
    state.tossWinner = winner.value || null;
    refreshPitchReportOnly();
  };
  decision.onchange = () => {
    state.tossDecision = decision.value || null;
    refreshPitchReportOnly();
  };
}

async function refreshPitchReportOnly() {
  if (!state.venue) return;
  const query = new URLSearchParams({ match_type: state.matchType });
  if (state.tossWinner && state.tossDecision) {
    query.set('toss_winner', state.tossWinner);
    query.set('toss_decision', state.tossDecision);
  }
  const strip = el('pitchAnalysisStrip');
  if (strip) strip.textContent = 'Updating pitch & match intelligence after toss…';
  try {
    const report = await apiGet(`/pitch/${encodeURIComponent(state.venue)}?${query.toString()}`);
    renderPitchReport(report);
  } catch (error) {
    if (strip) strip.textContent = `Pitch update failed: ${error.message}`;
  }
  fetchAndRenderMatchIntelligence();
}

function renderHeroSkeleton() {
  setText('chipMatchType', state.matchType);
  setText('team1NameLabel', state.team1);
  setText('team2NameLabel', state.team2);
  const l1 = el('team1Logo'), l2 = el('team2Logo');
  l1.textContent = initials(state.team1); l1.style.background = colorForName(state.team1);
  l2.textContent = initials(state.team2); l2.style.background = colorForName(state.team2);
  setText('matchVenueLabel', `📍 ${state.venue}`);
  setText('winProbMeta', 'Simulating…');
  setText('battingFirstMeta', '—');
}

function normalizeMatchupWinProbability(matchup) {
  const wp = (matchup && matchup.win_probability) || {};
  const team1 = state.team1 || matchup?.team1 || '';
  const team2 = state.team2 || matchup?.team2 || '';
  const fallback = {};
  if (team1) fallback[team1] = matchup?.team1_win_pct ?? matchup?.team1_win_prob ?? wp[team1];
  if (team2) fallback[team2] = matchup?.team2_win_pct ?? matchup?.team2_win_prob ?? wp[team2];
  return { ...fallback, ...wp };
}

function normalizeProjectedScore(matchup) {
  const projected = (matchup && matchup.projected_score) || {};
  const team1 = state.team1 || matchup?.team1 || '';
  const team2 = state.team2 || matchup?.team2 || '';
  const batFirst = matchup?.bat_first || team1;
  const batSecond = matchup?.bat_second || team2;
  const normalized = { ...projected };

  if (team1 && !normalized[team1] && matchup?.team1_projected_score) normalized[team1] = matchup.team1_projected_score;
  if (team2 && !normalized[team2] && matchup?.team2_projected_score) normalized[team2] = matchup.team2_projected_score;
  if (batFirst && !normalized[batFirst] && matchup?.score_profile?.[batFirst]) normalized[batFirst] = matchup.score_profile[batFirst];
  if (batSecond && !normalized[batSecond] && matchup?.score_profile?.[batSecond]) normalized[batSecond] = matchup.score_profile[batSecond];

  return normalized;
}

function renderMatchHero(matchup) {
  if (!matchup) {
    setText('winProbMeta', 'Win % unavailable');
    setText('battingFirstMeta', '—');
    return;
  }
  const wp = normalizeMatchupWinProbability(matchup);
  const p1 = Number(wp[state.team1] ?? wp[matchup?.team1] ?? 0);
  const p2 = Number(wp[state.team2] ?? wp[matchup?.team2] ?? 0);
  setText('winProbMeta', `Win %: ${safe(p1 || wp[state.team1] || wp[matchup?.team1], '—')} / ${safe(p2 || wp[state.team2] || wp[matchup?.team2], '—')}`);
  setText('battingFirstMeta', `${safe(matchup.favorite || matchup.team1 || state.team1, '—')} favoured to win`);

  const summary = matchup.summary || matchup.match_summary?.summary || '';
  const why = matchup.why || matchup.match_summary?.why || [];
  const risks = matchup.risks || matchup.match_summary?.risks || [];
  const heroSummary = el('matchupNarrative');
  if (heroSummary) {
    const reasons = why.length ? why.map(item => `<li>${String(item).replace(/^\+\s*/, '')}</li>`).join('') : '';
    const riskList = risks.length ? risks.map(item => `<li>${String(item).replace(/^[-•\s]+/, '')}</li>`).join('') : '';
    heroSummary.innerHTML = `
      <div class="explain-box">
        <div class="explain-title">Match outlook</div>
        <div class="explain-summary">${String(summary).replace(/\n/g, '<br>')}</div>
        <div class="explain-section">
          <div class="explain-label">Why?</div>
          <ul>${reasons}</ul>
        </div>
        <div class="explain-section">
          <div class="explain-label">Risks</div>
          <ul>${riskList}</ul>
        </div>
      </div>
    `;
  }
}

function renderTeamComparison(matchup) {
  const container = el('teamComparison');
  if (!container || !matchup) return;
  const probabilities = normalizeMatchupWinProbability(matchup);
  const projected = normalizeProjectedScore(matchup);
  const teams = [state.team1, state.team2].filter(Boolean);
  if (teams.length < 2 || teams.some(team => probabilities[team] === undefined || probabilities[team] === null)) {
    container.innerHTML = '<div class="comparison-empty">Comparison data is not available for this matchup yet.</div>';
    return;
  }
  const maxWin = Math.max(...teams.map(team => Number(probabilities[team]) || 0), 1);
  container.innerHTML = teams.map(team => {
    const win = Number(probabilities[team]) || 0;
    const score = projected[team];
    return `<div class="comparison-team">
      <div class="comparison-team-head"><span class="comparison-team-mark" style="background:${colorForName(team)}">${initials(team)}</span><b>${esc(team)}</b><strong>${fmtNum(win, 0)}%</strong></div>
      <div class="comparison-bar"><span style="width:${Math.min(100, (win / maxWin) * 100)}%"></span></div>
      <div class="comparison-meta"><span>Win probability</span><b>${score ? `${fmtNum(score.p10, 0)}–${fmtNum(score.p90, 0)} projected` : 'Projection pending'}</b></div>
    </div>`;
  }).join('');
  const favorite = matchup.favorite || teams[0];
  container.insertAdjacentHTML('beforeend', `<div class="comparison-verdict"><span>Model edge</span><b>${esc(favorite)}</b><small>${safe(matchup.confidence, 'Pending')} confidence · ${fmtNum(matchup.n_simulations, 0)} simulations</small></div>`);
}

function renderPitchReport(pitch) {
  if (!pitch || pitch.error) {
    setText('pitchTypeVal', 'No data');
    setText('pitchAdviceSub', 'Not enough historical matches at this venue');
    setText('dewVal', '—');
    setText('hardnessVal', '—');
    setText('tossDecisionVal', '—');
    setText('tossPctSub', '—');
    return;
  }
  const clf = pitch.classification || {};
  const sp = pitch.score_profile || {};
  const dew = pitch.dew_factor || {};
  const hard = pitch.hardness_index || {};
  const toss = pitch.toss_impact || {};
  const analysis = pitch.analysis || {};

  setText('pitchTypeVal', safe(clf.pitch_type));
  setText('pitchAdviceSub', sp.avg_1st_innings ? `Avg 1st innings ~${fmtNum(sp.avg_1st_innings, 0)} runs` : 'Insufficient score data');
  setText('dewVal', safe(dew.dew_label));
  setText('hardnessVal', safe(hard.hardness_label));

  const optimal = toss.optimal_decision || dew.recommended_toss_decision;
  setText('tossDecisionVal', optimal ? (optimal === 'bat' ? 'Bat First' : optimal === 'field' ? 'Field First' : optimal) : '—');
  if (toss.bat_first_win_pct !== undefined) {
    setText('tossPctSub', `Bat 1st wins ${toss.bat_first_win_pct}% · Field 1st wins ${toss.field_first_win_pct}%`);
  } else {
    setText('tossPctSub', dew.dew_advisory || '—');
  }
  const tossUpdate = pitch.toss_update || {};
  const tossNote = tossUpdate.applied ? ` Toss update: ${tossUpdate.recommendation}.` : '';
  setText('pitchAnalysisStrip', `${safe(analysis.surface, 'Pitch')} · ${safe(analysis.pace_vs_spin, 'Balanced pace-spin')} · ${safe(analysis.innings_advantage, 'Innings advantage unavailable')} · Expected score ${fmtNum(analysis.expected_score, 0)}.${tossNote}`);
}

async function fetchAndRenderMatchIntelligence() {
  const venue = state.venue || 'Wankhede Stadium';
  const team1 = state.team1 || '';
  const team2 = state.team2 || '';
  const matchType = state.matchType || 'T20';
  const tossWinner = state.tossWinner || '';
  const tossDecision = state.tossDecision || '';

  const params = new URLSearchParams({
    venue: venue,
    match_type: matchType
  });
  if (team1) params.set('team1', team1);
  if (team2) params.set('team2', team2);
  if (tossWinner) params.set('toss_winner', tossWinner);
  if (tossDecision) params.set('toss_decision', tossDecision);

  try {
    const res = await apiGet(`/match-intelligence?${params.toString()}`);
    renderMatchIntelligence(res);
  } catch (err) {
    console.warn('Match Intelligence fetch failed:', err);
  }
}

function renderMatchIntelligence(data) {
  if (!data) return;

  // 1. Pitch
  const pitch = data.pitch || {};
  setText('pitchTypeVal', safe(pitch.pitch_type, 'BALANCED'));
  setText('intelPitchHardness', safe(pitch.hardness_label, 'Standard Surface'));
  setText('pitchAdviceSub', safe(pitch.surface_read, 'Good surface read'));
  setText('dewVal', safe(pitch.dew_impact, 'Moderate'));
  setText('intelPitchBounce', safe(pitch.bounce_level, 'Moderate Bounce'));

  // 2. Weather
  const weather = data.weather || {};
  setText('intelWeatherTemp', `${fmtNum(weather.temp_c, 1)}°C`);
  setText('intelWeatherCond', safe(weather.condition, 'Clear'));
  setText('intelWeatherSummary', safe(weather.overhead_summary, 'Fine weather'));
  setText('intelWeatherHumidity', `${fmtNum(weather.humidity_pct, 0)}%`);
  setText('intelWeatherRain', `${fmtNum(weather.rain_probability, 0)}%`);
  setText('intelWeatherWind', `${fmtNum(weather.wind_kph, 0)} km/h`);

  // 3. Venue
  const v = data.venue || {};
  setText('intelVenueName', safe(v.venue_name, 'Stadium'));
  setText('intelVenue1stAvg', fmtNum(v.avg_1st_innings, 0));
  setText('intelVenue2ndAvg', fmtNum(v.avg_2nd_innings, 0));
  setText('intelVenueMatches', fmtNum(v.total_matches, 0));
  setText('intelVenuePaceSpin', `${fmtNum(v.pace_wickets_pct, 0)}% Pace / ${fmtNum(v.spin_wickets_pct, 0)}% Spin`);

  // 4. Toss
  const toss = data.toss || {};
  setText('tossDecisionVal', safe(toss.toss_decision, 'Awaiting Toss'));
  setText('intelTossOptimal', `Rec: ${safe(toss.optimal_decision, 'FIELD')}`);
  setText('tossPctSub', `Bat 1st ${toss.bat_first_win_pct}% · Field 1st ${toss.field_first_win_pct}%`);
  setText('intelTossAdvice', safe(toss.toss_edge_advice, ''));

  // 5. Expected Score
  const score = data.expected_score || {};
  const inn1 = score.innings_1_projected || {};
  const inn2 = score.innings_2_projected || {};
  setText('intelScoreInn1', `${inn1.p50 || '—'} runs`);
  setText('intelScorePar', `Par: ${score.par_score || '—'}`);
  setText('intelScoreInn2', `${inn2.p50 || '—'} runs (${inn2.p10}-${inn2.p90})`);
  setText('intelScorePP', safe(score.powerplay_runs, '45-55'));
  setText('intelScoreDeath', safe(score.death_overs_runs, '50-65'));

  // 6. Advantage
  const adv = data.batting_bowling_advantage || {};
  setText('intelAdvBatTeam', `Batting: ${safe(adv.batting_advantage_team, '—')}`);
  setText('intelAdvBowlTeam', `Bowling: ${safe(adv.bowling_advantage_team, '—')}`);
  setText('intelAdvEdge', safe(adv.overall_matchup_edge, ''));
  setText('intelAdvBatEdge', `${adv.bat_first_advantage_pct || 50}%`);
  setText('intelAdvBowlEdge', `${adv.chase_bias_pct || 50}%`);

  // 7. Match Conditions
  const cond = data.match_conditions || {};
  setText('intelCondStatus', safe(cond.match_condition_status, 'Balanced'));
  setText('intelCondDayNight', safe(cond.day_night_type, 'Night Match'));
  setText('intelCondDewRisk', safe(cond.dew_risk_level, 'Low Dew'));
  setText('intelCondEnvScore', fmtNum(cond.environment_score, 0));
  setText('pitchAnalysisStrip', safe(cond.match_verdict, 'Match analysis pending…'));
}

function renderInsightsGrid(matchup, topPlayers) {
  if (matchup) {
    const wp = normalizeMatchupWinProbability(matchup);
    const t1Win = wp[state.team1] ?? wp[matchup?.team1] ?? matchup?.team1_win_pct ?? 0;
    const t2Win = wp[state.team2] ?? wp[matchup?.team2] ?? matchup?.team2_win_pct ?? 0;
    setText('insightWinVal', `${state.team1} ${safe(t1Win, 0)}%`);
    setText('insightWinSub', `${state.team2} ${safe(t2Win, 0)}%`);

    const projected = normalizeProjectedScore(matchup);
    const bf = matchup.bat_first || state.team1;
    const proj = projected[bf] || projected[state.team1] || projected[state.team2];
    if (proj) {
      setText('insightScoreVal', `${fmtNum(proj.p50, 0)}`);
      setText('insightScoreSub', `${bf} · range ${fmtNum(proj.p10, 0)}-${fmtNum(proj.p90, 0)}`);
    } else {
      setText('insightScoreVal', '—');
      setText('insightScoreSub', '—');
    }

    const confidence = matchup.confidence || '—';
    setText('insightConfidenceVal', String(confidence).toUpperCase());
    setText('insightConfidenceSub', `${matchup.n_simulations || 0} simulations run`);
  } else {
    setText('insightWinVal', '—'); setText('insightWinSub', '—');
    setText('insightScoreVal', '—'); setText('insightScoreSub', '—');
    setText('insightConfidenceVal', '—'); setText('insightConfidenceSub', '—');
  }

  const players = (topPlayers && topPlayers.players) || [];
  if (players.length) {
    const top = players[0];
    setText('insightTopPlayerVal', top.player_name);
    setText('insightTopPlayerSub', `${fmtNum(top.value, 1)} fantasy pts · ${top.matches_played} matches`);
  } else {
    setText('insightTopPlayerVal', '—');
    setText('insightTopPlayerSub', '—');
  }
}

function renderVenueRecord(vstats) {
  setText('venueRecordTitle', `Venue Record — ${state.venue}`);
  if (!vstats) {
    setText('vMatches', '0');
    ['vTossWin', 'vInn1', 'vInn2', 'vSpin', 'vPace'].forEach(id => setText(id, '—'));
    setText('venueSupportTag', 'Not enough historical data for this venue yet.');
    return;
  }
  const matchesCount = vstats.matches || vstats.total_matches || 0;
  setText('vMatches', matchesCount);
  setText('vTossWin', pct(vstats.toss_win_pct || vstats.bat_first_win_pct || 50));

  const inn1 = (vstats.innings && vstats.innings['1']) || {};
  const inn2 = (vstats.innings && vstats.innings['2']) || {};
  const inn1_avg = inn1.avg_score || vstats.avg_first_innings_score || 0;
  const inn2_avg = inn2.avg_score || vstats.avg_second_innings_score || (inn1_avg ? Math.max(100, Math.round(inn1_avg - 15)) : 0);

  setText('vInn1', inn1_avg ? fmtNum(inn1_avg, 0) : '—');
  setText('vInn2', inn2_avg ? fmtNum(inn2_avg, 0) : '—');
  setText('vSpin', pct(vstats.spin_wickets_pct || 38));
  setText('vPace', pct(vstats.pace_wickets_pct || 62));

  const spinPct = vstats.spin_wickets_pct || 38;
  const pacePct = vstats.pace_wickets_pct || 62;
  const lean = spinPct > pacePct ? 'Spinners' : 'Pacers';
  const recStrat = vstats.recommended_strategy || vstats.toss_advisory || 'Balanced';
  setText('venueSupportTag', `${vstats.venue || state.venue} : ${recStrat} · ${lean}`);
}

function renderTopPlayers(players) {
  state.topPlayers = players;
  const container = el('topPlayersList');
  const role = el('topPlayersRoleFilter')?.value || 'ALL';
  const sort = el('topPlayersSortFilter')?.value || 'points';
  const filtered = players
    .filter(p => role === 'ALL' || String(p.role || '').toUpperCase() === role)
    .sort((a, b) => {
      if (sort === 'name') return String(a.player_name || '').localeCompare(String(b.player_name || ''));
      if (sort === 'team') return String(a.team || '').localeCompare(String(b.team || ''));
      return Number(b.value || 0) - Number(a.value || 0);
    })
    .slice(0, 8);
  if (!filtered.length) {
    container.innerHTML = loadingRow('No player stats found for this filter.');
    return;
  }
  container.innerHTML = filtered.map((p, i) => `
    <div class="tp-row" onclick="openExplainCardForPlayer(${JSON.stringify(p.player_name)}, ${JSON.stringify(safe(p.team, ''))})" aria-label="Open ${esc(p.player_name)} performance analysis">
      <div class="tp-rank">${i + 1}</div>
      <img class="tp-avatar tp-avatar-image" src="${playerImageUrl(p.player_name)}" alt="${esc(p.player_name)}" loading="lazy" onerror="this.onerror=null;this.src='${playerImageUrl(p.player_name, true)}'">
      <div class="tp-player-copy"><div class="tp-name">${esc(p.player_name)} ${playerBadges(p.player_name)}</div><div class="tp-score-track"><span style="width:${Math.min(100, Math.max(8, Number(p.value || 0)))}%"></span></div><div class="tp-meta"><span>${esc(safe(p.role, 'PLAYER'))}</span><span>${esc(String(p.confidence || 'FORM'))}</span></div></div>
      <div class="tp-team">${esc(safe(p.team, ''))}</div>
      <div class="tp-score"><b>${fmtNum(p.value, 0)}</b><span>Fantasy</span></div>
    </div>`).join('');
}

async function renderRecentForm(topPlayers) {
  const container = el('recentFormList');
  if (!Array.isArray(topPlayers)) return;
  const uniquePlayers = [];
  const seen = new Set();
  for (const p of topPlayers) {
    const pName = p.player_name || p.player || p.name;
    if (pName && !seen.has(pName)) {
      seen.add(pName);
      uniquePlayers.push(p);
    }
  }
  const players = uniquePlayers.slice(0, 4);
  if (!players.length) {
    container.innerHTML = loadingRow('No players to show form for.');
    return;
  }
  container.innerHTML = loadingRow('Loading form…');

  const forms = await Promise.allSettled(
    players.map(p => apiGet(`/players/${encodeURIComponent(p.player_name)}/form?last_n=5`))
  );

  const rowsHtml = players.map((p, idx) => {
    const res = forms[idx];
    const form = (res.status === 'fulfilled' && res.value.form) ? res.value.form : [];
    if (!form.length) {
      return `
        <div class="fl-row">
          <img class="fl-avatar fl-avatar-image" src="${playerImageUrl(p.player_name)}" alt="${esc(p.player_name)}" loading="lazy">
          <div class="fl-name">${esc(p.player_name)}</div>
          <div class="fl-dots"><span class="fl-no-data">no recent data</span></div>
        </div>`;
    }
    const isBowler = p.role === 'BOWL';
    const maxPoints = Math.max(...form.slice(0, 5).map(m => Number(m.fantasy_points) || 0), 1);
    const dots = form.slice(0, 5).map(m => {
      const good = isBowler ? (m.wickets || 0) >= 2 : (m.runs || 0) >= 50;
      const label = isBowler ? (m.wickets || 0) : (m.runs || 0);
      return `<div class="fl-bar-wrap" title="${m.fantasy_points} pts on ${m.date}"><div class="fl-bar ${good ? 'fl-win' : 'fl-loss'}" style="height:${Math.max(16, Math.round((Number(m.fantasy_points || 0) / maxPoints) * 42))}px"></div><span>${label}</span></div>`;
    }).join('');
    return `
      <div class="fl-row">
        <img class="fl-avatar fl-avatar-image" src="${playerImageUrl(p.player_name)}" alt="${esc(p.player_name)}" loading="lazy">
        <div class="fl-name">${esc(p.player_name)}</div>
        <div class="fl-dots">${dots}</div>
      </div>`;
  });

  container.innerHTML = rowsHtml.join('');
}

function renderPlayerInsights(pitch, captainSug, vstats) {
  const container = el('playerInsightsList');
  const bullets = [];

  if (pitch && pitch.pitch_summary) {
    bullets.push(pitch.pitch_summary);
  }
  if (captainSug && captainSug.suggestions && captainSug.suggestions.length) {
    const top = captainSug.suggestions[0];
    bullets.push(`Why C: ${top.player} — ${captainSug.why_captain || top.reason || 'strong projected points'} (${top.predicted_pts} pts projected).`);
    const vice = captainSug.suggestions[1];
    if (vice) {
      bullets.push(`Why VC: ${vice.player} — ${captainSug.why_vice_captain || vice.reason || 'strong projected points'} (${vice.predicted_pts} pts projected).`);
    }
    const strengths = Object.entries(captainSug.team_strength || {});
    if (strengths.length) {
      const strengthText = strengths.map(([team, score]) => `${team} ${fmtNum(score, 0)}`).join(' · ');
      bullets.push(`Team strength: ${strengthText}${captainSug.team_strength_favorite ? ` — ${captainSug.team_strength_favorite} rated strongest.` : ''}`);
    }
  }
  if (vstats && vstats.matches) {
    bullets.push(`Toss winners have won ${vstats.toss_win_pct}% of matches at this venue across ${vstats.matches} games analyzed.`);
  }

  if (!bullets.length) {
    container.innerHTML = loadingRow('Not enough data yet to generate insights for this matchup.');
    return;
  }
  container.innerHTML = bullets.map(txt => `<div class="pi-item"><span class="pi-ico">★</span><span>${esc(txt)}</span></div>`).join('');
}

/* ---------------------------------------------------------------
   AI Team Generator — the actual heavy compute, gated behind the button
--------------------------------------------------------------- */
function setupGenerator() {
  document.querySelectorAll('.tt-tab[data-tt]').forEach(tab => {
    if (tab.closest('#g2TtTabs')) return; // page-2 tabs handled separately
    tab.addEventListener('click', () => {
      document.querySelectorAll('.tt-tab[data-tt]').forEach(t => { if (!t.closest('#g2TtTabs')) t.classList.remove('active'); });
      tab.classList.add('active');
      state.numTeams = parseInt(tab.dataset.tt, 10);
    });
  });

  el('generateBtn').addEventListener('click', generateTeam);
}

async function generateTeam() {
  hideInlineError('generatorError');
  if (!state.currentUser) {
    showInlineError('generatorError', 'Sign in or create an account to generate your free daily team.');
    openLoginModal();
    return;
  }
  const btn = el('generateBtn');
  const original = btn.textContent;
  btn.textContent = '⏳ Generating…';
  btn.disabled = true;
  btn.classList.add('is-loading');
  el('pitchField').innerHTML = loadingRow('Building your AI XI from real squad + pitch + form data…');

  try {
    const wantTeams = Math.max(state.numTeams || 1, 1);
    const payload = {
      team1: state.team1,
      team2: state.team2,
      venue: state.venue,
      match_type: state.matchType,
      contest_type: state.contestType,
      num_teams: wantTeams,
    };
    const data = await apiPost('/fantasy/team/multiple', payload);
    const teams = data.teams || [];
    if (!teams.length) throw new Error('No team could be generated for this matchup.');

    state.lastGeneratedTeams = teams;
    renderGeneratedTeam(teams[0]);
    renderRecommendedTeams(teams.slice(1, 4));
    renderPhonePreview(teams[0]);
    renderAlertsBadge(teams[0]);
    renderMultiTeamGeneratorControls(teams);
  } catch (e) {
    showInlineError('generatorError', `Could not generate team: ${e.message}`);
    el('pitchField').innerHTML = `<div class="pf-placeholder">Generation failed — ${esc(e.message)}</div>`;
  } finally {
    btn.textContent = original;
    btn.disabled = false;
    btn.classList.remove('is-loading');
  }
}

function renderMultiTeamGeneratorControls(teams) {
  const container = el('genMultiTeamControls');
  if (!container) return;
  if (!Array.isArray(teams) || !teams.length) {
    container.style.display = 'none';
    return;
  }
  container.style.display = 'block';

  let html = `
    <div class="team-switcher-bar" id="genTeamSwitcherBar">
      ${teams.map((t, idx) => {
        const pts = Math.round(t.team_summary?.total_exp_points || t.projected_points || 0);
        return `<button class="ts-btn ${idx === 0 ? 'active' : ''}" data-gidx="${idx}">Team ${idx + 1} (${pts} pts)</button>`;
      }).join('')}
    </div>
    <div class="multi-team-toolbar" style="margin-top:6px">
      <div class="mt-title">⚡ 1-Click Multi-Team Actions (${teams.length} AI Teams)</div>
      <button class="btn-multi-copy" id="genCopyAllBtn">📋 Copy All (${teams.length})</button>
      <button class="btn-multi-copy" style="background:linear-gradient(135deg,#8b5cf6,#6366f1)" id="genSaveAllBtn">💾 Save All</button>
      <button class="btn-multi-share" id="genShareAllBtn">💬 WhatsApp Share</button>
      <button class="btn-multi-download" id="genDownloadCSVBtn">📥 Export CSV</button>
    </div>
  `;
  container.innerHTML = html;

  container.querySelectorAll('.ts-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      container.querySelectorAll('.ts-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      const idx = parseInt(btn.dataset.gidx, 10);
      if (teams[idx]) {
        renderGeneratedTeam(teams[idx]);
        renderPhonePreview(teams[idx]);
        renderAlertsBadge(teams[idx]);
      }
    });
  });

  el('genCopyAllBtn').addEventListener('click', () => {
    const formatted = teams.map((t, i) => ({
      name: `AI XI #${i + 1}`,
      captain: t.captain,
      vice_captain: t.vice_captain,
      match_label: `${state.team1} vs ${state.team2}`,
      players: (t.detailed || []).map(p => ({ name: p.player, role: p.role, credit: p.credit }))
    }));
    copyAllTeamsToClipboard(formatted, `${state.team1} vs ${state.team2} AI TEAMS`);
  });

  el('genShareAllBtn').addEventListener('click', () => {
    const formatted = teams.map((t, i) => ({
      name: `AI XI #${i + 1}`,
      captain: t.captain,
      vice_captain: t.vice_captain,
      match_label: `${state.team1} vs ${state.team2}`,
      players: (t.detailed || []).map(p => ({ name: p.player, role: p.role, credit: p.credit }))
    }));
    shareAllTeamsToWhatsApp(formatted, `${state.team1} vs ${state.team2} AI TEAMS`);
  });

  el('genDownloadCSVBtn').addEventListener('click', () => {
    const formatted = teams.map((t, i) => ({
      name: `AI XI #${i + 1}`,
      captain: t.captain,
      vice_captain: t.vice_captain,
      match_label: `${state.team1} vs ${state.team2}`,
      players: (t.detailed || []).map(p => p.player)
    }));
    downloadAllTeamsAsCSV(formatted, `${state.team1}_vs_${state.team2}_ai_teams.csv`);
  });

  el('genSaveAllBtn').addEventListener('click', async () => {
    if (!state.currentUser) {
      alert('Please log in first to save teams to your account.');
      return;
    }
    const btn = el('genSaveAllBtn');
    btn.disabled = true;
    btn.textContent = '⏳ Saving…';
    let savedCount = 0;
    for (let i = 0; i < teams.length; i++) {
      const t = teams[i];
      try {
        await apiPost('/teams', {
          name: `AI Team #${i + 1}`,
          team1: state.team1,
          team2: state.team2,
          venue: state.venue,
          match_label: `${state.team1} vs ${state.team2}`,
          contest_type: state.contestType,
          captain: t.captain,
          vice_captain: t.vice_captain,
          total_points: t.team_summary?.total_exp_points || 0,
          players: (t.detailed || []).map(p => ({ name: p.player, role: p.role, credit: p.credit }))
        });
        savedCount++;
      } catch (e) {
        console.error('Save team error:', e);
      }
    }
    btn.textContent = `✅ Saved ${savedCount} Teams!`;
    setTimeout(() => { btn.textContent = '💾 Save All'; btn.disabled = false; }, 3000);
  });
}

function shortPlayerName(fullName) {
  if (!fullName) return 'Player';
  const name = fullName.trim().replace(/\s+/g, ' ');
  const parts = name.split(/\s+/);
  if (parts.length === 1) return parts[0];

  // Show the real name when it fits; otherwise keep only a readable short form.
  if (name.length <= 18) return name;

  const first = parts[0];
  const last = parts[parts.length - 1];
  const firstInitial = first.length > 1 ? `${first[0]}.` : first;

  if (parts.length === 2) return `${firstInitial} ${last}`;
  return `${firstInitial} ${last}`;
}

function teamStyleLabel(style) {
  const s = String(style || '').trim().toUpperCase();
  const map = {
    SAFE: 'Safe',
    BALANCED: 'Balanced',
    TOP_11: 'Top 11',
    PITCH_BASED: 'Pitch Based',
    OPPOSITION_MATCHUP: 'Opposition Matchup',
    HIGH_UPSIDE: 'High Upside',
    DIFFERENTIAL: 'Differential',
    BEST_EFFORT: 'Best Effort',
  };
  return map[s] || s.replace(/_/g, ' ').replace(/\b\w/g, ch => ch.toUpperCase());
}

function roleLabel(role) {
  return { WK: 'WICKET-KEEPERS', BAT: 'BATTERS', AR: 'ALL-ROUNDERS', BOWL: 'BOWLERS' }[role] || role;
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

function groupByRole(detailed) {
  const groups = { WK: [], BAT: [], AR: [], BOWL: [] };
  (detailed || []).forEach(p => {
    const r = normalizeRole(p.role);
    if (!groups[r]) groups[r] = [];
    groups[r].push(p);
  });
  Object.keys(groups).forEach(role => {
    groups[role] = sortPlayersForPitch(groups[role], role);
  });
  return groups;
}

function pfPlayerHtml(p, captain, viceCaptain) {
  const pName = p.player || p.name || 'Player';
  const isCap = pName === captain || p.isCap;
  const isVc = pName === viceCaptain || p.isVc;
  const tag = isCap ? 'C' : isVc ? 'VC' : null;
  const playing = p.is_playing !== false && p.is_confirmed !== false;
  const pts = p.adjusted_pts !== undefined ? p.adjusted_pts : p.predicted_pts;
  window._pfPlayerData = window._pfPlayerData || {};
  window._pfPlayerData[pName] = p;

  const isDark = (p.team || '').toLowerCase().includes('aus') || (pName.charCodeAt(0) % 3 === 0);

  return `<div class="pf-player" onclick="openExplainCard(${JSON.stringify(pName)}, ${JSON.stringify(p.team || '')}, window._pfPlayerData[${JSON.stringify(pName)}].breakdown)">
    <div class="pf-avatar pf-avatar-photo">
      <img src="${playerImageUrl(pName)}" alt="${esc(pName)}" loading="lazy" onerror="this.onerror=null;this.src='${playerImageUrl(pName, true)}'">
      ${tag ? `<span class="pf-tag ${tag === 'VC' ? 'vc' : ''}">${tag}</span>` : ''}
      <span class="pf-playing-tag ${playing ? '' : 'bench'}">${playing ? 'XI' : 'BENCH'}</span>
    </div>
    <div class="pf-name-box ${isDark ? 'dark' : ''}" title="${esc(pName)}">${esc(shortPlayerName(pName))}</div>
    <div class="pf-subtext">${pts !== undefined ? fmtNum(pts, 0) + ' Pts' : fmtNum(p.credit || 8.5, 1) + ' Cr'}</div>
  </div>`;
}

function renderGeneratedTeam(team, prefix = '') {
  const detailed = team.detailed || [];
  const groups = groupByRole(detailed);
  const captain = team.captain, vc = team.vice_captain;

  el(prefix ? 'g2PitchField' : 'pitchField').innerHTML = ['WK', 'BAT', 'AR', 'BOWL'].map(role => `
    <div class="pitch-role-row pitch-role-${role.toLowerCase()}"><div class="pf-role-label">${roleLabel(role)}</div>
    <div class="pf-row">${(groups[role] || []).map(p => pfPlayerHtml(p, captain, vc)).join('')}</div></div>
  `).join('');

  const ts = team.team_summary || {};
  setText(prefix ? 'g2CreditsLeft' : 'creditsLeftVal', `${fmtNum((ts.budget_cap || 100) - (ts.credits_used || 0), 1)}`);
  setText(prefix ? 'g2TeamRating' : 'teamRatingVal', `${fmtNum(ts.total_exp_points, 0)}`);
  setText(prefix ? 'g2TeamConfidence' : 'teamConfidenceVal', `${fmtNum(team.confidence || ts.avg_confidence, 0)}%`);
  setText(prefix ? 'g2TotalCredits' : 'totalCreditsVal', `${fmtNum(ts.credits_used, 1)} / ${fmtNum(ts.budget_cap, 0)}`);

  const roles = ts.roles || {};
  setText(prefix ? 'g2CountWK' : 'countWK', roles.WK || 0);
  setText(prefix ? 'g2CountBAT' : 'countBAT', roles.BAT || 0);
  setText(prefix ? 'g2CountAR' : 'countAR', roles.AR || 0);
  setText(prefix ? 'g2CountBOWL' : 'countBOWL', roles.BOWL || 0);

  const capAv = el(prefix ? 'g2CapAvatar' : 'capAvatar'), vcAv = el(prefix ? 'g2VcAvatar' : 'vcAvatar');
  capAv.textContent = initials(captain); capAv.style.background = colorForName(captain);
  vcAv.textContent = initials(vc); vcAv.style.background = colorForName(vc);
  setText(prefix ? 'g2CapName' : 'capName', captain || '—');
  setText(prefix ? 'g2VcName' : 'vcName', vc || '—');

  if (!prefix) {
    const bal = ts.balance_score;
    let comboLabel = '—';
    if (bal !== undefined) {
      comboLabel = bal >= 90 ? 'Balanced' : bal >= 70 ? 'Slightly Skewed' : 'Unbalanced';
      comboLabel += ` (${bal}/100)`;
    }
    setText('teamComboTag', comboLabel);
  }
}

const REC_GRID_SELECT_FN = { g2RecTeamsGrid: 'selectG2Team', manualRecTeamsGrid: 'selectManualTeam' };
const recommendedTeamState = { variants: [], selectedIdx: -1 };

function renderRecommendedTeams(variants, gridId = 'recTeamsGrid', selectedIdx = -1) {
  const grid = el(gridId);
  if (!grid) return;
  if (gridId === 'recTeamsGrid') {
    recommendedTeamState.variants = variants;
    recommendedTeamState.selectedIdx = selectedIdx;
  }
  const source = gridId === 'recTeamsGrid' ? recommendedTeamState.variants : variants;
  const styleFilter = el('matchTeamStyleFilter')?.value || 'ALL';
  const scoreFilter = Number(el('matchTeamScoreFilter')?.value || '0');
  const confidenceFilter = Number(el('matchTeamConfidenceFilter')?.value || '0');
  const visible = source.map((team, index) => ({ team, index })).filter(({ team }) => {
    const style = String(team.team_style || '').toUpperCase();
    const points = Number(team.projected_points || team.team_summary?.total_exp_points || 0);
    const confidence = Number(team.confidence || 0);
    return (styleFilter === 'ALL' || style === styleFilter)
      && (!scoreFilter || points >= scoreFilter)
      && (!confidenceFilter || confidence >= confidenceFilter);
  });
  if (!visible.length) {
    grid.innerHTML = '<div class="rec-placeholder">Only one valid line-up could be generated for this matchup — try "2 Teams", "3 Teams" or "40 Teams".</div>';
    return;
  }
  const selectFn = REC_GRID_SELECT_FN[gridId];
  const clickable = !!selectFn;
  grid.innerHTML = visible.map(({ team: v, index }) => `
    <div class="rec-team-card${clickable && index === selectedIdx ? ' rt-selected' : ''}"${clickable ? ` onclick="${selectFn}(${index})" style="cursor:pointer"` : ''}>
      <div class="rt-top"><span class="rt-name">Team ${v.team_no || (index + 1)}</span>${v.confidence !== undefined ? `<span class="rt-conf">${v.confidence}%</span>` : ''}</div>
      <div class="rt-tag">${esc(teamStyleLabel(v.team_style || v.note || 'Alternate combination'))}${v.projected_points !== undefined ? ` · ${fmtNum(v.projected_points, 0)} pts` : ''}</div>
      <div class="rt-avatars">
        ${(v.best_xi || []).slice(0, 4).map(name => `<div class="rt-avatar" style="background:${colorForName(name)}">${initials(name)}</div>`).join('')}
        ${(v.best_xi || []).length > 4 ? `<div class="rt-avatar rt-more">+${v.best_xi.length - 4}</div>` : ''}
      </div>
    </div>`).join('');
}

function renderPhonePreview(team) {
  setText('phoneMatchTitle', `${state.team1} vs ${state.team2}`);
  const b1 = el('phoneBadge1'), b2 = el('phoneBadge2');
  if (b1) { b1.textContent = initials(state.team1); b1.style.background = colorForName(state.team1); }
  if (b2) { b2.textContent = initials(state.team2); b2.style.background = colorForName(state.team2); }
  setText('phoneTeam1', state.team1);
  setText('phoneTeam2', state.team2);
  setText('phoneVenueMeta', state.venue);

  const ts = team.team_summary || {};
  setText('phoneCredits', `Credits Left: ${fmtNum((ts.budget_cap || 100) - (ts.credits_used || 0), 1)}`);

  const all = team.detailed || [];
  const phoneEl = el('phonePitch');
  if (phoneEl) {
    let rows = '';
    for (let i = 0; i < all.length; i += 4) {
      rows += `<div class="pp-row">${all.slice(i, i + 4).map(p => `<div class="pp-avatar" style="background:${colorForName(p.player)}">${initials(p.player)}</div>`).join('')}</div>`;
    }
    phoneEl.innerHTML = rows || '<div class="pp-placeholder">No players</div>';
  }
}

function renderAlertsBadge(team) {
  const alerts = team.alerts || [];
  const badge = el('alertBadge');
  if (alerts.length) {
    badge.textContent = alerts.length;
    badge.style.display = 'inline-block';
    el('bellBtn').title = alerts.map(a => a.message).join('\n');
  } else {
    badge.style.display = 'none';
    el('bellBtn').title = 'No player alerts for the last generated team';
  }
}

/* ---------------------------------------------------------------
   Venue autocomplete — type-to-filter suggestions dropdown.
   Works on plain <input> fields (venueSelect, g2Venue, manualVenue,
   h2hVenue); free typing is still allowed, suggestions are a shortcut.
--------------------------------------------------------------- */
function setupVenueAutocomplete(inputId, onCommit) {
  const input = el(inputId);
  if (!input) return;
  const wrap = input.closest('.venue-combo-wrap');
  const box = wrap ? wrap.querySelector('.venue-suggest') : null;
  if (!box) return;

  let activeIdx = -1;

  function matchesFor(query) {
    const q = (query || '').trim().toLowerCase();
    const list = state.venues || [];
    if (!q) return list.slice(0, 8);
    return list.filter(v =>
      (v.name || '').toLowerCase().includes(q) || (v.city || '').toLowerCase().includes(q)
    ).slice(0, 8);
  }

  function renderSuggestions() {
    const matches = matchesFor(input.value);
    activeIdx = -1;
    if (!matches.length) {
      box.innerHTML = `<div class="venue-suggest-empty">${
        (state.venues || []).length ? 'Koi venue match nahi hua — apna text rakh sakte ho.' : 'Venues load ho rahe hain…'
      }</div>`;
    } else {
      box.innerHTML = matches.map((v, i) => `
        <div class="venue-suggest-item" data-idx="${i}" data-name="${esc(v.name)}">
          <span>${esc(v.name)}</span>${v.city ? `<span class="vs-city">${esc(v.city)}</span>` : ''}
        </div>`).join('');
    }
    box.style.display = 'block';
  }

  function hideSuggestions() { box.style.display = 'none'; activeIdx = -1; }

  function selectVenue(name) {
    input.value = name;
    hideSuggestions();
    if (onCommit) onCommit(name);
  }

  input.addEventListener('input', () => { renderSuggestions(); });
  input.addEventListener('focus', () => { renderSuggestions(); });
  input.addEventListener('blur', () => {
    // Delay so a suggestion click (mousedown) still registers before we hide.
    setTimeout(() => {
      hideSuggestions();
      const exact = (state.venues || []).find(v => v.name.toLowerCase() === input.value.trim().toLowerCase());
      if (onCommit) onCommit(exact ? exact.name : input.value.trim());
    }, 150);
  });
  input.addEventListener('keydown', (e) => {
    if (box.style.display === 'none') return;
    const items = box.querySelectorAll('.venue-suggest-item');
    if (!items.length) return;
    if (e.key === 'ArrowDown') { e.preventDefault(); activeIdx = Math.min(items.length - 1, activeIdx + 1); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); activeIdx = Math.max(0, activeIdx - 1); }
    else if (e.key === 'Enter') {
      e.preventDefault();
      if (activeIdx >= 0) selectVenue(items[activeIdx].dataset.name);
      else { hideSuggestions(); if (onCommit) onCommit(input.value.trim()); }
      return;
    } else if (e.key === 'Escape') { hideSuggestions(); return; }
    else return;
    items.forEach((it, i) => it.classList.toggle('active', i === activeIdx));
  });
  box.addEventListener('mousedown', (e) => {
    const item = e.target.closest('.venue-suggest-item');
    if (!item) return;
    e.preventDefault(); // keep focus on input so blur doesn't fire first
    selectVenue(item.dataset.name);
  });
}

function setupAllVenueAutocompletes() {
  setupVenueAutocomplete('venueSelect', (name) => { state.venue = name; refreshMatchContext(); });
  setupVenueAutocomplete('g2Venue', () => {});
  setupVenueAutocomplete('manualVenue', () => {});
  setupVenueAutocomplete('h2hVenue', () => {});
}

/* ---------------------------------------------------------------
   Team autocomplete — type-to-filter suggestions dropdown.
   Works on editable <input> fields (team1Select, team2Select, h2hTeam1, h2hTeam2);
   free typing is allowed, suggestions provide fast 1-click selection.
--------------------------------------------------------------- */
function setupTeamAutocomplete(inputId, onCommit) {
  const input = el(inputId);
  if (!input) return;
  const wrap = input.closest('.venue-combo-wrap, .team-combo-wrap');
  const box = wrap ? wrap.querySelector('.venue-suggest, .team-suggest') : null;
  if (!box) return;

  let activeIdx = -1;

  function matchesFor(query) {
    const q = (query || '').trim().toLowerCase();
    const list = state.teams || [];
    if (!q) return list.slice(0, 10);
    return list.filter(t =>
      (t.name || '').toLowerCase().includes(q)
    ).slice(0, 10);
  }

  function renderSuggestions() {
    const matches = matchesFor(input.value);
    activeIdx = -1;
    if (!matches.length) {
      box.innerHTML = `<div class="venue-suggest-empty">${
        (state.teams || []).length ? 'Koi team match nahi hua — apna custom text rakh sakte ho.' : 'Teams load ho rahe hain…'
      }</div>`;
    } else {
      box.innerHTML = matches.map((t, i) => `
        <div class="venue-suggest-item team-suggest-item" data-idx="${i}" data-name="${esc(t.name)}">
          <span>${esc(t.name)}</span>${t.matches_played ? `<span class="vs-city">${t.matches_played} matches</span>` : ''}
        </div>`).join('');
    }
    box.style.display = 'block';
  }

  function hideSuggestions() { box.style.display = 'none'; activeIdx = -1; }

  function selectTeam(name) {
    input.value = name;
    hideSuggestions();
    if (onCommit) onCommit(name);
  }

  input.addEventListener('input', () => { renderSuggestions(); });
  input.addEventListener('focus', () => { renderSuggestions(); });
  input.addEventListener('blur', () => {
    setTimeout(() => {
      hideSuggestions();
      const exact = (state.teams || []).find(t => (t.name || '').toLowerCase() === input.value.trim().toLowerCase());
      if (onCommit) onCommit(exact ? exact.name : input.value.trim());
    }, 180);
  });
  input.addEventListener('keydown', (e) => {
    if (box.style.display === 'none') return;
    const items = box.querySelectorAll('.venue-suggest-item, .team-suggest-item');
    if (!items.length) return;
    if (e.key === 'ArrowDown') { e.preventDefault(); activeIdx = Math.min(items.length - 1, activeIdx + 1); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); activeIdx = Math.max(0, activeIdx - 1); }
    else if (e.key === 'Enter') {
      e.preventDefault();
      if (activeIdx >= 0 && items[activeIdx]) selectTeam(items[activeIdx].dataset.name);
      else { hideSuggestions(); if (onCommit) onCommit(input.value.trim()); }
      return;
    } else if (e.key === 'Escape') { hideSuggestions(); return; }
    else return;
    items.forEach((it, i) => it.classList.toggle('active', i === activeIdx));
  });
  box.addEventListener('mousedown', (e) => {
    const item = e.target.closest('.venue-suggest-item, .team-suggest-item');
    if (!item) return;
    e.preventDefault();
    selectTeam(item.dataset.name);
  });
}

function setupAllTeamAutocompletes() {
  setupTeamAutocomplete('team1Select', (name) => { state.team1 = name; state.tossWinner = null; setupPitchTossControls(); refreshMatchContext(); });
  setupTeamAutocomplete('team2Select', (name) => { state.team2 = name; state.tossWinner = null; setupPitchTossControls(); refreshMatchContext(); });
  setupTeamAutocomplete('h2hTeam1', (name) => {});
  setupTeamAutocomplete('h2hTeam2', (name) => {});
}

/* ================================================================
   PAGE 2: AI TEAM GENERATOR — FULL STUDIO
================================================================= */
function setupGeneratorPage() {
  const tabs = el('g2TtTabs');
  if (tabs) {
    tabs.querySelectorAll('.tt-tab').forEach(tab => {
      tab.addEventListener('click', () => {
        tabs.querySelectorAll('.tt-tab').forEach(t => t.classList.remove('active'));
        tab.classList.add('active');
        state.g2NumTeams = parseInt(tab.dataset.tt, 10);
      });
    });
  }
  state.g2NumTeams = 1;

  const btn = el('g2GenerateBtn');
  if (btn) btn.addEventListener('click', generateTeamPage2);

  const histBtn = el('g2HistoryBtn');
  if (histBtn) histBtn.addEventListener('click', loadBestTeamHistory);

  const saveBtn = el('g2SaveBtn');
  if (saveBtn) saveBtn.addEventListener('click', saveGeneratedTeam);

  const sendBtn = el('g2SendToManualBtn');
  if (sendBtn) sendBtn.addEventListener('click', sendG2TeamToManual);

  const advBtn = el('g2AdvancedBtn');
  if (advBtn) advBtn.addEventListener('click', loadAdvancedFantasyTeam);
}

function splitCsv(v) {
  return (v || '').split(',').map(s => s.trim()).filter(Boolean);
}

function _g2ParamsKey(payload) {
  return JSON.stringify([
    payload.team1, payload.team2, payload.venue, payload.match_type,
    payload.contest_type, payload.must_include, payload.must_exclude, payload.num_teams,
  ]);
}

async function generateTeamPage2() {
  hideInlineError('g2Error');
  if (!state.currentUser) {
    showInlineError('g2Error', 'Sign in or create an account to generate teams.');
    openLoginModal();
    return;
  }
  const btn = el('g2GenerateBtn');
  const original = btn.textContent;

  const team1 = el('g2Team1').value, team2 = el('g2Team2').value, venue = el('g2Venue').value, matchType = el('g2MatchType').value;
  const bulkMode = (state.g2NumTeams || 1) > 1; // 2 / 3 / 40 tabs → show the whole batch in one shot
  const payload = {
    team1, team2, venue,
    match_type: matchType,
    contest_type: el('g2Contest').value,
    num_teams: bulkMode ? state.g2NumTeams : 1,
    must_include: splitCsv(el('g2MustInclude').value),
    must_exclude: splitCsv(el('g2MustExclude').value),
  };
  const key = _g2ParamsKey(payload);

  // Single-team mode: same matchup/filters as last time and the last batch
  // still has an unshown team → just advance to the next distinct XI
  // instantly (no backend round-trip, never repeats a team).
  if (!bulkMode && state.g2ParamsKey === key && state.g2LastTeams && state.g2Cursor < state.g2LastTeams.length - 1) {
    state.g2Cursor += 1;
    selectG2Team(state.g2Cursor);
    return;
  }

  btn.textContent = bulkMode ? `⏳ Generating ${payload.num_teams} teams…` : '⏳ Generating…';
  btn.disabled = true;
  el('g2PitchField').innerHTML = loadingRow(bulkMode ? `Building ${payload.num_teams} unique AI teams…` : 'Building your AI XI…');
  el('g2SaveBtn').disabled = true;

  try {
    const data = await apiPost('/fantasy/team/multiple', payload);
    const teams = data.teams || [];
    if (!teams.length) throw new Error('No team could be generated for this matchup.');

    state.g2LastTeams = teams;
    const sameQueue = !!state.g2SessionKey && state.g2SessionKey === data.session_key;
    state.g2ParamsKey = key;
    state.g2SessionKey = data.session_key || null;
    state.g2GenerationPayload = { ...payload };
    if (!sameQueue) state.g2SavedTeamSignatures = new Set();
    state.g2Cursor = 0;
    state.g2Match = { team1, team2, venue, matchType, contestType: payload.contest_type };
    selectG2Team(0);
  } catch (e) {
    showInlineError('g2Error', `Could not generate team: ${e.message}`);
    el('g2PitchField').innerHTML = `<div class="pf-placeholder">Generation failed — ${esc(e.message)}</div>`;
  } finally {
    btn.textContent = original;
    btn.disabled = false;
  }
}

// Loads teams[idx] into the main pitch preview and marks it selected in the
// grid — used both right after generation and when a card is clicked.
function selectG2Team(idx) {
  const teams = state.g2LastTeams || [];
  if (!teams[idx]) return;
  state.g2Cursor = idx;
  renderGeneratedTeam(teams[idx], 'g2');
  const bulkMode = (state.g2NumTeams || 1) > 1;
  renderRecommendedTeams(
    bulkMode ? teams : teams.slice(1, 4),
    'g2RecTeamsGrid',
    bulkMode ? idx : -1,
  );
  el('g2SaveBtn').disabled = false;
  const sendBtn = el('g2SendToManualBtn');
  if (sendBtn) sendBtn.disabled = false;
  const liveMatch = (state.liveProviderMatches || []).find(
    match => match.match_id === state.liveProviderMatchId,
  );
  if (liveMatch) renderSelectedLiveTeamPoints(liveMatch);
}

/* ---------------------------------------------------------------
   Connect AI Team Generator → Manual Team Builder
   "Edit This Team in Manual Builder" button: takes the currently
   shown AI XI (state.g2LastTeams[state.g2Cursor]) and copies its
   11 players — split back into their two teams — into the Manual
   Team Builder's player lists, then switches to that page so the
   user can tweak names/roles/credits and re-generate or optimize.
--------------------------------------------------------------- */
function setManualPlayerList(listId, players) {
  const list = el(listId);
  if (!list) return;
  list.innerHTML = '';
  players.forEach(p => {
    const row = addManualPlayerRow(listId);
    fillManualPlayerRow(row, {
      name: p.name,
      role: normalizeRole(p.role),
      credit: p.credit || 8.5,
    });
  });
}

function showManualSyncStatus(msg, cls) {
  const box = el('manualSyncStatus');
  if (!box) return;
  box.style.display = 'block';
  box.className = `bulk-player-status ${cls || 'bulk-status-ok'}`;
  box.textContent = msg;
}

function sendG2TeamToManual() {
  const teams = state.g2LastTeams || [];
  const team = teams[state.g2Cursor];
  if (!team) return;

  const match = state.g2Match || {};
  const t1Name = match.team1 || '';
  const t2Name = match.team2 || '';
  const detailed = team.detailed || [];

  const t1Players = [];
  const t2Players = [];
  detailed.forEach(p => {
    const isTeam2 = p.team && t2Name && p.team.toLowerCase() === t2Name.toLowerCase();
    (isTeam2 ? t2Players : t1Players).push({ name: p.player, role: p.role, credit: p.credit });
  });

  el('manualTeam1Name').value = t1Name;
  el('manualTeam2Name').value = t2Name;
  if (match.venue) el('manualVenue').value = match.venue;
  if (match.matchType) el('manualMatchType').value = match.matchType;
  if (match.contestType) el('manualContest').value = match.contestType;

  setManualPlayerList('manualTeam1List', t1Players);
  setManualPlayerList('manualTeam2List', t2Players);

  goToPage('manual');
  showManualSyncStatus(
    `✓ AI Generator ki XI yaha aa gayi — ${esc(t1Name)}: ${t1Players.length} players, ${esc(t2Name)}: ${t2Players.length} players. Chaho to edit karo, phir "Generate Best 11" ya "AI Optimize" dabao.`,
    'bulk-status-ok'
  );
}

/* ================================================================
   MANUAL TEAM BUILDER — user khud dono teams ke players type karta hai
================================================================= */
const ROLE_OPTIONS = ['BAT', 'BOWL', 'AR', 'WK'];

function manualPlayerRowHtml(idx) {
  return `
    <div class="manual-player-row" data-idx="${idx}">
      <div class="player-combo-wrap">
        <input class="select-field" placeholder="Player name" data-field="name" autocomplete="off">
        <div class="player-suggest" style="display:none"></div>
      </div>
      <select class="select-field" data-field="role">
        ${ROLE_OPTIONS.map(r => `<option value="${r}">${r}</option>`).join('')}
      </select>
      <input class="select-field" type="number" step="0.5" min="4" max="12" value="8.5" data-field="credit">
      <button type="button" class="manual-player-remove" title="Remove player">×</button>
    </div>`;
}

function addManualPlayerRow(listId) {
  const list = el(listId);
  const idx = list.children.length;
  list.insertAdjacentHTML('beforeend', manualPlayerRowHtml(idx));
  const row = list.lastElementChild;
  row.querySelector('.manual-player-remove').addEventListener('click', () => row.remove());
  setupPlayerNameAutocomplete(row);
  return row;
}

/* ---------------------------------------------------------------
   Bulk Paste Players — user ek box mein 11 naam paste karta hai
   (ek line = ek player). Optionally "Naam, Role, Credit" format bhi
   de sakta hai — agar role/credit khud diya hai to wahi use hoga,
   warna /players/search se DB match karke role + Dream11 credit
   auto-fill ho jata hai. Match na mile to typed naam ke saath
   default BAT/8.5 row ban jati hai (user baad mein edit kar sakta hai).
--------------------------------------------------------------- */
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

async function resolveBulkPlayer(line) {
  const parsed = parsePlayerLine(line);
  if (!parsed || !parsed.cleanName) return null;

  if (parsed.hasExplicitDetails) {
    return {
      name: parsed.cleanName,
      role: normalizeRole(parsed.explicitRole),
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
      const finalRole = normalizeRole(rawRole);
      return {
        name: best.name || best.player_name || parsed.cleanName,
        role: finalRole,
        credit: best.dream11_credit ? Number(best.dream11_credit).toFixed(1) : 8.5,
        matched: true,
      };
    } else {
      const fallbackRole = parsed.inferredRole ? normalizeRole(parsed.inferredRole) : null;
      return {
        name: parsed.cleanName,
        role: fallbackRole,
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

function fillManualPlayerRow(row, data) {
  row.querySelector('[data-field="name"]').value = data.name;
  row.querySelector('[data-field="role"]').value = data.role;
  row.querySelector('[data-field="credit"]').value = data.credit;
}

async function handleBulkAddPlayers(listId, textareaId, statusId, btnId) {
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

  const results = (await Promise.all(lines.map(resolveBulkPlayer))).filter(Boolean);

  // Empty rows (no name typed yet) ko bharo pehle, phir naye rows add karo.
  const list = el(listId);
  let emptyRows = Array.from(list.querySelectorAll('.manual-player-row'))
    .filter(r => !r.querySelector('[data-field="name"]').value.trim());

  results.forEach(data => {
    let row = emptyRows.shift();
    if (!row) row = addManualPlayerRow(listId);
    fillManualPlayerRow(row, data);
  });

  const matchedCount = results.filter(r => r.matched).length;
  const unmatchedCount = results.length - matchedCount;
  if (unmatchedCount === 0) {
    statusEl.className = 'bulk-player-status bulk-status-ok';
    statusEl.textContent = `✓ ${matchedCount} player${matchedCount > 1 ? 's' : ''} added — role & credit auto-filled.`;
  } else {
    statusEl.className = 'bulk-player-status bulk-status-warn';
    statusEl.textContent = `✓ ${matchedCount} matched, ⚠ ${unmatchedCount} not found in DB (added with default BAT/8.5 — check/edit manually).`;
  }
  textarea.value = '';
  if (btn) btn.disabled = false;
}

function setupBulkPlayerBox(textareaId, listId, statusId, btnId) {
  const btn = el(btnId);
  if (!btn) return;
  btn.addEventListener('click', () => handleBulkAddPlayers(listId, textareaId, statusId, btnId));
}

/* ---------------------------------------------------------------
   Player-name autocomplete for Manual Team Builder rows — type-ahead
   against /players/search. Picking a suggestion auto-fills role +
   Dream11 credit too, so the AI has real data to work with.
*/
function normalizeRole(raw) {
  if (!raw) return 'BAT';
  const val = String(raw).trim().toUpperCase();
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

function setupPlayerNameAutocomplete(row) {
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
      box.innerHTML = `<div class="venue-suggest-empty">Koi match nahi mila — naam khud type kar sakte ho.</div>`;
    } else {
      box.innerHTML = players.map((p, i) => {
        const name = p.player_name || p.name;
        const team = p.team || p.current_team || '';
        const role = normalizeRole(p.role);
        return `
        <div class="venue-suggest-item" data-idx="${i}">
          <span>${esc(name)}</span>
          <span class="vs-city">${esc(team)}${team && role ? ' · ' : ''}${esc(role)}</span>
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
        // Query could've changed while the request was in flight.
        if (input.value.trim() === q) renderSuggestions(data.players || []);
      } catch (e) {
        hideSuggestions();
      }
    }, 250);
  });

  input.addEventListener('focus', () => {
    if (lastResults.length && input.value.trim().length >= 2) renderSuggestions(lastResults);
  });

  input.addEventListener('blur', () => {
    // Delay so a suggestion click (mousedown) still registers before we hide.
    setTimeout(hideSuggestions, 150);
  });

  input.addEventListener('keydown', (e) => {
    if (box.style.display === 'none') return;
    const items = box.querySelectorAll('.venue-suggest-item');
    if (!items.length) return;
    if (e.key === 'ArrowDown') { e.preventDefault(); activeIdx = Math.min(items.length - 1, activeIdx + 1); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); activeIdx = Math.max(0, activeIdx - 1); }
    else if (e.key === 'Enter') {
      e.preventDefault();
      if (activeIdx >= 0) selectPlayer(lastResults[activeIdx]);
      else hideSuggestions();
      return;
    } else if (e.key === 'Escape') { hideSuggestions(); return; }
    else return;
    items.forEach((it, i) => it.classList.toggle('active', i === activeIdx));
  });

  box.addEventListener('mousedown', (e) => {
    const item = e.target.closest('.venue-suggest-item');
    if (!item) return;
    e.preventDefault(); // keep focus on input so blur doesn't fire first
    selectPlayer(lastResults[Number(item.dataset.idx)]);
  });
}

function readManualPlayerList(listId) {
  return Array.from(el(listId).querySelectorAll('.manual-player-row')).map(row => ({
    name: row.querySelector('[data-field="name"]').value.trim(),
    role: row.querySelector('[data-field="role"]').value,
    credit: parseFloat(row.querySelector('[data-field="credit"]').value) || 8.5,
  })).filter(p => p.name);
}

function setupManualBuilder() {
  if (!el('manualTeam1List') || !el('manualTeam2List')) return;

  // Seed both lists with 11 empty rows to start — user can add more or leave blank ones out.
  for (let i = 0; i < 11; i++) {
    addManualPlayerRow('manualTeam1List');
    addManualPlayerRow('manualTeam2List');
  }

  el('manualTeam1AddBtn').addEventListener('click', () => addManualPlayerRow('manualTeam1List'));
  el('manualTeam2AddBtn').addEventListener('click', () => addManualPlayerRow('manualTeam2List'));
  el('manualGenerateBtn').addEventListener('click', generateManualTeam);

  // Select Team Type — 1 / 2 / 3 / 40 teams, same as AI Team Generator.
  state.manualNumTeams = 1;
  const manualTabs = el('manualTtTabs');
  if (manualTabs) {
    manualTabs.querySelectorAll('.tt-tab').forEach(tab => {
      tab.addEventListener('click', () => {
        manualTabs.querySelectorAll('.tt-tab').forEach(t => t.classList.remove('active'));
        tab.classList.add('active');
        state.manualNumTeams = parseInt(tab.dataset.tt, 10);
      });
    });
  }

  // Bulk Paste Players — ek box mein saare naam, button dabate hi auto-match ho jate hain
  setupBulkPlayerBox('manualTeam1Bulk', 'manualTeam1List', 'manualTeam1BulkStatus', 'manualTeam1BulkBtn');
  setupBulkPlayerBox('manualTeam2Bulk', 'manualTeam2List', 'manualTeam2BulkStatus', 'manualTeam2BulkBtn');

  // Connect Manual Builder → AI: "Auto-fill Squad from AI" pulls that team's
  // full real squad (with DB role + Dream11 credit already correct) straight
  // from the same database the AI Team Generator uses, so users don't have
  // to type player names by hand at all.
  const auto1Btn = el('manualTeam1AutoBtn');
  if (auto1Btn) auto1Btn.addEventListener('click', () =>
    autofillManualSquadFromAI('manualTeam1Name', 'manualTeam1List', 'manualTeam1AutoStatus', 'manualTeam1AutoBtn'));
  const auto2Btn = el('manualTeam2AutoBtn');
  if (auto2Btn) auto2Btn.addEventListener('click', () =>
    autofillManualSquadFromAI('manualTeam2Name', 'manualTeam2List', 'manualTeam2AutoStatus', 'manualTeam2AutoBtn'));

  // Feature 4: AI Team Optimize button
  const optimizeBtn = el('manualOptimizeBtn');
  if (optimizeBtn) {
    optimizeBtn.disabled = false;
    optimizeBtn.addEventListener('click', optimizeManualTeam);
  }

  // Save manual team button
  const saveBtn = el('manualSaveBtn');
  if (saveBtn) {
    saveBtn.addEventListener('click', saveManualGeneratedTeam);
  }

  // View in AI Team Generator button
  const sendToG2Btn = el('manualSendToG2Btn');
  if (sendToG2Btn) {
    sendToG2Btn.addEventListener('click', () => {
      goToPage('generator');
    });
  }
}

/* ---------------------------------------------------------------
   "Auto-fill Squad from AI" — reads the team name typed/selected in
   the Manual Builder, fetches that team's full real squad from the
   AI's own database (GET /players/{team_name}/team, role-wise, with
   real Dream11 credits) and replaces the manual player list with it.
   User can then remove/edit players before generating their best 11.
--------------------------------------------------------------- */
async function autofillManualSquadFromAI(nameInputId, listId, statusId, btnId) {
  const nameInput = el(nameInputId);
  const statusEl = el(statusId);
  const btn = btnId ? el(btnId) : null;
  const teamName = (nameInput.value || '').trim();

  if (!teamName) {
    statusEl.className = 'bulk-player-status bulk-status-warn';
    statusEl.textContent = 'Pehle team ka naam bharo ya list se select karo.';
    return;
  }

  if (btn) btn.disabled = true;
  statusEl.className = 'bulk-player-status bulk-status-loading';
  statusEl.textContent = `${teamName} ka squad AI database se laaya ja raha hai…`;

  try {
    const data = await apiGet(`/players/${encodeURIComponent(teamName)}/team`);
    const byRole = data.by_role || {};
    const players = [];
    Object.keys(byRole).forEach(role => {
      (byRole[role] || []).forEach(p => {
        players.push({ name: p.name, role: normalizeRole(role), credit: p.dream11_credit || 8.5 });
      });
    });

    if (!players.length) {
      statusEl.className = 'bulk-player-status bulk-status-warn';
      statusEl.textContent = `"${teamName}" ka squad database me nahi mila — naam check karo ya khud players add karo.`;
      return;
    }

    setManualPlayerList(listId, players);
    statusEl.className = 'bulk-player-status bulk-status-ok';
    statusEl.textContent = `✓ ${players.length} players auto-fill ho gaye (real role + Dream11 credit ke saath). Zaroorat ke hisaab se edit/remove karo.`;
  } catch (e) {
    statusEl.className = 'bulk-player-status bulk-status-warn';
    statusEl.textContent = `Squad fetch nahi ho paaya: ${e.message}`;
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function generateManualTeam() {
  hideInlineError('manualError');
  if (!state.currentUser) {
    showInlineError('manualError', 'Sign in or create an account to generate teams.');
    openLoginModal();
    return;
  }

  const team1Name = el('manualTeam1Name').value.trim();
  const team2Name = el('manualTeam2Name').value.trim();
  const team1Players = readManualPlayerList('manualTeam1List');
  const team2Players = readManualPlayerList('manualTeam2List');

  if (!team1Name || !team2Name) {
    showInlineError('manualError', 'Dono teams ke naam bharo.');
    return;
  }
  if (team1Players.length < 11) {
    showInlineError('manualError', `${team1Name}: kam se kam 11 players do (abhi ${team1Players.length} hain).`);
    return;
  }
  if (team2Players.length < 11) {
    showInlineError('manualError', `${team2Name}: kam se kam 11 players do (abhi ${team2Players.length} hain).`);
    return;
  }
  const suppliedNames = [...team1Players, ...team2Players]
    .map(player => player.name.trim().replace(/\s+/g, ' ').toLowerCase());
  const uniqueCount = new Set(suppliedNames).size;
  if (uniqueCount < 22) {
    showInlineError('manualError', `22 unique players chahiye (Team 1: ${team1Players.length}, Team 2: ${team2Players.length}, unique: ${uniqueCount}).`);
    return;
  }

  const numTeams = state.manualNumTeams || 1;
  const btn = el('manualGenerateBtn');
  const original = btn.textContent;
  btn.textContent = numTeams > 1 ? `⏳ Generating ${numTeams} teams…` : '⏳ Generating…';
  btn.disabled = true;
  el('manualPitchField').innerHTML = loadingRow(
    numTeams > 1 ? `Aapke diye gaye players se ${numTeams} unique teams banayi ja rahi hain…` : 'Aapke diye gaye players se best 11 banaya ja raha hai…'
  );

  try {
    const payload = {
      team1_name: team1Name,
      team2_name: team2Name,
      team1_players: team1Players,
      team2_players: team2Players,
      venue: el('manualVenue').value.trim(),
      match_type: el('manualMatchType').value,
      contest_type: el('manualContest').value,
      must_include: splitCsv(el('manualMustInclude').value),
      must_exclude: splitCsv(el('manualMustExclude').value),
      num_teams: numTeams,
    };
    const data = await apiPost('/fantasy/team/manual', payload);
    const teams = data.teams && data.teams.length ? data.teams : (data.team ? [data.team] : []);
    if (!teams.length) throw new Error('Team generate nahi ho paayi.');

    state.manualLastTeams = teams;
    state.manualCursor = 0;

    // Sync generated teams into AI Team Generator (g2) so they are immediately
    // active, rendered, and editable in the AI Team Generator tab as well!
    state.g2LastTeams = teams;
    state.g2SessionKey = null;
    state.g2GenerationPayload = null;
    state.g2SavedTeamSignatures = new Set();
    state.g2Cursor = 0;
    state.g2Match = {
      team1: team1Name,
      team2: team2Name,
      venue: el('manualVenue') ? el('manualVenue').value.trim() : '',
      contestType: el('manualContest') ? el('manualContest').value : 'grand_league',
    };
    if (el('g2Team1')) el('g2Team1').value = team1Name;
    if (el('g2Team2')) el('g2Team2').value = team2Name;
    if (el('g2Venue')) el('g2Venue').value = el('manualVenue') ? el('manualVenue').value.trim() : '';
    if (el('g2Contest')) el('g2Contest').value = el('manualContest') ? el('manualContest').value : 'grand_league';

    selectG2Team(0);
    selectManualTeam(0);
  } catch (e) {
    showInlineError('manualError', `Generate nahi ho paaya: ${e.message}`);
    el('manualPitchField').innerHTML = `<div class="pf-placeholder">Generation failed — ${esc(e.message)}</div>`;
  } finally {
    btn.textContent = original;
    btn.disabled = false;
  }
}

// Loads teams[idx] into the manual pitch preview and marks it selected in
// the alternates grid — mirrors selectG2Team() on the AI Generator page.
function selectManualTeam(idx) {
  const teams = state.manualLastTeams || [];
  if (!teams[idx]) return;
  state.manualCursor = idx;
  renderGeneratedTeam(teams[idx], 'manual');
  const bulkMode = (state.manualNumTeams || 1) > 1;
  renderRecommendedTeams(
    bulkMode ? teams : teams.slice(1, 4),
    'manualRecTeamsGrid',
    bulkMode ? idx : -1,
  );
  const saveBtn = el('manualSaveBtn');
  if (saveBtn) saveBtn.disabled = false;
  const sendToG2Btn = el('manualSendToG2Btn');
  if (sendToG2Btn) sendToG2Btn.disabled = false;

  // Sync selected index to AI Team Generator as well
  if (state.g2LastTeams === teams || (state.g2LastTeams && state.g2LastTeams.length === teams.length)) {
    state.g2Cursor = idx;
    selectG2Team(idx);
  }
}

// Feature 4: AI Team Optimize — takes the current manual team and suggests optimal swaps
async function optimizeManualTeam() {
  hideInlineError('manualError');

  const team1Name = el('manualTeam1Name').value.trim();
  const team2Name = el('manualTeam2Name').value.trim();
  const team1Players = readManualPlayerList('manualTeam1List');
  const team2Players = readManualPlayerList('manualTeam2List');

  if (!team1Name || !team2Name) {
    showInlineError('manualError', 'Dono teams ke naam bharo pehle.');
    return;
  }
  if (team1Players.length < 11) {
    showInlineError('manualError', `${team1Name}: kam se kam 11 players do (abhi ${team1Players.length} hain).`);
    return;
  }
  if (team2Players.length < 11) {
    showInlineError('manualError', `${team2Name}: kam se kam 11 players do (abhi ${team2Players.length} hain).`);
    return;
  }

  const optimizeBtn = el('manualOptimizeBtn');
  const original = optimizeBtn.textContent;
  optimizeBtn.textContent = '⏳ Optimizing…';
  optimizeBtn.disabled = true;

  try {
    // API expects: { players: List[str], team1: str, team2: str, venue: str }
    const allPlayerNames = [
      ...team1Players.map(p => p.name),
      ...team2Players.map(p => p.name),
    ];
    const payload = {
      players: allPlayerNames,
      team1: team1Name,
      team2: team2Name,
      venue: el('manualVenue').value.trim(),
    };
    const data = await apiPost('/fantasy/team-optimize', payload);
    const swaps = data.swaps || data.optimizations || data.suggestions || [];

    const resultBox = el('manualOptimizeResult');
    if (!resultBox) {
      // Create a result container if it doesn't exist
      const container = el('manualPitchField');
      container.insertAdjacentHTML('beforebegin', `<div id="manualOptimizeResult" class="optimize-result"></div>`);
    }

    const resBox = el('manualOptimizeResult');
    if (!swaps.length) {
      resBox.innerHTML = `<div class="pi-item"><span class="pi-ico">✅</span><span>No swaps suggested — your team is already optimal!</span></div>`;
    } else {
      resBox.innerHTML = `
        <div class="card-title" style="font-size:14px;margin-bottom:8px">🤖 AI Optimization Suggestions</div>
        ${swaps.slice(0, 8).map(s => `
          <div class="data-row" style="cursor:default;border-left:3px solid var(--purple);margin-bottom:6px">
            <div class="dr-main">
              <div class="dr-title">${esc(s.player_out || s.out || '?')} ➜ ${esc(s.player_in || s.in || s.suggestion || '?')}</div>
              <div class="dr-sub">${esc(s.reason || s.reasoning || 'Improves team balance and projected points')}</div>
            </div>
            <div class="dr-value" style="font-size:12px">+${fmtNum(s.points_gain || s.gain || 0, 1)} pts</div>
          </div>`).join('')}
      `;
    }
  } catch (e) {
    showInlineError('manualError', `Optimize nahi ho paaya: ${e.message}`);
  } finally {
    optimizeBtn.textContent = original;
    optimizeBtn.disabled = false;
  }
}

async function loadBestTeamHistory() {
  const panel = el('g2HistoryPanel');
  panel.style.display = 'block';
  const box = el('g2HistoryContent');
  box.innerHTML = loadingRow('Analyzing historical data…');

  const team1 = el('g2Team1').value, team2 = el('g2Team2').value, venue = el('g2Venue').value;
  try {
    const data = await apiPost('/fantasy/best-team-history', {
      team1, team2, venue: venue || null,
      platform: 'DREAM11',
      must_include: splitCsv(el('g2MustInclude').value),
      must_exclude: splitCsv(el('g2MustExclude').value),
    });
    const xi = data.best_xi || data.team || [];
    const bullets = [];
    if (data.captain) bullets.push(`Suggested Captain: ${data.captain}${data.vice_captain ? ' · VC: ' + data.vice_captain : ''}`);
    if (Array.isArray(xi) && xi.length) {
      bullets.push(`Best XI (history-based): ${xi.map(p => (p.player || p.name || p)).join(', ')}`);
    }
    if (data.note) bullets.push(data.note);
    box.innerHTML = bullets.length
      ? bullets.map(txt => `<div class="pi-item"><span class="pi-ico">★</span><span>${esc(txt)}</span></div>`).join('')
      : emptyHint('No historical recommendation available for this matchup yet.');
  } catch (e) {
    box.innerHTML = errorRow(e.message);
  }
}

async function saveGeneratedTeam() {
  if (!state.currentUser) { openLoginModal(); return; }
  if (state.g2Saving) return;
  const teams = state.g2LastTeams;
  if (!teams || !teams.length) return;
  const team = teams[state.g2Cursor || 0];
  if (!team) return;
  const match = state.g2Match || {};
  const detailed = team.detailed || [];
  const signature = _g2TeamSignature(team);
  if (signature && state.g2SavedTeamSignatures.has(signature)) {
    showInlineError('g2Error', 'This team has already been saved. Choose the next unique team.');
    return;
  }
  const saveBtn = el('g2SaveBtn');
  const original = saveBtn ? saveBtn.textContent : '';
  state.g2Saving = true;
  if (saveBtn) { saveBtn.disabled = true; saveBtn.textContent = '⏳ Saving…'; }

  try {
    const result = await apiPost('/teams', {
      name: `${match.team1} vs ${match.team2} — ${new Date().toLocaleDateString()}`,
      match: `${match.team1} vs ${match.team2}`,
      venue: match.venue,
      contestType: match.contestType,
      captain: team.captain,
      viceCaptain: team.vice_captain,
      players: detailed,
      totalPoints: (team.team_summary || {}).total_exp_points || 0,
      team1: match.team1,
      team2: match.team2,
      session_key: state.g2SessionKey,
    });
    if (signature) state.g2SavedTeamSignatures.add(signature);

    const existing = teams.slice((state.g2Cursor || 0) + 1)
      .filter(candidate => !_g2TeamSignature(candidate) ||
        !state.g2SavedTeamSignatures.has(_g2TeamSignature(candidate)));
    const next = result && result.next_team && result.next_team.team;
    if (next && (!state.g2SavedTeamSignatures.has(_g2TeamSignature(next)))) {
      const nextSignature = _g2TeamSignature(next);
      const nextIdx = existing.findIndex(candidate => _g2TeamSignature(candidate) === nextSignature);
      state.g2LastTeams = [next, ...(nextIdx >= 0 ? existing.slice(nextIdx + 1) : existing)];
      state.g2Cursor = 0;
      selectG2Team(0);
      showInlineError('g2Error', '✅ Team saved — next unique team is ready. Check My Teams page for saved teams.');
    } else {
      try {
        await refreshG2QueueAfterSave(team);
        showInlineError(
          'g2Error',
          state.g2LastTeams && state.g2LastTeams.length
            ? '✅ Team saved — queue refreshed and the next unique team is ready.'
            : '✅ Team saved — no more unique teams are available in this queue.',
        );
      } catch (refreshError) {
        showInlineError(
          'g2Error',
          `✅ Team saved, but the next team could not be refreshed: ${refreshError.message}`,
        );
      }
    }
    el('g2Error').className = 'inline-success';
    setTimeout(() => { el('g2Error').className = 'inline-error'; hideInlineError('g2Error'); }, 4500);
  } catch (e) {
    el('g2Error').className = 'inline-error';
    showInlineError('g2Error', `Could not save team: ${e.message}`);
  } finally {
    state.g2Saving = false;
    if (saveBtn) {
      saveBtn.textContent = original;
      saveBtn.disabled = !(state.g2LastTeams && state.g2LastTeams.length);
    }
  }
}

function _g2TeamSignature(team) {
  const names = (team && (team.players || team.detailed) || [])
    .map(player => typeof player === 'string' ? player : (player.player || player.name || ''))
    .filter(Boolean)
    .map(name => String(name).trim().toLowerCase())
    .sort();
  return names.length ? names.join('|') : '';
}

async function refreshG2QueueAfterSave(savedTeam) {
  const payload = state.g2GenerationPayload;
  if (!payload) {
    state.g2LastTeams = [];
    return;
  }
  const data = await apiPost('/fantasy/team/multiple', payload);
  const teams = (data.teams || []).filter(candidate => {
    const signature = _g2TeamSignature(candidate);
    return signature && !state.g2SavedTeamSignatures.has(signature)
      && signature !== _g2TeamSignature(savedTeam);
  });
  state.g2SessionKey = data.session_key || state.g2SessionKey;
  state.g2LastTeams = teams;
  state.g2Cursor = 0;
  if (teams.length) selectG2Team(0);
}

async function saveManualGeneratedTeam() {
  if (!state.currentUser) { openLoginModal(); return; }
  const teams = state.manualLastTeams;
  if (!teams || !teams.length) return;
  const team = teams[state.manualCursor || 0];
  const team1Name = el('manualTeam1Name') ? el('manualTeam1Name').value.trim() : 'Team 1';
  const team2Name = el('manualTeam2Name') ? el('manualTeam2Name').value.trim() : 'Team 2';
  const venue = el('manualVenue') ? el('manualVenue').value.trim() : '';
  const contestType = el('manualContest') ? el('manualContest').value : 'grand_league';
  const detailed = team.detailed || [];

  const saveBtn = el('manualSaveBtn');
  const original = saveBtn ? saveBtn.textContent : '';
  if (saveBtn) { saveBtn.textContent = '⏳ Saving…'; saveBtn.disabled = true; }

  try {
    await apiPost('/teams', {
      name: `${team1Name} vs ${team2Name} (Manual) — ${new Date().toLocaleDateString()}`,
      match: `${team1Name} vs ${team2Name}`,
      venue: venue,
      contestType: contestType,
      captain: team.captain,
      viceCaptain: team.vice_captain,
      players: detailed,
      totalPoints: (team.team_summary || {}).total_exp_points || 0,
      team1: team1Name,
      team2: team2Name,
    });
    showInlineError('manualError', '');
    hideInlineError('manualError');
    el('manualError').className = 'inline-success';
    showInlineError('manualError', '✅ Manual team saved — check My Teams page.');
    setTimeout(() => { el('manualError').className = 'inline-error'; hideInlineError('manualError'); }, 4000);
  } catch (e) {
    el('manualError').className = 'inline-error';
    showInlineError('manualError', `Could not save team: ${e.message}`);
  } finally {
    if (saveBtn) { saveBtn.textContent = original; saveBtn.disabled = false; }
  }
}

/* ================================================================
   PAGE 3: LIVE MATCHES
================================================================= */
// Global state for Live Replay Engine
const liveReplayState = {
  matchId: null,
  totalBalls: 0,
  currentBall: 0,
  stateData: null,
  fantasyData: null,
  isPlaying: false,
  playTimer: null,
};

function setupLivePage() {
  const btn = el('liveLoadBtn');
  if (btn) btn.addEventListener('click', loadLiveMatches);
  const providerRefreshBtn = el('liveProviderRefreshBtn');
  if (providerRefreshBtn) providerRefreshBtn.addEventListener('click', refreshProviderLiveMatches);
  refreshProviderLiveMatches();
  setInterval(() => {
    if (currentPage === 'live') refreshProviderLiveMatches();
  }, 15000);

  // Replay mode toggle (browse vs replay)
  const modeTabs = el('liveModeTabs');
  if (modeTabs) {
    modeTabs.querySelectorAll('.tt-tab').forEach(tab => {
      tab.addEventListener('click', () => {
        modeTabs.querySelectorAll('.tt-tab').forEach(t => t.classList.remove('active'));
        tab.classList.add('active');
        const isReplay = tab.dataset.mode === 'replay';
        el('liveBrowseMode').style.display = isReplay ? 'none' : 'block';
        el('liveReplayMode').style.display = isReplay ? 'block' : 'none';
      });
    });
  }

  // Live Replay: Load Candidates
  const candidatesBtn = el('liveCandidatesBtn');
  if (candidatesBtn) candidatesBtn.addEventListener('click', loadLiveCandidates);

  // Live Replay: Slider
  const replaySlider = el('liveReplaySlider');
  if (replaySlider) {
    replaySlider.addEventListener('input', (e) => {
      const ball = parseInt(e.target.value, 10);
      liveReplayState.currentBall = ball;
      if (liveReplayState.matchId) {
        loadReplayStateAtBall(liveReplayState.matchId, ball);
        loadReplayFantasyAtBall(liveReplayState.matchId, ball);
      }
    });
  }

  // Wagon Wheel
  const wagonBtn = el('liveWagonBtn');
  if (wagonBtn) wagonBtn.addEventListener('click', loadWagonWheel);

  // Bowler Economy Trend
  const ecoBtn = el('liveEcoBtn');
  if (ecoBtn) ecoBtn.addEventListener('click', loadBowlerEconomyTrend);
}

async function refreshProviderLiveMatches() {
  if (state.liveProviderPollInFlight) return;
  state.liveProviderPollInFlight = true;
  try {
    const [status, data] = await Promise.all([
      apiGet('/live/provider/status'),
      apiGet('/live/provider/matches?limit=30'),
    ]);
    state.liveProviderMatches = data.matches || [];
    setText(
      'liveProviderState',
      status.configured
        ? `${safe(status.provider, 'Provider')} · ${state.liveProviderMatches.length} matches · Auto-refresh 15s`
        : 'Feed not configured',
    );
    renderProviderLiveMatches();
  } catch (e) {
    setText('liveProviderState', 'Feed unavailable');
    const list = el('liveProviderMatches');
    if (list) list.innerHTML = errorRow(`Could not load live feed: ${e.message}`);
  } finally {
    state.liveProviderPollInFlight = false;
  }
}

function renderProviderLiveMatches() {
  const list = el('liveProviderMatches');
  if (!list) return;
  const matches = state.liveProviderMatches || [];
  if (!matches.length) {
    list.innerHTML = emptyHint(
      'No provider updates received yet. Configure LIVE_FEED_INGEST_TOKEN and connect a licensed provider adapter.',
    );
    el('liveProviderDetails').innerHTML = emptyHint('Waiting for live match updates.');
    renderSelectedLiveTeamPoints(null);
    return;
  }
  if (!matches.some(match => match.match_id === state.liveProviderMatchId)) {
    state.liveProviderMatchId = matches[0].match_id;
  }
  list.innerHTML = matches.map(match => `
    <button type="button" class="data-row ${match.match_id === state.liveProviderMatchId ? 'selected' : ''}"
      data-live-match-id="${esc(match.match_id)}" style="width:100%;text-align:left">
      <span class="dr-main">
        <span class="dr-title">${esc(match.team1)} vs ${esc(match.team2)}</span>
        <span class="dr-sub">${esc(safe(match.venue, 'Venue not set'))} · ${esc(match.match_type || '')} · Updated ${fmtDate(match.updated_at)}</span>
      </span>
      <span class="dr-value">${esc(match.score || match.status || '—')}</span>
    </button>`).join('');
  list.querySelectorAll('[data-live-match-id]').forEach(row => {
    row.addEventListener('click', () => {
      state.liveProviderMatchId = row.dataset.liveMatchId;
      renderProviderLiveMatches();
    });
  });
  const selected = matches.find(match => match.match_id === state.liveProviderMatchId);
  renderProviderLiveDetails(selected);
}

function renderProviderLiveDetails(match) {
  const box = el('liveProviderDetails');
  if (!box || !match) return;
  const confirmedXI = (match.playing_xi || []).filter(player => player.is_confirmed);
  const xiByTeam = [match.team1, match.team2].map(team => {
    const players = confirmedXI.filter(player =>
      player.team && player.team.toLowerCase() === team.toLowerCase());
    return `<div class="pi-item"><b>${esc(team)} XI:</b> ${players.length
      ? players.map(player => esc(player.name)).join(', ')
      : 'Not confirmed'}</div>`;
  }).join('');
  const unassignedXI = confirmedXI.filter(player => !player.team);
  const incidents = [...(match.injuries || []).map(item => ({ ...item, type: 'Injury' })),
    ...(match.replacements || []).map(item => ({ ...item, type: 'Replacement' }))];
  const balls = (match.balls || []).slice(-8).reverse();
  const leaderboard = (match.player_points || []).slice(0, 8);
  box.innerHTML = `
    <div class="card-title">${esc(match.team1)} vs ${esc(match.team2)} · ${esc(match.status)}</div>
    <div class="pi-item"><b>Score:</b> ${esc(match.score || 'Awaiting score')} · <b>Toss:</b> ${esc(match.toss_result || 'Awaiting toss')}</div>
    ${xiByTeam}
    ${unassignedXI.length ? `<div class="pi-item"><b>Confirmed XI (team unspecified):</b> ${unassignedXI.map(player => esc(player.name)).join(', ')}</div>` : ''}
    <div class="pi-item"><b>Injuries / replacements:</b> ${incidents.length
      ? incidents.map(item => `${esc(item.type)} — ${esc(item.player)}${item.replacement ? ` → ${esc(item.replacement)}` : ''}${item.details ? ` (${esc(item.details)})` : ''}`).join(' · ')
      : 'No updates reported'}</div>
    <div class="pi-item"><b>Recent balls:</b> ${balls.length
      ? balls.map(ball => `${esc(ball.over)}.${esc(ball.ball)} ${esc(ball.text || `${ball.runs} runs${ball.wicket ? ', wicket' : ''}`)}`).join(' · ')
      : 'No ball-by-ball updates yet'}</div>
    <div class="pi-item"><b>Live player points:</b> ${leaderboard.length
      ? leaderboard.map(player => `${esc(player.name)} ${fmtNum(player.points, 1)}`).join(' · ')
      : 'Waiting for player statistics'}</div>
    <div class="card-sub">Last update: ${esc(match.updated_at || 'unknown')} · ${match.status === 'live' || match.status === 'innings_break' || match.status === 'completed' ? 'Live points recalculate automatically; this feed will not change your XI.' : 'Pre-match; XI remains editable.'}</div>`;
  renderSelectedLiveTeamPoints(match);
}

function renderSelectedLiveTeamPoints(match) {
  const box = el('liveTeamLivePoints');
  if (!box) return;
  const currentMatch = state.g2Match || {};
  const teamsMatch = match && currentMatch.team1 && currentMatch.team2
    && [currentMatch.team1.toLowerCase(), currentMatch.team2.toLowerCase()].sort()
      .join('|') === [match.team1.toLowerCase(), match.team2.toLowerCase()].sort().join('|');
  const team = state.g2LastTeams && state.g2LastTeams[state.g2Cursor || 0];
  if (!teamsMatch || !team) {
    box.innerHTML = emptyHint('Generate/select a team for this matchup to see its automatically recalculated live points.');
    return;
  }
  const pointMap = new Map((match.player_points || []).map(player =>
    [player.name.trim().toLowerCase(), Number(player.points) || 0]));
  const playerRows = (team.detailed || []).map(player => {
    const name = String(player.player || player.name || '');
    const base = pointMap.get(name.trim().toLowerCase()) || 0;
    const multiplier = name === team.captain ? 2 : name === team.vice_captain ? 1.5 : 1;
    return { name, points: base * multiplier, multiplier };
  });
  const total = playerRows.reduce((sum, player) => sum + player.points, 0);
  box.innerHTML = `
    <div class="card-title">Selected XI · Live recalculation</div>
    <div class="pi-item"><b>${fmtNum(total, 1)} points</b> · C 2× / VC 1.5×</div>
    <div class="card-sub">XI stays locked after match start. Points refresh with the live provider feed.</div>
    ${playerRows.map(player => `<div class="fl-row"><span class="fl-name">${esc(player.name)}${player.multiplier > 1 ? ` · ${player.multiplier}×` : ''}</span><span class="dr-value">${fmtNum(player.points, 1)} pts</span></div>`).join('')}`;
}

async function loadLiveCandidates() {
  const list = el('liveCandidatesList');
  list.innerHTML = loadingRow('Loading replay-eligible matches…');
  try {
    const data = await apiGet('/live/candidates?limit=30');
    const matches = data.matches || [];
    if (!matches.length) {
      list.innerHTML = emptyHint('No matches with complete ball-by-ball data found for replay.');
      return;
    }
    list.innerHTML = matches.map(m => `
      <div class="data-row" data-match-id="${esc(m.match_id)}">
        <div class="dr-main">
          <div class="dr-title">${esc(m.team1)} vs ${esc(m.team2)}</div>
          <div class="dr-sub">${esc(safe(m.venue))} · ${fmtDate(m.date)} · ${esc(safe(m.match_type, ''))} · ${safe(m.total_balls, 0)} balls</div>
        </div>
        <div class="dr-value">▶ Replay</div>
      </div>`).join('');
    list.querySelectorAll('.data-row').forEach(row => {
      row.addEventListener('click', () => {
        list.querySelectorAll('.data-row').forEach(r => r.classList.remove('selected'));
        row.classList.add('selected');
        startLiveReplay(row.dataset.matchId);
      });
    });
  } catch (e) {
    list.innerHTML = errorRow(e.message);
  }
}

async function startLiveReplay(matchId) {
  liveReplayState.matchId = matchId;
  el('liveReplayPanel').style.display = 'block';
  setText('liveReplayTitle', `Replay — ${matchId}`);
  el('liveReplayState').innerHTML = loadingRow('Loading match state…');
  el('liveReplayFantasy').innerHTML = loadingRow('Loading fantasy data…');

  try {
    // Load full state to get total ball count
    const fullState = await apiGet(`/live/${encodeURIComponent(matchId)}/state`);
    const totalBalls = (fullState && fullState.total_balls) || (fullState && fullState.innings && fullState.innings.reduce ? 
      fullState.innings.reduce((sum, inn) => sum + (inn.balls || 0), 0) : 0);
    liveReplayState.totalBalls = totalBalls;
    liveReplayState.currentBall = 0;

    const slider = el('liveReplaySlider');
    slider.max = Math.max(totalBalls - 1, 0);
    slider.value = 0;
    setText('liveReplayBallLabel', `Ball 0 / ${totalBalls}`);

    // Load ball 0 state
    await loadReplayStateAtBall(matchId, 0);
    await loadReplayFantasyAtBall(matchId, 0);
  } catch (e) {
    el('liveReplayState').innerHTML = errorRow(e.message);
    el('liveReplayFantasy').innerHTML = errorRow('Could not load replay data.');
  }
}

async function loadReplayStateAtBall(matchId, ballIndex) {
  const box = el('liveReplayState');
  try {
    const data = await apiGet(`/live/${encodeURIComponent(matchId)}/state?ball_index=${ballIndex}`);
    liveReplayState.stateData = data;
    const inns = data.innings || data.scorecard || [];
    setText('liveReplayBallLabel', `Ball ${ballIndex} / ${liveReplayState.totalBalls}`);

    if (Array.isArray(inns) && inns.length) {
      box.innerHTML = inns.map(inn => `
        <div class="data-row" style="cursor:default">
          <div class="dr-main">
            <div class="dr-title">${esc(safe(inn.batting_team, 'Innings'))}</div>
            <div class="dr-sub">${esc(safe(inn.summary, ''))}</div>
          </div>
          <div class="dr-value">${safe(inn.total_runs, '—')}/${safe(inn.wickets, '—')} (${safe(inn.overs, '0')} ov)</div>
        </div>`).join('');
    } else {
      box.innerHTML = emptyHint('Match state not available at this ball.');
    }
  } catch (e) {
    box.innerHTML = errorRow(e.message);
  }
}

async function loadReplayFantasyAtBall(matchId, ballIndex) {
  const box = el('liveReplayFantasy');
  try {
    const data = await apiGet(`/live/${encodeURIComponent(matchId)}/fantasy?ball_index=${ballIndex}`);
    liveReplayState.fantasyData = data;
    const players = data.players || data.top_performers || data.fantasy_points || [];
    if (Array.isArray(players) && players.length) {
      box.innerHTML = players.slice(0, 11).map(p => `
        <div class="fl-row">
          <div class="fl-name">${esc(p.player_name || p.name || 'Player')}</div>
          <div class="dr-value" style="font-size:11px">${fmtNum(p.fantasy_points || p.points || p.total, 1)} pts</div>
        </div>`).join('');
    } else {
      box.innerHTML = emptyHint('No fantasy points data at this ball.');
    }
  } catch (e) {
    box.innerHTML = errorRow(e.message);
  }
}

async function loadWagonWheel() {
  const player = el('liveWagonPlayer').value.trim();
  const resultBox = el('liveWagonEcoResult');
  if (!player) { resultBox.innerHTML = emptyHint('Enter a batsman name first.'); return; }

  // Find which match is currently selected
  const selected = el('liveMatchList') ? el('liveMatchList').querySelector('.data-row.selected') : null;
  const matchId = selected ? selected.dataset.matchId : (liveReplayState.matchId || '');
  if (!matchId) { resultBox.innerHTML = emptyHint('Select a match first (from Browse or Replay).'); return; }

  resultBox.innerHTML = loadingRow(`Loading wagon wheel for ${player}…`);
  try {
    const data = await apiGet(`/ballbyball/${encodeURIComponent(matchId)}/wagon-wheel?player_name=${encodeURIComponent(player)}`);
    const overs = data.overs || data.results || [];
    if (!Array.isArray(overs) || !overs.length) {
      resultBox.innerHTML = emptyHint(`No wagon wheel data for ${player} in this match.`);
      return;
    }
    resultBox.innerHTML = `<div class="card-title" style="font-size:13px;margin-bottom:8px">${esc(player)} — Wagon Wheel (${matchId})</div>
      <table class="stat-table"><thead><tr><th>Over</th><th>Runs</th><th>4s</th><th>6s</th><th>Balls</th><th>Wkts</th></tr></thead><tbody>${
        overs.map(o => `<tr><td class="num">${safe(o.over_num || o.over, '—')}</td><td class="num">${safe(o.runs, 0)}</td><td class="num">${safe(o.fours || o.four, 0)}</td><td class="num">${safe(o.sixes || o.six, 0)}</td><td class="num">${safe(o.balls, 0)}</td><td class="num">${safe(o.wickets || o.wkt, 0)}</td></tr>`).join('')
      }</tbody></table>`;
  } catch (e) {
    resultBox.innerHTML = errorRow(e.message);
  }
}

async function loadBowlerEconomyTrend() {
  const bowler = el('liveEcoBowler').value.trim();
  const resultBox = el('liveWagonEcoResult');
  if (!bowler) { resultBox.innerHTML = emptyHint('Enter a bowler name first.'); return; }

  resultBox.innerHTML = loadingRow(`Loading economy trend for ${bowler}…`);
  try {
    const data = await apiGet(`/ballbyball/bowler/${encodeURIComponent(bowler)}/economy?last_n=10`);
    const matches = data.matches || data.trend || data.results || [];
    if (!Array.isArray(matches) || !matches.length) {
      resultBox.innerHTML = emptyHint(`No economy trend data for ${bowler}.`);
      return;
    }
    resultBox.innerHTML = `<div class="card-title" style="font-size:13px;margin-bottom:8px">${esc(bowler)} — Economy Trend (Last ${matches.length})</div>
      <table class="stat-table"><thead><tr><th>Date</th><th>Venue</th><th>Econ</th><th>Wkts</th></tr></thead><tbody>${
        matches.map(m => `<tr><td>${fmtDate(m.date)}</td><td>${esc(safe(m.venue, '—'))}</td><td class="num">${safe(m.economy, '—')}</td><td class="num">${safe(m.wickets, 0)}</td></tr>`).join('')
      }</tbody></table>
      <div class="card-sub" style="margin-top:8px">Avg Economy: <b>${fmtNum(data.avg_economy || data.average_economy, 2)}</b> · Total Wkts: <b>${data.total_wickets || 0}</b></div>`;
  } catch (e) {
    resultBox.innerHTML = errorRow(e.message);
  }
}

async function loadLiveMatches() {
  const list = el('liveMatchList');
  list.innerHTML = loadingRow('Loading matches…');
  el('liveMatchDetail').innerHTML = emptyHint('Select a match to view details.');
  el('liveScorecard').innerHTML = emptyHint('Select a match to view scorecard.');

  const team = el('liveTeamFilter').value;
  const venue = el('liveVenueFilter').value;
  const matchType = el('liveMatchTypeFilter').value;
  const season = el('liveSeasonFilter').value.trim();

  const params = new URLSearchParams();
  if (team) params.set('team', team);
  if (venue) params.set('venue', venue);
  if (matchType) params.set('match_type', matchType);
  if (season) params.set('season', season);
  params.set('limit', '25');

  try {
    const data = await apiGet(`/matches?${params.toString()}`);
    const matches = data.matches || [];
    setText('liveMatchCount', `${data.count !== undefined ? data.count : matches.length} found`);
    if (!matches.length) {
      list.innerHTML = emptyHint('No matches found for these filters.');
      return;
    }
    list.innerHTML = matches.map(m => `
      <div class="data-row" data-match-id="${esc(m.match_id)}">
        <div class="dr-main">
          <div class="dr-title">${esc(m.team1)} vs ${esc(m.team2)}</div>
          <div class="dr-sub">${esc(safe(m.venue))} · ${fmtDate(m.date)} · ${esc(safe(m.match_type, ''))}</div>
        </div>
        <div class="dr-value">${esc(safe(m.winner, 'TBD'))}</div>
      </div>`).join('');

    list.querySelectorAll('.data-row').forEach(row => {
      row.addEventListener('click', () => {
        list.querySelectorAll('.data-row').forEach(r => r.classList.remove('selected'));
        row.classList.add('selected');
        loadMatchDetail(row.dataset.matchId);
      });
    });
  } catch (e) {
    list.innerHTML = errorRow(e.message);
    setText('liveMatchCount', '—');
  }
}

async function loadMatchDetail(matchId) {
  const box = el('liveMatchDetail');
  const scoreBox = el('liveScorecard');
  box.innerHTML = loadingRow('Loading match…');
  scoreBox.innerHTML = loadingRow('Loading scorecard…');
  setText('liveMatchDetailTitle', `Match Detail — ${matchId}`);

  const [detailRes, scoreRes] = await Promise.allSettled([
    apiGet(`/matches/${encodeURIComponent(matchId)}`),
    apiGet(`/ballbyball/${encodeURIComponent(matchId)}/scorecard`),
  ]);

  if (detailRes.status === 'fulfilled') {
    const d = detailRes.value;
    const m = d.match || d;
    const stats = d.player_stats || d.players || [];
    let html = `
      <div class="pi-item"><span class="pi-ico">🏟</span><span>${esc(m.team1)} vs ${esc(m.team2)} at ${esc(safe(m.venue))} on ${fmtDate(m.date)}</span></div>
      <div class="pi-item"><span class="pi-ico">🏆</span><span>Winner: ${esc(safe(m.winner, 'TBD'))}${m.player_of_match ? ' · POTM: ' + esc(m.player_of_match) : ''}</span></div>
    `;
    if (stats.length) {
      html += `<table class="stat-table" style="margin-top:10px"><thead><tr><th>Player</th><th>Runs</th><th>Wkts</th><th>Fantasy Pts</th></tr></thead><tbody>` +
        stats.slice(0, 12).map(p => `<tr><td>${esc(p.player_name)}</td><td class="num">${safe(p.runs, 0)}</td><td class="num">${safe(p.wickets, 0)}</td><td class="num">${fmtNum(p.fantasy_points, 0)}</td></tr>`).join('') +
        `</tbody></table>`;
    }
    box.innerHTML = html;
  } else {
    box.innerHTML = errorRow(detailRes.reason.message);
  }

  if (scoreRes.status === 'fulfilled') {
    const sc = scoreRes.value;
    const innings = sc.innings || sc.scorecard || [];
    if (Array.isArray(innings) && innings.length) {
      scoreBox.innerHTML = innings.map(inn => `
        <div class="data-row" style="cursor:default">
          <div class="dr-main">
            <div class="dr-title">${esc(safe(inn.batting_team, 'Innings'))}</div>
            <div class="dr-sub">${esc(safe(inn.summary, ''))}</div>
          </div>
          <div class="dr-value">${safe(inn.total_runs, '—')}/${safe(inn.wickets, '—')}</div>
        </div>`).join('');
    } else {
      scoreBox.innerHTML = emptyHint('No ball-by-ball scorecard available for this match.');
    }
  } else {
    scoreBox.innerHTML = errorRow(scoreRes.reason.message);
  }
}

/* ================================================================
   PAGE 4: PLAYER STATS
================================================================= */
let playerSearchTimer = null;
function setupStatsPage() {
  el('statsSearchBtn').addEventListener('click', doPlayerSearch);
  el('statsSearchInput').addEventListener('keydown', e => { if (e.key === 'Enter') doPlayerSearch(); });
  el('statsSearchInput').addEventListener('input', () => {
    clearTimeout(playerSearchTimer);
    playerSearchTimer = setTimeout(doPlayerSearch, 250);
  });
  el('cmpBtn').addEventListener('click', doPlayerCompare);
}

async function doPlayerSearch() {
  const q = el('statsSearchInput').value.trim();
  const box = el('statsSearchResults');
  if (q.length < 2) { box.innerHTML = emptyHint('Type at least 2 characters.'); return; }
  box.innerHTML = loadingRow('Searching…');
  try {
    const data = await apiGet(`/players/search?q=${encodeURIComponent(q)}&limit=12`);
    const players = data.players || [];
    if (!players.length) { box.innerHTML = emptyHint('No players matched.'); return; }
    box.innerHTML = players.map(p => `
      <div class="data-row" data-player="${esc(p.player_name || p.name)}">
        <div class="dr-main">
          <div class="dr-title">${esc(p.player_name || p.name)}</div>
          <div class="dr-sub">${esc(safe(p.team, ''))} ${p.role ? '· ' + esc(p.role) : ''}</div>
        </div>
      </div>`).join('');
    box.querySelectorAll('.data-row').forEach(row => {
      row.addEventListener('click', () => loadPlayerPanel(row.dataset.player));
    });
  } catch (e) {
    box.innerHTML = errorRow(e.message);
  }
}

async function loadPlayerPanel(name) {
  const panel = el('statsPlayerPanel');
  panel.style.display = 'block';
  setText('statsPlayerTitle', name);
  el('statsCareer').innerHTML = loadingRow('Loading…');
  el('statsForm').innerHTML = loadingRow('Loading…');
  el('statsPhase').innerHTML = loadingRow('Loading…');
  el('ppMeterRow').innerHTML = '';
  el('statsAnalysisSignals').innerHTML = loadingRow('Building analysis signals…');
  el('statsIplRecord').innerHTML = loadingRow('Loading…');
  el('statsVenueRecord').innerHTML = loadingRow('Loading…');
  el('statsVsTeam').innerHTML = loadingRow('Loading…');
  el('statsVsBowler').innerHTML = loadingRow('Loading…');

  const [profileRes, phaseRes, milesRes] = await Promise.allSettled([
    apiGet(`/players/${encodeURIComponent(name)}/profile?last_n=8`),
    apiGet(`/players/${encodeURIComponent(name)}/phase?role=bat&last_n=20`),
    apiGet(`/players/${encodeURIComponent(name)}/milestones`),
  ]);

  let p = null;
  if (profileRes.status === 'fulfilled') {
    p = profileRes.value;
  } else {
    const msg = errorRow(profileRes.reason.message);
    el('statsCareer').innerHTML = msg;
    el('statsForm').innerHTML = msg;
    el('statsIplRecord').innerHTML = msg;
    el('statsVenueRecord').innerHTML = msg;
    el('statsVsTeam').innerHTML = msg;
    el('statsVsBowler').innerHTML = msg;
  }

  if (p) {
    renderCaptainRiskMeters(p);
    renderPlayerAnalysisSignals(p.analysis);
    renderCareerBlock('statsCareer', p.career, '🏏');
    renderCareerBlock('statsIplRecord', p.ipl_record, '🏆');
    renderRecentFormList(p.recent_form);
    renderPlayerStatsVenueRecord(p.venue_record);
    renderVsTeamRecord(p.vs_team_record);
    renderVsBowlerRecord(p.vs_bowler_record);
  }

  const phaseBullets = [];
  if (phaseRes.status === 'fulfilled') {
    const phases = phaseRes.value.phases || [];
    phases.forEach(ph => phaseBullets.push(`${esc(safe(ph.phase, 'Phase'))}: SR ${fmtNum(ph.strike_rate)} · ${safe(ph.runs, 0)} runs`));
  }
  if (milesRes.status === 'fulfilled') {
    const m = milesRes.value;
    if (m.top_scores && m.top_scores.length) phaseBullets.push(`Best score: ${m.top_scores[0].runs} runs vs a real opponent`);
    if (m.best_bowling && m.best_bowling.length) phaseBullets.push(`Best bowling: ${m.best_bowling[0].wickets}/${m.best_bowling[0].runs_conceded}`);
  }
  el('statsPhase').innerHTML = phaseBullets.length
    ? phaseBullets.map(txt => `<div class="pi-item"><span class="pi-ico">★</span><span>${txt}</span></div>`).join('')
    : emptyHint('No phase/milestone data available.');
}

function renderPlayerAnalysisSignals(analysis) {
  const box = el('statsAnalysisSignals');
  if (!analysis || !analysis.sample_size) {
    box.innerHTML = emptyHint('Not enough recent data for trend analysis.');
    return;
  }
  const trend = analysis.recent_trend || 'stable';
  const trendLabel = trend.charAt(0).toUpperCase() + trend.slice(1);
  const signals = [
    `Trend: ${trendLabel}`,
    `Fantasy average: ${fmtNum(analysis.avg_fantasy_points)} pts`,
    `Consistency: ${analysis.consistency_pct === null ? '—' : analysis.consistency_pct + '%'}`,
    `Volatility: ${fmtNum(analysis.volatility)} pts`,
  ];
  box.innerHTML = `<div class="pi-item"><span class="pi-ico">◈</span><span>${signals.map(esc).join(' · ')}</span></div>` +
    (analysis.signals || []).slice(0, 3).map(signal => `<div class="pi-item"><span class="pi-ico">✦</span><span>${esc(signal)}</span></div>`).join('');
}

function renderCaptainRiskMeters(p) {
  const box = el('ppMeterRow');
  const riskLevel = (p.risk_level || 'N/A').toLowerCase();
  const riskPct = p.risk_meter === null || p.risk_meter === undefined ? null : p.risk_meter;
  box.innerHTML = `
    <div class="pp-meter">
      <div class="pp-meter-label">Captain Pick %</div>
      <div class="pp-meter-value">${p.captain_pct === null || p.captain_pct === undefined ? '—' : p.captain_pct + '%'}</div>
      <div class="pp-meter-sub">Top scorer of the match, historically</div>
    </div>
    <div class="pp-meter">
      <div class="pp-meter-label">Vice-Captain Pick %</div>
      <div class="pp-meter-value">${p.vice_captain_pct === null || p.vice_captain_pct === undefined ? '—' : p.vice_captain_pct + '%'}</div>
      <div class="pp-meter-sub">2nd/3rd best scorer of the match</div>
    </div>
    <div class="pp-meter">
      <div class="pp-meter-label">Risk Meter</div>
      <div class="pp-meter-value">${riskPct === null ? '—' : (p.risk_level || '')}</div>
      <div class="pp-meter-track"><div class="pp-meter-fill ${riskLevel}" style="width:${riskPct === null ? 0 : riskPct}%"></div></div>
      <div class="pp-meter-sub">${p.sample_size ? `Based on last ${p.sample_size} matches` : 'Not enough data'}</div>
    </div>
  `;
}

function renderCareerBlock(targetId, c, icon) {
  const box = el(targetId);
  if (!c || c.error || !c.matches) { box.innerHTML = emptyHint('No data available.'); return; }
  box.innerHTML = `
    <div class="pi-item"><span class="pi-ico">${icon}</span><span>Runs: ${safe(c.total_runs, 0)} · Avg: ${fmtNum(c.batting_avg)} · SR: ${fmtNum(c.batting_sr)}</span></div>
    <div class="pi-item"><span class="pi-ico">🎯</span><span>Wickets: ${safe(c.total_wickets, 0)} · Economy: ${fmtNum(c.bowling_eco)}</span></div>
    <div class="pi-item"><span class="pi-ico">📅</span><span>Matches: ${safe(c.matches, 0)} · 50s: ${safe(c.fifties, 0)} · 100s: ${safe(c.hundreds, 0)}</span></div>
  `;
}

function renderRecentFormList(form) {
  const box = el('statsForm');
  const matches = (form && (form.matches_list || form.recent_matches || form.form)) || [];
  if (!Array.isArray(matches) || !matches.length) { box.innerHTML = emptyHint('No recent matches.'); return; }
  box.innerHTML = matches.map(m => `
    <div class="fl-row">
      <div class="fl-name">${fmtDate(m.date)}</div>
      <div class="dr-value" style="font-size:11px">${safe(m.runs, 0)}r / ${safe(m.wickets, 0)}w · ${fmtNum(m.fantasy_points, 0)} pts</div>
    </div>`).join('');
}

function renderPlayerStatsVenueRecord(venues) {
  const box = el('statsVenueRecord');
  if (!Array.isArray(venues) || !venues.length) { box.innerHTML = emptyHint('No venue record yet.'); return; }
  box.innerHTML = venues.map(v => `
    <div class="pp-row">
      <div>
        <div class="pp-row-name">${esc(safe(v.venue))}</div>
        <div class="pp-row-sub">${safe(v.matches, 0)} matches</div>
      </div>
      <div class="pp-row-stat">Avg ${fmtNum(v.batting_avg)} · SR ${fmtNum(v.batting_sr)}<br>${fmtNum(v.avg_fantasy_pts, 0)} pts/match</div>
    </div>`).join('');
}

function renderVsTeamRecord(teams) {
  const box = el('statsVsTeam');
  if (!Array.isArray(teams) || !teams.length) { box.innerHTML = emptyHint('No opponent record yet.'); return; }
  box.innerHTML = teams.map(t => `
    <div class="pp-row">
      <div>
        <div class="pp-row-name">vs ${esc(safe(t.opponent))}</div>
        <div class="pp-row-sub">${safe(t.matches, 0)} matches</div>
      </div>
      <div class="pp-row-stat">Avg ${fmtNum(t.batting_avg)} · SR ${fmtNum(t.batting_sr)}<br>${fmtNum(t.avg_fantasy_pts, 0)} pts/match</div>
    </div>`).join('');
}

function renderVsBowlerRecord(bowlers) {
  const box = el('statsVsBowler');
  if (!Array.isArray(bowlers) || !bowlers.length) { box.innerHTML = emptyHint('No bowler matchup data yet.'); return; }
  const badgeClass = v => v === 'Dominant' ? 'badge-green' : (v === 'Struggles' ? 'badge-red' : 'badge-gold');
  box.innerHTML = bowlers.map(b => `
    <div class="pp-row">
      <div>
        <div class="pp-row-name">${esc(safe(b.bowler))} <span class="badge-pill ${badgeClass(b.verdict)}">${esc(b.verdict)}</span></div>
        <div class="pp-row-sub">${safe(b.balls, 0)} balls faced</div>
      </div>
      <div class="pp-row-stat">${safe(b.runs, 0)} runs · SR ${fmtNum(b.strike_rate)}<br>Dismissed ${safe(b.dismissals, 0)}×</div>
    </div>`).join('');
}

async function doPlayerCompare() {
  const p1 = el('cmpP1').value.trim(), p2 = el('cmpP2').value.trim();
  const box = el('cmpResults');
  if (!p1 || !p2) { box.innerHTML = emptyHint('Enter both player names.'); return; }
  box.innerHTML = loadingRow('Comparing…');
  try {
    const data = await apiGet(`/players/compare?p1=${encodeURIComponent(p1)}&p2=${encodeURIComponent(p2)}&last_n=10`);
    const f1 = data.player1 || data.form1 || {};
    const f2 = data.player2 || data.form2 || {};
    box.innerHTML = `
      <div class="pi-item"><span class="pi-ico">🅰</span><span>${esc(p1)}: ${JSON.stringify(f1).length > 2 ? esc(summarizeForm(f1)) : 'no data'}</span></div>
      <div class="pi-item"><span class="pi-ico">🅱</span><span>${esc(p2)}: ${JSON.stringify(f2).length > 2 ? esc(summarizeForm(f2)) : 'no data'}</span></div>
    `;
  } catch (e) {
    box.innerHTML = errorRow(e.message);
  }
}
function summarizeForm(f) {
  if (Array.isArray(f)) {
    const runs = f.reduce((s, m) => s + (m.runs || 0), 0);
    const wkts = f.reduce((s, m) => s + (m.wickets || 0), 0);
    return `${runs} runs, ${wkts} wickets across ${f.length} recent matches`;
  }
  return `avg ${fmtNum(f.average)} · SR ${fmtNum(f.strike_rate)}`;
}

/* ================================================================
   PAGE 5: MATCH ANALYSIS
================================================================= */
function setupAnalysisPage() {
  const tabs = el('analysisTabs');
  tabs.querySelectorAll('.tt-tab').forEach(tab => {
    tab.addEventListener('click', () => {
      tabs.querySelectorAll('.tt-tab').forEach(t => t.classList.remove('active'));
      tab.classList.add('active');
      loadAnalysisTab(tab.dataset.tab);
    });
  });
}

async function loadAnalysisTab(tab) {
  const box = el('analysisContent');
  box.innerHTML = loadingRow('Loading…');
  try {
    if (tab === 'powerplay' || tab === 'death') {
      const path = tab === 'powerplay' ? '/analytics/powerplay' : '/analytics/death-overs';
      const [batRes, bowlRes] = await Promise.allSettled([
        apiGet(`${path}?role=bat&top_n=10`),
        apiGet(`${path}?role=bowl&top_n=10`),
      ]);
      const bat = batRes.status === 'fulfilled' ? (batRes.value.players || batRes.value.results || []) : [];
      const bowl = bowlRes.status === 'fulfilled' ? (bowlRes.value.players || bowlRes.value.results || []) : [];
      box.innerHTML = `
        <div class="grid-2">
          <div>
            <div class="pf-role-label" style="color:var(--text3);text-align:left;margin-bottom:8px">TOP BATTERS</div>
            ${statTableHtml(bat, ['player', 'runs', 'strike_rate'])}
          </div>
          <div>
            <div class="pf-role-label" style="color:var(--text3);text-align:left;margin-bottom:8px">TOP BOWLERS</div>
            ${statTableHtml(bowl, ['player', 'wickets', 'economy'])}
          </div>
        </div>`;
    } else if (tab === 'partnerships') {
      const data = await apiGet('/analytics/partnerships?top_n=15');
      const rows = data.partnerships || data.results || [];
      box.innerHTML = statTableHtml(rows, ['batsman1', 'batsman2', 'runs'], { batsman1: 'Batter 1', batsman2: 'Batter 2', runs: 'Runs' });
    } else if (tab === 'toss') {
      const data = await apiGet('/analytics/toss');
      const bullets = [];
      if (data.bat_first_win_pct !== undefined) bullets.push(`Overall: Bat first wins ${data.bat_first_win_pct}% · Field first wins ${data.field_first_win_pct}%`);
      if (data.total_matches) bullets.push(`Based on ${data.total_matches} matches analyzed.`);
      if (data.by_venue) bullets.push(`Venue-level breakdown available — filter from the Venue Analysis page.`);
    } else if (tab === 'accuracy') {
      box.innerHTML = loadingRow('Loading completed predictions and running historical backtest…');
      const [accuracyResult, backtestResult] = await Promise.allSettled([
        apiGet('/predict/accuracy?top_n=10'),
        apiGet('/backtest/report?num_matches=10'),
      ]);
      let html = '';
      if (accuracyResult.status === 'fulfilled') {
        html += renderLoggedPredictionAccuracy(accuracyResult.value);
      } else {
        html += errorRow(`Logged prediction metrics unavailable: ${accuracyResult.reason.message}`);
      }
      if (backtestResult.status === 'fulfilled') {
        html += renderBacktestReportHtml(backtestResult.value);
      } else {
        html += errorRow(`Historical backtest unavailable: ${backtestResult.reason.message}`);
      }
      box.innerHTML = html;
    } else if (tab === 'dashboard') {
      // Feature 5: Prediction Dashboard — accuracy metrics, model health, recent predictions
      // API requires team1, team2 — use default match context or state values
      const team1 = el('g2Team1') ? el('g2Team1').value : state.team1;
      const team2 = el('g2Team2') ? el('g2Team2').value : state.team2;
      const venue = el('g2Venue') ? el('g2Venue').value : state.venue;
      if (!team1 || !team2) {
        box.innerHTML = emptyHint('Set match context (teams) first to view the prediction dashboard.');
        return;
      }
      const tossQuery = state.tossWinner && state.tossDecision
        ? `&toss_winner=${encodeURIComponent(state.tossWinner)}&toss_decision=${encodeURIComponent(state.tossDecision)}`
        : '';
      const qs = `team1=${encodeURIComponent(team1)}&team2=${encodeURIComponent(team2)}${venue ? '&venue=' + encodeURIComponent(venue) : ''}${tossQuery}`;
      const data = await apiGet(`/predict/accuracy-dashboard?${qs}`);
      // API returns data under the 'data' key from _ok() wrapper — unwrap
      const inner = data.data || data;
      const predictions = inner.predictions || inner.players || inner.results || [];
      const recommendations = inner.recommendations || [];
      
      let html = '';
      
      if (inner.message) {
        html += `<div class="pi-item"><span class="pi-ico">📊</span><span>${mdLite(inner.message)}</span></div>`;
      }
      
      if (predictions.length) {
        html += `<div class="card-title" style="font-size:13px;margin:12px 0 8px">🎯 Player Predictions</div>
          <table class="stat-table"><thead><tr><th>Player</th><th>Role</th><th>Predicted Pts</th><th>Confidence</th><th>Ownership</th></tr></thead><tbody>
          ${predictions.slice(0, 15).map(r => `
            <tr>
              <td>${esc(r.player_name || r.player || r.name)}</td>
              <td>${esc(safe(r.role, '—'))}</td>
              <td class="num">${fmtNum(r.predicted_pts || r.predicted || r.points, 1)}</td>
              <td>${esc(safe(r.confidence, 'medium'))}</td>
              <td class="num">${safe(r.ownership_pct || r.ownership, '—')}%</td>
            </tr>`).join('')}
          </tbody></table>`;
      }
      
      if (recommendations.length) {
        html += `<div class="card-title" style="font-size:13px;margin:12px 0 8px">💡 Recommendations</div>`;
        recommendations.slice(0, 5).forEach(r => {
          html += `<div class="pi-item"><span class="pi-ico">✦</span><span>${esc(r.text || r.message || r)}</span></div>`;
        });
      }
      
      box.innerHTML = html || emptyHint('No prediction dashboard data available for this matchup.');
      
      
    } else if (tab === 'history') {
      // Feature 5: Prediction History — full prediction log viewer
      const data = await apiGet('/predict/history?limit=50');
      const logs = data.predictions || data.history || data.logs || [];
      
      if (!logs.length) {
        box.innerHTML = emptyHint('No prediction history logged yet — predictions are recorded as users generate teams.');
      } else {
        box.innerHTML = `
          <div class="card-title" style="font-size:13px;margin-bottom:8px">📜 Prediction Log (Last ${logs.length})</div>
          <div style="max-height:500px;overflow-y:auto">
            <table class="stat-table"><thead><tr><th>Time</th><th>Player</th><th>Venue</th><th>Predicted</th><th>Actual</th><th>Error</th><th>Status</th></tr></thead><tbody>
            ${logs.map(r => {
              const statusClass = r.actual_pts !== null && r.actual_pts !== undefined ? 'badge-green' : 'badge-gold';
              return `<tr>
                <td style="white-space:nowrap">${fmtDate(r.created_at || r.timestamp)}</td>
                <td>${esc(r.player_name)}</td>
                <td>${esc(safe(r.venue, '—'))}</td>
                <td class="num">${fmtNum(r.predicted_pts || r.predicted, 1)}</td>
                <td class="num">${r.actual_pts !== null && r.actual_pts !== undefined ? fmtNum(r.actual_pts, 1) : '—'}</td>
                <td class="num">${r.error_pts !== null && r.error_pts !== undefined ? fmtNum(r.error_pts, 1) : '—'}</td>
                <td><span class="badge-pill ${statusClass}">${r.actual_pts !== null && r.actual_pts !== undefined ? 'Completed' : 'Pending'}</span></td>
              </tr>`;
            }).join('')}
            </tbody></table>
          </div>`;
      }
    }
  } catch (e) {
    box.innerHTML = errorRow(e.message);
  }
}

function statTableHtml(rows, cols, labels = {}) {
  if (!rows || !rows.length) return emptyHint('No data available.');
  const head = cols.map(c => `<th>${esc(labels[c] || c.replace(/_/g, ' '))}</th>`).join('');
  const body = rows.slice(0, 15).map(r => `<tr>${cols.map(c => `<td${typeof r[c] === 'number' ? ' class="num"' : ''}>${esc(safe(r[c], typeof r[c] === 'number' ? fmtNum(r[c]) : '—'))}</td>`).join('')}</tr>`).join('');
  return `<table class="stat-table"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
}

/* ================================================================
   PAGE 6: VENUE ANALYSIS
================================================================= */
function setupVenuePage() {
  renderVenueList();
}

function renderVenueList() {
  const box = el('venueListBox');
  if (!state.venues.length) { box.innerHTML = emptyHint('No venues loaded yet.'); return; }
  setText('venueListCount', `${state.venues.length} venues`);
  box.innerHTML = state.venues.map(v => `
    <div class="data-row" data-venue="${esc(v.name)}">
      <div class="dr-main">
        <div class="dr-title">${esc(v.name)}</div>
        <div class="dr-sub">${esc(safe(v.city, ''))}</div>
      </div>
      <div class="dr-value">${esc(safe(v.pitch_type, ''))}</div>
    </div>`).join('');
  box.querySelectorAll('.data-row').forEach(row => {
    row.addEventListener('click', () => {
      box.querySelectorAll('.data-row').forEach(r => r.classList.remove('selected'));
      row.classList.add('selected');
      loadVenueDetail(row.dataset.venue);
    });
  });
}

async function loadVenueDetail(name) {
  setText('venueDetailTitle', `Venue Report — ${name}`);
  ['vp_vMatches', 'vp_vTossWin', 'vp_vInn1', 'vp_vInn2', 'vp_vSpin', 'vp_vPace'].forEach(id => setText(id, '…'));
  setText('vp_venueSupportTag', 'Loading…');
  el('vp_pitchReport').innerHTML = loadingRow('Loading pitch report…');

  const [statsRes, pitchRes] = await Promise.allSettled([
    apiGet(`/analysis/venue/${encodeURIComponent(name)}?top_n=5`),
    apiGet(`/pitch/${encodeURIComponent(name)}`),
  ]);

  if (statsRes.status === 'fulfilled') {
    const vstats = statsRes.value;
    if (vstats && vstats.matches) {
      setText('vp_vMatches', vstats.matches);
      setText('vp_vTossWin', pct(vstats.toss_win_pct));
      const inn1 = vstats.innings && vstats.innings['1'];
      const inn2 = vstats.innings && vstats.innings['2'];
      setText('vp_vInn1', inn1 ? fmtNum(inn1.avg_score, 0) : '—');
      setText('vp_vInn2', inn2 ? fmtNum(inn2.avg_score, 0) : '—');
      setText('vp_vSpin', pct(vstats.spin_wickets_pct));
      setText('vp_vPace', pct(vstats.pace_wickets_pct));
      const lean = vstats.spin_wickets_pct > vstats.pace_wickets_pct ? 'Spinners' : 'Pacers';
      const decision = vstats.decision_support || {};
      setText('vp_venueSupportTag', `${decision.surface_bias || 'Balanced'} · ${decision.toss_strategy || 'Toss ke baad decide karo'} · Favours ${lean}`);
      const leaders = vstats.leaders || {};
      const topBatters = leaders.batting || [];
      const topBowlers = leaders.bowling || [];
      el('vp_leaders').innerHTML = `
        <div>
          <div class="pf-role-label" style="color:var(--text3);text-align:left;margin-bottom:8px">TOP BATTERS AT VENUE</div>
          ${topBatters.length ? statTableHtml(topBatters, ['player', 'runs', 'average', 'strike_rate'], { player: 'Player', runs: 'Runs', average: 'Avg', strike_rate: 'SR' }) : emptyHint('No batter sample.')}
        </div>
        <div>
          <div class="pf-role-label" style="color:var(--text3);text-align:left;margin-bottom:8px">TOP BOWLERS AT VENUE</div>
          ${topBowlers.length ? statTableHtml(topBowlers, ['player', 'wickets', 'economy', 'average'], { player: 'Player', wickets: 'Wkts', economy: 'Econ', average: 'Avg' }) : emptyHint('No bowler sample.')}
        </div>`;
    } else {
      ['vp_vMatches', 'vp_vTossWin', 'vp_vInn1', 'vp_vInn2', 'vp_vSpin', 'vp_vPace'].forEach(id => setText(id, '—'));
      setText('vp_venueSupportTag', 'Not enough historical data for this venue.');
    }
  } else {
    setText('vp_venueSupportTag', statsRes.reason.message);
    el('vp_leaders').innerHTML = '';
  }

  if (pitchRes.status === 'fulfilled') {
    const pitch = pitchRes.value;
    const bullets = [];
    if (pitch.classification) bullets.push(`Pitch type: ${pitch.classification.pitch_type}`);
    if (pitch.pitch_summary) bullets.push(pitch.pitch_summary);
    if (pitch.dew_factor) bullets.push(`Dew: ${pitch.dew_factor.dew_label}`);
    el('vp_pitchReport').innerHTML = bullets.length ? bullets.map(t => `<div class="pi-item"><span class="pi-ico">🌦</span><span>${esc(t)}</span></div>`).join('') : emptyHint('No pitch report available.');
  } else {
    el('vp_pitchReport').innerHTML = errorRow(pitchRes.reason.message);
  }
}

/* ================================================================
   PAGE: AI INSIGHTS
================================================================= */
function setupInsightsPage() {
  const t1 = el('insTeam1'), t2 = el('insTeam2'), v = el('insVenue');
  const tabs = el('insightsTabs');

  const reload = () => {
    const active = tabs.querySelector('.tt-tab.active');
    loadInsightsTab(active ? active.dataset.tab : 'differential');
  };

  if (t1) t1.addEventListener('change', reload);
  if (t2) t2.addEventListener('change', reload);
  if (v) v.addEventListener('change', reload);

  tabs.querySelectorAll('.tt-tab').forEach(tab => {
    tab.addEventListener('click', () => {
      tabs.querySelectorAll('.tt-tab').forEach(t => t.classList.remove('active'));
      tab.classList.add('active');
      loadInsightsTab(tab.dataset.tab);
    });
  });

  const playerBtn = el('insPlayerBtn');
  if (playerBtn) playerBtn.addEventListener('click', loadPlayerExplanation);
  const playerInput = el('insPlayerInput');
  if (playerInput) playerInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') loadPlayerExplanation(); });

  const fpBtn = el('fpCalcBtn');
  if (fpBtn) fpBtn.addEventListener('click', calcFantasyPoints);
}

function insightsContext() {
  return {
    team1: el('insTeam1') ? el('insTeam1').value : state.team1,
    team2: el('insTeam2') ? el('insTeam2').value : state.team2,
    venue: el('insVenue') ? el('insVenue').value : '',
  };
}

async function loadInsightsTab(tab) {
  const box = el('insightsContent');
  const { team1, team2, venue } = insightsContext();
  if (!team1 || !team2) { box.innerHTML = emptyHint('Set match context above, then choose a tool.'); return; }

  box.innerHTML = loadingRow('Loading…');
  const vq = venue ? `&venue=${encodeURIComponent(venue)}` : '';

  try {
    if (tab === 'differential') {
      const data = await apiGet(`/fantasy/differential-picks?team1=${encodeURIComponent(team1)}&team2=${encodeURIComponent(team2)}${vq}&limit=8`);
      box.innerHTML = renderInsightsMessageList(data, data.differentials, p => `${p.player} — ~${safe(p.ownership_pct)}% owned, ${fmtNum(p.predicted_pts, 1)} pts`);
    } else if (tab === 'avoid') {
      const data = await apiGet(`/fantasy/players-to-avoid?team1=${encodeURIComponent(team1)}&team2=${encodeURIComponent(team2)}${vq}&limit=8`);
      box.innerHTML = renderInsightsMessageList(data, data.avoid, p => `${p.player} — ${(p.reasons || []).join(', ')}`);
    } else if (tab === 'captain-ai') {
      const data = await apiGet(`/fantasy/captain-suggestions-ai?team1=${encodeURIComponent(team1)}&team2=${encodeURIComponent(team2)}${vq}&top_n=5`);
      box.innerHTML = renderInsightsMessageList(data, data.shortlist, p => `${p.player} — ${fmtNum(p.predicted_pts, 1)} pts (${safe(p.confidence)} confidence)`);
    } else if (tab === 'budget') {
      const data = await apiGet(`/fantasy/budget-optimize?team1=${encodeURIComponent(team1)}&team2=${encodeURIComponent(team2)}${vq}&budget=85`);
      const picks = data.result && data.result.team ? data.result.team : [];
      box.innerHTML = renderInsightsMessageList(data, picks, p => `${p.player || p.name} — ${fmtNum(p.predicted_pts || p.points, 1)} pts`);
    } else if (tab === 'playing-xi') {
      const data = await apiGet(`/fantasy/playing-xi?team=${encodeURIComponent(team1)}&opponent=${encodeURIComponent(team2)}&last_n=5`);
      box.innerHTML = renderInsightsMessageList(data, data.predicted_xi, p => `${p.player} — ${p.playing_probability_pct}% (${p.appearances}/${p.of_last_n} recent matches)`);
    } else if (tab === 'alerts') {
      const data = await apiGet(`/fantasy/smart-alerts?team1=${encodeURIComponent(team1)}&team2=${encodeURIComponent(team2)}`);
      box.innerHTML = renderInsightsMessageList(data, data.alerts, a => a.message, false);
    } else if (tab === 'live-assist') {
      const data = await apiGet(`/live/assistant?team1=${encodeURIComponent(team1)}&team2=${encodeURIComponent(team2)}`);
      box.innerHTML = renderInsightsMessageList(data, data.top_performers, p => `${p.name} — ${p.points} pts`);
    } else if (tab === 'weather') {
      if (!venue) { box.innerHTML = emptyHint('Pick a venue above to see the weather report.'); return; }
      const data = await apiGet(`/venues/${encodeURIComponent(venue)}/weather`);
      box.innerHTML = renderInsightsMessageList(data, null);
    } else if (tab === 'pitch-ai') {
      if (!venue) { box.innerHTML = emptyHint('Pick a venue above to see the AI pitch report.'); return; }
      const data = await apiGet(`/venues/${encodeURIComponent(venue)}/ai-pitch-report`);
      box.innerHTML = renderInsightsMessageList(data, null);
    }
  } catch (e) {
    box.innerHTML = errorRow(e.message);
  }
}

// Generic renderer: every AI-feature endpoint returns a friendly `message`
// string plus (usually) a list of detail objects — render both consistently.
function renderInsightsMessageList(data, items, lineFn, showList = true) {
  if (data.error && !data.message) return errorRow(data.error);
  let html = `<div class="pi-item"><span class="pi-ico">🤖</span><span>${mdLite(data.message || 'No insight available.')}</span></div>`;
  if (showList && items && items.length) {
    html += '<div class="data-list" style="margin-top:10px">' + items.map(it => `
      <div class="data-row" style="cursor:default">
        <div class="dr-main"><div class="dr-title">${esc(lineFn(it))}</div></div>
      </div>`).join('') + '</div>';
  }
  return html;
}

async function loadPlayerExplanation() {
  const name = el('insPlayerInput').value.trim();
  const box = el('insPlayerResult');
  if (!name) { showInlineError('insPlayerResult', 'Player naam daalo pehle.'); return; }
  const { team1, team2, venue } = insightsContext();
  box.innerHTML = loadingRow('Loading Player Intelligence Card…');
  try {
    const q = new URLSearchParams({ player_name: name });
    if (team1) q.set('team', team1);
    if (team2) q.set('opponent', team2);
    if (venue) q.set('venue', venue);
    const data = await apiGet(`/players/${encodeURIComponent(name)}/intelligence-card?${q.toString()}`);
    if (data.error) { box.innerHTML = errorRow(data.message || 'Explanation not available.'); return; }
    box.innerHTML = renderPlayerIntelligenceCardHtml(data);
  } catch (e) {
    box.innerHTML = errorRow(e.message);
  }
}

function renderPlayerIntelligenceCardHtml(data) {
  if (!data) return '<div class="inline-error">Player intelligence unavailable.</div>';

  const pName = safe(data.player_name, 'Player');
  const role = safe(data.role, 'BAT');
  const team = safe(data.team, 'Team');
  const opp = safe(data.opponent, 'Opponent');
  const rating = data.fantasy_rating || 85;
  const risk = safe(data.risk, 'Low');
  const scores = data.scores || {};
  const why = safe(data.why_selected, 'Recommended based on high form and venue alignment.');

  const riskClass = risk === 'Low' ? 'risk-low' : (risk === 'Medium' ? 'risk-med' : 'risk-high');

  return `
    <div class="player-intel-card">
      <div class="pic-header">
        <div class="pic-avatar">${initials(pName)}</div>
        <div class="pic-info">
          <div class="pic-name">${esc(pName)}</div>
          <div class="pic-sub">
            <span class="player-role-chip">${esc(role)}</span>
            <span>${esc(team)} vs ${esc(opp)}</span>
          </div>
        </div>
        <div class="pic-rating-box">
          <div class="pic-rating-num">${fmtNum(rating, 0)}<small>/100</small></div>
          <div class="pic-rating-label">Fantasy Rating</div>
        </div>
      </div>

      <div class="pic-risk-row">
        <span>Risk Profile:</span>
        <span class="intel-risk-pill ${riskClass}">${esc(risk)} Risk</span>
      </div>

      <div class="intel-factor-grid">
        <div class="intel-factor-item">
          <div class="intel-factor-top"><span>Recent Form</span><b>${fmtNum(scores.recent_form || 0, 0)}</b></div>
          <div class="intel-factor-bar"><span style="width:${Math.min(100, scores.recent_form || 0)}%"></span></div>
        </div>
        <div class="intel-factor-item">
          <div class="intel-factor-top"><span>Venue</span><b>${fmtNum(scores.venue || 0, 0)}</b></div>
          <div class="intel-factor-bar"><span style="width:${Math.min(100, scores.venue || 0)}%"></span></div>
        </div>
        <div class="intel-factor-item">
          <div class="intel-factor-top"><span>Opposition</span><b>${fmtNum(scores.opposition || 0, 0)}</b></div>
          <div class="intel-factor-bar"><span style="width:${Math.min(100, scores.opposition || 0)}%"></span></div>
        </div>
        <div class="intel-factor-item">
          <div class="intel-factor-top"><span>Matchup</span><b>${fmtNum(scores.matchup || 0, 0)}</b></div>
          <div class="intel-factor-bar"><span style="width:${Math.min(100, scores.matchup || 0)}%"></span></div>
        </div>
        <div class="intel-factor-item">
          <div class="intel-factor-top"><span>Opportunity</span><b>${fmtNum(scores.opportunity || 0, 0)}</b></div>
          <div class="intel-factor-bar"><span style="width:${Math.min(100, scores.opportunity || 0)}%"></span></div>
        </div>
        <div class="intel-factor-item">
          <div class="intel-factor-top"><span>Consistency</span><b>${fmtNum(scores.consistency || 0, 0)}</b></div>
          <div class="intel-factor-bar"><span style="width:${Math.min(100, scores.consistency || 0)}%"></span></div>
        </div>
      </div>

      <div class="intel-why-box">
        <div class="intel-why-title"><i>💡</i> Why selected?</div>
        <div class="intel-why-text">${mdLite(why)}</div>
      </div>
    </div>
  `;
}

async function openPlayerIntelligenceCard(playerName, team, opponent, venue) {
  const modal = el('playerIntelModalOverlay');
  if (!modal) return;
  modal.style.display = 'flex';

  const t = team || state.team1 || '';
  const opp = opponent || state.team2 || '';
  const v = venue || state.venue || '';

  setText('intelCardAvatar', initials(playerName));
  setText('intelCardName', playerName);
  setText('intelCardRole', 'LOADING…');
  setText('intelCardTeam', t);
  setText('intelCardOpp', opp);
  setText('intelCardRating', '—/100');
  setText('intelCardRisk', 'Analyzing…');
  setText('intelCardWhy', 'Fetching player intelligence card data…');

  try {
    const q = new URLSearchParams({ player_name: playerName });
    if (t) q.set('team', t);
    if (opp) q.set('opponent', opp);
    if (v) q.set('venue', v);

    const data = await apiGet(`/players/${encodeURIComponent(playerName)}/intelligence-card?${q.toString()}`);
    bindPlayerIntelModalData(data);
  } catch (err) {
    setText('intelCardWhy', `Failed to load intelligence card: ${err.message}`);
  }
}

function bindPlayerIntelModalData(data) {
  if (!data) return;
  const scores = data.scores || {};
  setText('intelCardAvatar', initials(data.player_name));
  setText('intelCardName', data.player_name);
  setText('intelCardRole', data.role || 'BAT');
  setText('intelCardTeam', data.team || '');
  setText('intelCardOpp', data.opponent || '');
  setText('intelCardRating', `${fmtNum(data.fantasy_rating, 0)}/100`);

  const riskEl = el('intelCardRisk');
  if (riskEl) {
    riskEl.textContent = `${data.risk} Risk`;
    riskEl.className = `intel-risk-pill risk-${(data.risk || 'low').toLowerCase()}`;
  }

  setText('scoreFormVal', fmtNum(scores.recent_form, 0));
  if (el('scoreFormBar')) el('scoreFormBar').style.width = `${scores.recent_form}%`;

  setText('scoreVenueVal', fmtNum(scores.venue, 0));
  if (el('scoreVenueBar')) el('scoreVenueBar').style.width = `${scores.venue}%`;

  setText('scoreOppVal', fmtNum(scores.opposition, 0));
  if (el('scoreOppBar')) el('scoreOppBar').style.width = `${scores.opposition}%`;

  setText('scoreMatchupVal', fmtNum(scores.matchup, 0));
  if (el('scoreMatchupBar')) el('scoreMatchupBar').style.width = `${scores.matchup}%`;

  setText('scoreOpptyVal', fmtNum(scores.opportunity, 0));
  if (el('scoreOpptyBar')) el('scoreOpptyBar').style.width = `${scores.opportunity}%`;

  setText('scoreConsistencyVal', fmtNum(scores.consistency, 0));
  if (el('scoreConsistencyBar')) el('scoreConsistencyBar').style.width = `${scores.consistency}%`;

  setText('intelCardWhy', data.why_selected || 'Recommended based on high rating and performance.');
}

function renderBacktestReportHtml(data) {
  if (!data) return errorRow('Backtest data unavailable.');

  const matchupModel = data.new_matchup_model || {};
  const overallAcc = data.overall_accuracy_pct ?? matchupModel.overall_accuracy_pct;
  const top11Overlap = matchupModel.top11_overlap_pct;
  const captainAcc = matchupModel.captain_accuracy_pct;
  const rmse = matchupModel.prediction_rmse;
  const matches = data.match_details || [];
  if (overallAcc === null || overallAcc === undefined || !matches.length) {
    return `<div class="empty-hint"><b>Real backtest unavailable.</b><br>Not enough completed historical match samples are available. No accuracy value is being estimated or shown.</div>`;
  }

  let html = `
    <div class="backtest-flow-container" style="margin-top:0">
      <div class="bf-step"><span>🔮</span><b>Prediction</b><small>Pre-match AI score</small></div>
      <div class="bf-arrow">→</div>
      <div class="bf-step"><span>🏏</span><b>Actual Match</b><small>Historical match</small></div>
      <div class="bf-arrow">→</div>
      <div class="bf-step"><span>📊</span><b>Actual Points</b><small>Real stats &amp; FP</small></div>
      <div class="bf-arrow">→</div>
      <div class="bf-step"><span>⚖️</span><b>Vs Reality</b><small>RMSE &amp; Top-11 fit</small></div>
      <div class="bf-arrow">→</div>
      <div class="bf-step bf-step-highlight"><span>🏆</span><b>Accuracy</b><b>${fmtNum(overallAcc, 1)}%</b></div>
    </div>

    <div class="backtest-stat-grid" style="margin-top:12px">
      <div class="bt-stat-cell">
        <div class="bt-stat-label">Model Accuracy</div>
        <div class="bt-stat-val bt-green">${fmtNum(overallAcc, 1)}%</div>
        <div class="bt-stat-sub">Backtested overall accuracy</div>
      </div>
      <div class="bt-stat-cell">
        <div class="bt-stat-label">Top-11 Overlap</div>
        <div class="bt-stat-val bt-blue">${fmtNum(top11Overlap, 1)}%</div>
        <div class="bt-stat-sub">Actual vs predicted XI overlap</div>
      </div>
      <div class="bt-stat-cell">
        <div class="bt-stat-label">Captain Accuracy</div>
        <div class="bt-stat-val bt-gold">${fmtNum(captainAcc, 1)}%</div>
        <div class="bt-stat-sub">Top scorer predicted correctly</div>
      </div>
      <div class="bt-stat-cell">
        <div class="bt-stat-label">Prediction RMSE</div>
        <div class="bt-stat-val">${fmtNum(rmse, 2)}</div>
        <div class="bt-stat-sub">Fantasy pts prediction error</div>
      </div>
    </div>
  `;

  if (matches.length) {
    html += `
      <div class="card-title" style="font-size:13px;margin:16px 0 8px">📋 Historical Match-by-Match Backtest Log</div>
      <table class="stat-table">
        <thead>
          <tr>
            <th>Match</th>
            <th>Venue</th>
            <th>Predicted Top Scorer</th>
            <th>Actual Top Scorer</th>
            <th>XI Overlap</th>
            <th>Accuracy</th>
          </tr>
        </thead>
        <tbody>
          ${matches.map(m => `
            <tr>
              <td><b>${esc(m.teams)}</b></td>
              <td>${esc(m.venue)}</td>
              <td>${esc(m.predicted_captain || '—')}</td>
              <td><b style="color:var(--green)">${esc(m.actual_top_scorer || '—')}</b></td>
              <td class="num">${fmtNum(m.top11_overlap_pct, 1)}%</td>
              <td class="num"><b style="color:var(--green)">${fmtNum(m.match_accuracy_pct, 1)}%</b></td>
            </tr>
          `).join('')}
        </tbody>
      </table>
    `;
  }

  return html;
}

function renderLoggedPredictionAccuracy(data) {
  const metric = (value) => value === null || value === undefined ? '—' : fmtNum(value, 2);
  const metricCard = (title, value, subtitle) => `
    <div class="bt-stat-cell">
      <div class="bt-stat-label">${esc(title)}</div>
      <div class="bt-stat-val">${esc(value)}</div>
      <div class="bt-stat-sub">${esc(subtitle)}</div>
    </div>`;
  const table = (title, rows, key, label) => {
    if (!rows || !rows.length) return `<div class="pi-item"><span>${esc(title)}: No completed samples yet.</span></div>`;
    return `<div class="card-title" style="font-size:13px;margin:16px 0 8px">${esc(title)}</div>
      <table class="stat-table"><thead><tr><th>${esc(label)}</th><th>Samples</th><th>MAE</th><th>RMSE</th><th>R²</th></tr></thead><tbody>
      ${rows.map(row => `<tr><td>${esc(row[key] || 'Unknown')}</td><td class="num">${fmtNum(row.samples, 0)}</td>
        <td class="num">${metric(row.mae)}</td><td class="num">${metric(row.rmse)}</td><td class="num">${metric(row.r2)}</td></tr>`).join('')}
      </tbody></table>`;
  };
  const batting = data.batting_model || {};
  const bowling = data.bowling_model || {};
  const calibration = data.confidence_calibration || {};
  const buckets = calibration.buckets || [];
  let html = `<div class="card-title" style="font-size:15px;margin:0 0 8px">Logged Prediction Accuracy</div>
    <div class="backtest-stat-grid">
      ${metricCard('Predictions', fmtNum(data.total_predictions, 0), `${fmtNum(data.completed, 0)} completed · ${fmtNum(data.pending, 0)} pending`)}
      ${metricCard('MAE', metric(data.mae), 'Mean absolute error · fantasy points')}
      ${metricCard('RMSE', metric(data.rmse), 'Root mean square error · fantasy points')}
      ${metricCard('R²', metric(data.r2), `${fmtNum(data.samples, 0)} completed predictions`)}
    </div>
    <div class="card-title" style="font-size:13px;margin:16px 0 8px">Batting &amp; Bowling Model Accuracy</div>
    <div class="backtest-stat-grid">
      ${metricCard('Batting model', batting.samples ? `MAE ${metric(batting.mae)} · RMSE ${metric(batting.rmse)} · R² ${metric(batting.r2)}` : 'No component samples', `${fmtNum(batting.samples, 0)} component predictions`)}
      ${metricCard('Bowling model', bowling.samples ? `MAE ${metric(bowling.mae)} · RMSE ${metric(bowling.rmse)} · R² ${metric(bowling.r2)}` : 'No component samples', `${fmtNum(bowling.samples, 0)} component predictions`)}
    </div>
    <div class="card-title" style="font-size:13px;margin:16px 0 8px">Confidence Calibration</div>
    <div class="pi-item"><span>Expected calibration error: ${calibration.expected_calibration_error === null || calibration.expected_calibration_error === undefined ? '—' : `${fmtNum(calibration.expected_calibration_error * 100, 1)}%`}. Success means the prediction was within ${fmtNum(calibration.success_tolerance_pts, 0)} fantasy points.</span></div>`;
  if (buckets.length) {
    html += `<table class="stat-table"><thead><tr><th>Confidence</th><th>Samples</th><th>Mean Confidence</th><th>Within tolerance</th></tr></thead><tbody>
      ${buckets.map(row => `<tr><td>${esc(row.confidence_range)}%</td><td class="num">${fmtNum(row.samples, 0)}</td><td class="num">${fmtNum(row.mean_confidence_pct, 1)}%</td><td class="num">${fmtNum(row.within_10_points_pct, 1)}%</td></tr>`).join('')}
      </tbody></table>`;
  } else {
    html += `<div class="pi-item"><span>No completed predictions have confidence values yet.</span></div>`;
  }
  html += table('Model Comparison', data.model_comparison, 'model', 'Model')
    + table('Player-wise Accuracy', data.player_accuracy, 'player_name', 'Player')
    + table('Match-wise Accuracy', data.match_accuracy, 'match_id', 'Match');
  return html;
}

async function fetchAndRenderDashboardAccuracy() {
  try {
    const res = await apiGet('/backtest/report?num_matches=5');
    const acc = res.overall_accuracy_pct ?? (res.new_matchup_model || {}).overall_accuracy_pct;
    if (acc === null || acc === undefined) {
      setText('dashAccuracyVal', 'Unavailable');
      setText('modelAccuracyVal', 'Unavailable');
      setText('landingAccuracyPill', 'Real accuracy unavailable');
      return;
    }
    const formatted = `${fmtNum(acc, 0)}%`;
    setText('dashAccuracyVal', formatted);
    setText('modelAccuracyVal', formatted);
    setText('landingAccuracyPill', `🏆 ${formatted}`);
  } catch (e) {
    setText('dashAccuracyVal', 'Unavailable');
    setText('modelAccuracyVal', 'Unavailable');
    setText('landingAccuracyPill', 'Real accuracy unavailable');
  }
}

async function openBacktestModal() {
  const modal = el('backtestModalOverlay');
  if (!modal) return;
  modal.style.display = 'flex';
  const tableBox = el('backtestTableBox');
  if (tableBox) tableBox.innerHTML = loadingRow('Running backtest over historical matches…');

  try {
    const res = await apiGet('/backtest/report?num_matches=10');
    const model = res.new_matchup_model || {};
    const acc = res.overall_accuracy_pct ?? model.overall_accuracy_pct;

    setText('btModalAccuracyVal', acc === null || acc === undefined ? 'Unavailable' : `${fmtNum(acc, 1)}%`);
    setText('btOverallAcc', acc === null || acc === undefined ? 'Unavailable' : `${fmtNum(acc, 1)}%`);
    setText('btTop11Overlap', model.top11_overlap_pct === null || model.top11_overlap_pct === undefined ? 'Unavailable' : `${fmtNum(model.top11_overlap_pct, 1)}%`);
    setText('btCaptainAcc', model.captain_accuracy_pct === null || model.captain_accuracy_pct === undefined ? 'Unavailable' : `${fmtNum(model.captain_accuracy_pct, 1)}%`);
    setText('btRMSE', model.prediction_rmse === null || model.prediction_rmse === undefined ? 'Unavailable' : fmtNum(model.prediction_rmse, 2));

    if (tableBox) tableBox.innerHTML = renderBacktestReportHtml(res);
  } catch (err) {
    if (tableBox) tableBox.innerHTML = errorRow(err.message);
  }
}

function setupBacktestModal() {
  const chip = el('dashAccuracyChip');
  const landingPill = el('landingAccuracyPill');
  const closeBtn = el('backtestModalClose');
  const overlay = el('backtestModalOverlay');

  if (chip) chip.onclick = openBacktestModal;
  if (landingPill) landingPill.onclick = openBacktestModal;
  if (closeBtn) closeBtn.onclick = () => { if (overlay) overlay.style.display = 'none'; };
  if (overlay) overlay.onclick = (e) => { if (e.target.id === 'backtestModalOverlay') overlay.style.display = 'none'; };
}

async function calcFantasyPoints() {
  const payload = {
    runs: parseInt(el('fpRuns').value, 10) || 0,
    balls_faced: parseInt(el('fpBalls').value, 10) || 0,
    fours: parseInt(el('fpFours').value, 10) || 0,
    sixes: parseInt(el('fpSixes').value, 10) || 0,
    got_out: el('fpGotOut').checked ? 1 : 0,
    wickets: parseInt(el('fpWickets').value, 10) || 0,
    overs_bowled: parseFloat(el('fpOvers').value) || 0,
    runs_conceded: parseInt(el('fpRunsConceded').value, 10) || 0,
    maidens: parseInt(el('fpMaidens').value, 10) || 0,
    catches: parseInt(el('fpCatches').value, 10) || 0,
    stumpings: parseInt(el('fpStumpings').value, 10) || 0,
    run_outs: parseInt(el('fpRunOuts').value, 10) || 0,
    is_playing_xi: el('fpPlayingXi').checked,
  };
  const box = el('fpResult');
  box.style.display = 'block';
  box.innerHTML = loadingRow('Calculating…');
  try {
    const data = await apiPost('/fantasy/points', payload);
    box.innerHTML = `<span class="pi-ico">🧮</span><span>Total fantasy points: <b>${fmtNum(data.fantasy_points, 1)}</b></span>`;
  } catch (e) {
    box.innerHTML = errorRow(e.message);
  }
}

/* ================================================================
   PAGE: HEAD-TO-HEAD
================================================================= */
function setupH2HPage() {
  const loadBtn = el('h2hLoadBtn');
  if (loadBtn) loadBtn.addEventListener('click', loadH2HTeams);
  const playerBtn = el('h2hPlayerLoadBtn');
  if (playerBtn) playerBtn.addEventListener('click', loadH2HPlayers);
}

async function loadH2HTeams() {
  const team1 = el('h2hTeam1').value, team2 = el('h2hTeam2').value;
  const venue = el('h2hVenue').value.trim();
  const lastN = parseInt(el('h2hLastN').value, 10) || 20;
  const summaryBox = el('h2hSummary'), matchesBox = el('h2hMatches');

  if (!team1 || !team2) { showInlineError('h2hMatches', 'Dono teams chuno.'); return; }
  if (team1 === team2) { matchesBox.innerHTML = emptyHint('Do alag teams chuno.'); summaryBox.innerHTML = ''; return; }

  summaryBox.innerHTML = '';
  matchesBox.innerHTML = loadingRow('Loading…');
  try {
    const q = new URLSearchParams({ team1, team2, last_n: String(lastN) });
    if (venue) q.set('venue', venue);
    const data = await apiGet(`/h2h?${q.toString()}`);

    summaryBox.innerHTML = `
      <div class="mini-stat"><span>Total Matches</span><b>${safe(data.total_matches, 0)}</b></div>
      <div class="mini-stat"><span>${esc(team1)} Wins</span><b>${safe(data[`${team1}_wins`], 0)}</b></div>
      <div class="mini-stat"><span>${esc(team2)} Wins</span><b>${safe(data[`${team2}_wins`], 0)}</b></div>
      <div class="mini-stat"><span>No Result</span><b>${safe(data.no_result, 0)}</b></div>`;

    if (!data.matches || !data.matches.length) {
      matchesBox.innerHTML = emptyHint(`No head-to-head matches found for ${team1} vs ${team2}.`);
      return;
    }
    matchesBox.innerHTML = data.matches.map(m => `
      <div class="data-row" style="cursor:default">
        <div class="dr-main">
          <div class="dr-title">${esc(m.team1)} vs ${esc(m.team2)} — ${esc(safe(m.venue, ''))}</div>
          <div class="dr-sub">${fmtDate(m.date)} · Winner: ${esc(safe(m.winner, 'No result'))}${m.player_of_match ? ' · POTM: ' + esc(m.player_of_match) : ''}</div>
        </div>
        <div class="dr-value">${m.win_by_wickets ? m.win_by_wickets + ' wkts' : (m.win_by_runs ? m.win_by_runs + ' runs' : '')}</div>
      </div>`).join('');
  } catch (e) {
    matchesBox.innerHTML = errorRow(e.message);
  }
}

async function loadH2HPlayers() {
  const batsman = el('h2hBatsman').value.trim();
  const bowler = el('h2hBowler').value.trim();
  const minBalls = parseInt(el('h2hMinBalls').value, 10) || 6;
  const box = el('h2hPlayerResult');

  if (!batsman || !bowler) { showInlineError('h2hPlayerResult', 'Batsman aur bowler dono ka naam daalo.'); return; }

  box.innerHTML = loadingRow('Analyzing head-to-head matchup…');
  try {
    const q = new URLSearchParams({ batsman, bowler, min_balls: String(minBalls) });
    const data = await apiGet(`/h2h/players?${q.toString()}`);

    const conf = (data.confidence || 'low').toUpperCase();
    const confWeight = data.confidence_weight || 0.4;
    const bAdv = data.batter_advantage_score || 0.0;
    const bwAdv = data.bowler_advantage_score || 0.0;
    const dom = data.dominance || 'even';

    let badgeText = '⚖️ Neutral Matchup';
    let badgeClass = 'badge-gold';

    if (dom === 'batsman_dominates' || bAdv >= 3.0) {
      badgeText = '🔥 Strong Advantage (Batter)';
      badgeClass = 'badge-green';
    } else if (dom === 'bowler_dominates' || bwAdv >= 3.0) {
      badgeText = '⚠️ Danger Matchup (Bowler Advantage)';
      badgeClass = 'badge-red';
    } else if (conf === 'VERY_LOW' || conf === 'NONE') {
      badgeText = '📊 Low Confidence / Small Sample';
      badgeClass = 'badge-muted';
    }

    const rec = data.recent_h2h || {};
    const phaseMap = data.phase_breakdown || {};

    let html = `
      <div class="card" style="margin-top:10px;background:var(--card-bg);border:1px solid var(--border-color);padding:16px;border-radius:12px">
        <div class="row-between" style="margin-bottom:12px">
          <div>
            <h4 style="margin:0;font-size:1.1rem;font-weight:700">${esc(batsman)} <span style="color:var(--text-secondary)">vs</span> ${esc(bowler)}</h4>
            <span class="badge-pill ${badgeClass}" style="margin-top:6px;display:inline-block">${badgeText}</span>
          </div>
          <div style="text-align:right">
            <div style="font-size:0.85rem;color:var(--text-secondary)">Confidence</div>
            <strong style="font-size:1.05rem">${conf} (${Math.round(confWeight * 100)}%)</strong>
          </div>
        </div>

        <div style="display:grid;grid-template-columns:repeat(auto-fit, minmax(110px, 1fr));gap:10px;margin-bottom:14px">
          <div class="mini-stat"><span>Balls Faced</span><b>${safe(data.balls, 0)}</b></div>
          <div class="mini-stat"><span>Runs Scored</span><b>${safe(data.runs, 0)}</b></div>
          <div class="mini-stat"><span>Strike Rate</span><b>${fmtNum(data.strike_rate)}</b></div>
          <div class="mini-stat"><span>Dismissals</span><b>${safe(data.dismissals, 0)}×</b></div>
          <div class="mini-stat"><span>Dot %</span><b>${fmtNum(data.dot_pct)}%</b></div>
          <div class="mini-stat"><span>Boundary %</span><b>${fmtNum(data.boundary_pct)}%</b></div>
        </div>

        <div style="background:var(--bg-secondary);padding:10px 14px;border-radius:8px;margin-bottom:10px">
          <div style="font-weight:600;font-size:0.9rem;margin-bottom:4px">🕒 Recent H2H Trend (Last 20 Balls)</div>
          <div style="font-size:0.85rem;color:var(--text-secondary)">
            Runs: ${safe(rec.runs, 0)} · Balls: ${safe(rec.balls, 0)} · SR: ${fmtNum(rec.sr)} · Dismissals: ${safe(rec.dismissals, 0)}
          </div>
        </div>
      </div>
    `;
    box.innerHTML = html;
  } catch (e) {
    box.innerHTML = errorRow(e.message);
  }
}
/* ================================================================
   PAGE 7: RANKINGS
================================================================= */
function setupRankingsPage() {
  el('rankLoadBtn').addEventListener('click', loadRankings);
  el('seasonLoadBtn').addEventListener('click', loadSeasonLeaderboard);
  
  // Feature 6: Season Summary button
  const seasonSummaryBtn = el('seasonSummaryBtn');
  if (seasonSummaryBtn) seasonSummaryBtn.addEventListener('click', loadSeasonSummary);
  
  // Feature 8: Player vs Team button in Stats page
  const playerVsTeamBtn = el('playerVsTeamBtn');
  if (playerVsTeamBtn) playerVsTeamBtn.addEventListener('click', loadPlayerVsTeam);
  
  // Feature 8: Player Milestones button in Stats page
  const playerMilestonesBtn = el('playerMilestonesBtn');
  if (playerMilestonesBtn) playerMilestonesBtn.addEventListener('click', loadPlayerMilestones);
}

async function loadRankings() {
  const box = el('rankingsList');
  box.innerHTML = loadingRow('Loading…');
  const metric = el('rankMetric').value;
  const topN = el('rankTopN').value;
  try {
    const data = await apiGet(`/players/top?metric=${metric}&top_n=${topN}`);
    const players = data.players || [];
    if (!players.length) { box.innerHTML = emptyHint('No ranking data available.'); return; }
    box.innerHTML = players.map((p, i) => `
      <div class="data-row" style="cursor:default">
        <div class="dr-main">
          <div class="dr-title">#${i + 1} ${esc(p.player_name)}</div>
          <div class="dr-sub">${esc(safe(p.team, ''))} · ${safe(p.matches_played, 0)} matches</div>
        </div>
        <div class="dr-value">${fmtNum(p.value, 0)}</div>
      </div>`).join('');
  } catch (e) {
    box.innerHTML = errorRow(e.message);
  }
}

async function loadSeasonLeaderboard() {
  const box = el('seasonList');
  const season = el('seasonInput').value.trim();
  if (!season) { box.innerHTML = emptyHint('Enter a season name first.'); return; }
  box.innerHTML = loadingRow('Loading…');
  const metric = el('seasonMetric').value;
  try {
    const data = await apiGet(`/season/${encodeURIComponent(season)}/leaderboard?metric=${metric}&top_n=20`);
    const players = data.players || data.leaderboard || [];
    if (!players.length) { box.innerHTML = emptyHint(`No leaderboard data for "${season}".`); return; }
    box.innerHTML = players.map((p, i) => `
      <div class="data-row" style="cursor:default">
        <div class="dr-main">
          <div class="dr-title">#${i + 1} ${esc(p.player_name)}</div>
          <div class="dr-sub">${esc(safe(p.team, ''))}</div>
        </div>
        <div class="dr-value">${fmtNum(p.value, 0)}</div>
      </div>`).join('');
  } catch (e) {
    box.innerHTML = errorRow(e.message);
  }
}

// Feature 6: Season Summary — Orange Cap, Purple Cap, Six King, Fantasy King
async function loadSeasonSummary() {
  const season = el('seasonInput').value.trim();
  const box = el('seasonSummaryBox');
  if (!season) { box.innerHTML = emptyHint('Enter a season name first.'); return; }
  if (!box) return;
  
  box.innerHTML = loadingRow(`Loading ${season} summary…`);
  box.style.display = 'block';
  
  try {
    const data = await apiGet(`/season/${encodeURIComponent(season)}/summary`);
    
    // API returns: orange_cap.player, purple_cap.player, six_king.player/sixes, fantasy_king.player/avg_fp
    const orangeCap = data.orange_cap || {};
    const purpleCap = data.purple_cap || {};
    const sixKing = data.six_king || {};
    const fantasyKing = data.fantasy_king || {};
    const totalMatches = data.total_matches || 0;
    
    box.innerHTML = `
      <div class="grid-2" style="margin-bottom:16px">
        <div class="venue-stat" style="border-left:4px solid #ff8c00;padding:12px">
          <span style="font-size:11px;color:var(--text3)">🥇 ORANGE CAP</span>
          <b style="font-size:18px;color:#ff8c00">${esc(orangeCap.player || orangeCap.player_name || '—')}</b>
          <span>${safe(orangeCap.runs || orangeCap.total_runs, 0)} runs across ${totalMatches} matches</span>
        </div>
        <div class="venue-stat" style="border-left:4px solid #8b5cf6;padding:12px">
          <span style="font-size:11px;color:var(--text3)">🥇 PURPLE CAP</span>
          <b style="font-size:18px;color:#8b5cf6">${esc(purpleCap.player || purpleCap.player_name || '—')}</b>
          <span>${safe(purpleCap.wickets || purpleCap.total_wickets, 0)} wickets across ${totalMatches} matches</span>
        </div>
        <div class="venue-stat" style="border-left:4px solid #22c55e;padding:12px">
          <span style="font-size:11px;color:var(--text3)">⚡ SIX KING</span>
          <b style="font-size:18px;color:#22c55e">${esc(sixKing.player || sixKing.player_name || '—')}</b>
          <span>${safe(sixKing.sixes || sixKing.total_sixes, 0)} sixes across ${totalMatches} matches</span>
        </div>
        <div class="venue-stat" style="border-left:4px solid #f59e0b;padding:12px">
          <span style="font-size:11px;color:var(--text3)">👑 FANTASY KING</span>
          <b style="font-size:18px;color:#f59e0b">${esc(fantasyKing.player || fantasyKing.player_name || '—')}</b>
          <span>${fmtNum(fantasyKing.avg_fp || fantasyKing.avg_fantasy_pts, 1)} avg fantasy pts (min 5 matches)</span>
        </div>
      </div>
    `;
    
    // Show overall season stats from the API response
    if (data.total_runs || data.total_wickets || data.total_sixes) {
      box.innerHTML += `
        <div class="grid-2" style="margin-bottom:12px;margin-top:8px">
          <div class="mini-stat"><span>Total Runs</span><b>${safe(data.total_runs, 0)}</b></div>
          <div class="mini-stat"><span>Total Wickets</span><b>${safe(data.total_wickets, 0)}</b></div>
          <div class="mini-stat"><span>Total Sixes</span><b>${safe(data.total_sixes, 0)}</b></div>
          <div class="mini-stat"><span>Players</span><b>${safe(data.players_participated, 0)}</b></div>
        </div>`;
    }
  } catch (e) {
    box.innerHTML = errorRow(e.message);
  }
}

// Feature 7: Advanced Fantasy Team — AI-powered advanced team analysis
async function loadAdvancedFantasyTeam() {
  const team1 = el('g2Team1') ? el('g2Team1').value : state.team1;
  const team2 = el('g2Team2') ? el('g2Team2').value : state.team2;
  const venue = el('g2Venue') ? el('g2Venue').value : state.venue;
  const box = el('advancedFantasyResult');
  if (!box) return;

  if (!team1 || !team2) { box.innerHTML = emptyHint('Set both teams first.'); return; }
  box.innerHTML = loadingRow('Running advanced fantasy analysis…');
  
  try {
    const payload = {
      team1,
      team2,
      venue: venue || null,
      match_type: el('g2MatchType') ? el('g2MatchType').value : 'T20',
      contest_type: el('g2Contest') ? el('g2Contest').value : 'grand_league',
    };
    const data = await apiPost('/fantasy/advanced', payload);
    // API wraps response in _ok({ team: ... }) so data -> { team: { recommendations, differential_picks, etc }}
    const advancedData = data.team || data;
    
    const analysis = advancedData.analysis || advancedData;
    const ranking = analysis.player_selection_ranking || advancedData.player_selection_ranking || [];
    const bestXi = analysis.best_playing_xi || advancedData.best_playing_xi || [];
    const captain = analysis.captain || {};
    const viceCaptain = analysis.vice_captain || {};
    const section = (title, content, cls = '') => `<section class="advanced-analysis-section ${cls}"><div class="advanced-section-title">${title}</div>${content}</section>`;
    const playerRows = players => (players || []).slice(0, 10).map(p => `
      <div class="advanced-player-row">
        <div class="advanced-player-main"><b>${esc(p.player || 'Player')}</b><span>${esc(p.role || '')} · ${esc(p.team || '')}</span></div>
        <strong>${fmtNum(p.selection_probability, 0)}%</strong>
        <span class="advanced-points">${fmtNum(p.predicted_pts, 1)} pts</span>
        <span class="risk-${String(p.risk_level || 'HIGH RISK').toLowerCase().replace(/\s+/g, '-')}">${esc(p.risk_level || 'HIGH RISK')}</span>
      </div>`).join('');
    const detailTable = players => `<div class="advanced-detail-table"><div class="advanced-detail-head"><span>Player</span><span>Recent</span><span>Vs Opp</span><span>Venue</span><span>Consistency</span></div>${(players || []).slice(0, 12).map(p => `<div class="advanced-detail-row"><b>${esc(p.player)}</b><span>${safe(p.recent_form_score, 'Insufficient')}</span><span>${safe(p.opponent_performance_score, 'Insufficient')}</span><span>${safe(p.venue_performance_score, 'Insufficient')}</span><span>${safe(p.consistency_score, 'Insufficient')}</span></div>`).join('')}</div>`;
    const captainCard = (item, label) => item && item.player ? `<div class="advanced-lead-card"><span>${label}</span><b>${esc(item.player)}</b><strong>${fmtNum(item.captain_probability || item.vice_captain_probability, 0)}%</strong><small>Why ${label.includes('vice') ? 'VC' : 'C'}: ${esc(item.reason || 'Data-driven selection')}</small></div>` : emptyHint('Insufficient Data');
    const alternativeCards = (analysis.alternative_teams || []).map(team => `<div class="advanced-alt-card"><b>${esc(team.name)}</b><span>${fmtNum(team.strength_score, 0)} strength · ${esc(team.risk_level || 'BALANCED')}</span><small>C: ${esc(team.captain || '—')} · VC: ${esc(team.vice_captain || '—')}</small><small>Differentials: ${esc((team.differentials || []).join(', ') || 'None identified')}</small></div>`).join('');

    let html = `<div class="advanced-analysis-intro"><b>Data-driven engine</b><span>${esc(analysis.message || advancedData.message || 'Historical, matchup, venue, form and workload signals combined.')}</span></div>`;
    html += section('🏆 BEST PLAYING XI', `<div class="advanced-xi-grid">${playerRows(bestXi)}</div>`, 'advanced-xi-section');
    html += `<div class="advanced-leads-grid">${section('⭐ CAPTAIN (2×)', captainCard(captain, 'Best captain'))}${section('🔥 VICE-CAPTAIN (1.5×)', captainCard(viceCaptain, 'Best vice-captain'))}</div>`;
    html += section('📊 PLAYER SELECTION PROBABILITY RANKING', `${detailTable(ranking)}<div class="advanced-ranking-list">${playerRows(ranking)}</div>`);
    html += section('🆚 PLAYER VS OPPONENT ANALYSIS', `<div class="advanced-opponent-grid">${(analysis.opponent_analysis || []).slice(0, 8).map(p => `<div class="advanced-opponent-card"><b>${esc(p.player)}</b><span>vs ${esc(p.opponent)} · ${p.matches || 0} matches</span><strong>${p.avg_fantasy_points == null ? 'Insufficient Data' : `${fmtNum(p.avg_fantasy_points, 1)} avg FP`}</strong><small>Runs ${safe(p.runs, 0)} · Wickets ${safe(p.wickets, 0)} · SR ${safe(p.strike_rate, '—')} · Failure penalty ${fmtNum(p.failure_penalty, 0)}</small></div>`).join('')}</div>`);
    html += section('📉 FAILURE / WEAK MATCHUP PLAYERS', playerRows(analysis.failure_players || []) || emptyHint('No statistically significant failure pattern found.'));
    const strengthEntries = Object.entries(analysis.team_strength || advancedData.team_strength || {});
    html += section('💪 TEAM STRENGTH', strengthEntries.length ? `<div class="advanced-strength-list">${strengthEntries.map(([team, score]) => `<div class="advanced-strength-row"><b>${esc(team)}</b><strong>${fmtNum(score, 0)}/100</strong></div>`).join('')}</div>` : emptyHint('Insufficient Data'));
    html += section('📈 RECENT FORM ANALYSIS', playerRows(analysis.recent_form_analysis || []));
    html += section('⚡ WORKLOAD / OVERPLAYED ANALYSIS', `<div class="advanced-workload-list">${(analysis.workload_analysis || []).slice(0, 10).map(p => `<div class="advanced-workload-row"><b>${esc(p.player)}</b><span>${p.matches_14d || 0} matches / 14d · ${p.matches_30d || 0} / 30d</span><strong>${esc(p.status || 'Insufficient Data')}</strong></div>`).join('')}</div>`);
    html += `<div class="advanced-risk-grid">${section('🟢 SAFE PICKS', playerRows(analysis.safe_picks || []))}${section('🟡 DIFFERENTIAL PICKS', playerRows(analysis.differential_picks_ranked || []))}${section('🔴 HIGH-RISK PICKS', playerRows(analysis.high_risk_picks || []))}</div>`;
    html += section('🔄 ALTERNATIVE TEAMS', `<div class="advanced-alt-grid">${alternativeCards || emptyHint('Insufficient Data')}</div>`);
    box.innerHTML = html;
  } catch (e) {
    box.innerHTML = errorRow(e.message);
  }
}

// Feature 8: Player vs Team — how a player performs against a specific opponent
async function loadPlayerVsTeam() {
  const playerName = el('playerVsTeamInput') ? el('playerVsTeamInput').value.trim() : '';
  const opponentTeam = el('playerVsTeamOpponent') ? el('playerVsTeamOpponent').value.trim() : '';
  const box = el('playerVsTeamResult');
  if (!box) return;
  
  if (!playerName || !opponentTeam) { box.innerHTML = emptyHint('Enter player name and opponent team.'); return; }
  box.innerHTML = loadingRow(`Loading ${playerName} vs ${opponentTeam}…`);
  
  try {
    const data = await apiGet(`/players/${encodeURIComponent(playerName)}/vs-team?opponent=${encodeURIComponent(opponentTeam)}`);
    // API response: { matches, total_runs, batting_avg, batting_sr, total_wickets, avg_fantasy_pts, match_log }
    
    box.innerHTML = `
      <div class="grid-2" style="margin-bottom:16px">
        <div class="mini-stat"><span>Matches</span><b>${safe(data.matches, 0)}</b></div>
        <div class="mini-stat"><span>Runs</span><b>${safe(data.total_runs, 0)}</b></div>
        <div class="mini-stat"><span>Wickets</span><b>${safe(data.total_wickets, 0)}</b></div>
        <div class="mini-stat"><span>Avg</span><b>${safe(data.batting_avg, '—')}</b></div>
        <div class="mini-stat"><span>SR</span><b>${safe(data.batting_sr, '—')}</b></div>
        <div class="mini-stat"><span>Avg FP</span><b>${fmtNum(data.avg_fantasy_pts, 1)}</b></div>
      </div>
    `;
    
    const matchLog = data.match_log || [];
    if (Array.isArray(matchLog) && matchLog.length) {
      box.innerHTML += `<div class="card-title" style="font-size:13px;margin:12px 0 8px">📅 Match History</div>
        <table class="stat-table"><thead><tr><th>Date</th><th>Venue</th><th>Runs</th><th>Wkts</th><th>FPts</th></tr></thead><tbody>
        ${matchLog.slice(0, 10).map(m => `
          <tr>
            <td>${fmtDate(m.date)}</td>
            <td>${esc(safe(m.venue, '—'))}</td>
            <td class="num">${safe(m.runs, 0)}</td>
            <td class="num">${safe(m.wickets, 0)}</td>
            <td class="num">${fmtNum(m.fantasy_points || m.fantasy_pts, 0)}</td>
          </tr>`).join('')}
        </tbody></table>`;
    }
  } catch (e) {
    box.innerHTML = errorRow(e.message);
  }
}

// Feature 8: Player Milestones — career milestones like 50s, 100s, best bowling, etc.
async function loadPlayerMilestones() {
  const playerName = el('playerMilestonesInput') ? el('playerMilestonesInput').value.trim() : '';
  const box = el('playerMilestonesResult');
  if (!box) return;
  
  if (!playerName) { box.innerHTML = emptyHint('Enter a player name.'); return; }
  box.innerHTML = loadingRow(`Loading milestones for ${playerName}…`);
  
  try {
    const data = await apiGet(`/players/${encodeURIComponent(playerName)}/milestones`);
    // API response: { top_scores[], top_figures[], top_fantasy[] }
    // top_scores: { runs, balls_faced, fours, sixes, fantasy_points, date, venue, team1, team2 }
    // top_figures: { wickets, runs_conceded, overs_bowled, fantasy_points, date, venue, team1, team2 }
    // top_fantasy: { fantasy_points, runs, wickets, catches, date, venue }
    
    const topScores = data.top_scores || [];
    const topFigures = data.top_figures || [];
    const topFantasy = data.top_fantasy || [];
    
    let html = '';
    
    if (topScores.length) {
      html += `<div class="card-title" style="font-size:13px;margin:12px 0 8px">🏏 Best Batting Performances</div>`;
      topScores.slice(0, 5).forEach(s => {
        html += `<div class="pi-item"><span class="pi-ico">⭐</span><span>${safe(s.runs, 0)} runs${s.balls_faced ? ' (' + s.balls_faced + ' balls)' : ''} · ${safe(s.fours, 0)}×4 ${safe(s.sixes, 0)}×6 · ${s.venue || ''} ${s.date ? '(' + fmtDate(s.date) + ')' : ''}</span></div>`;
      });
    }
    
    if (topFigures.length) {
      html += `<div class="card-title" style="font-size:13px;margin:12px 0 8px">🎯 Best Bowling Performances</div>`;
      topFigures.slice(0, 5).forEach(b => {
        html += `<div class="pi-item"><span class="pi-ico">⭐</span><span>${safe(b.wickets, 0)}/${safe(b.runs_conceded, 0)} in ${safe(b.overs_bowled, 0)} ov · ${b.venue || ''} ${b.date ? '(' + fmtDate(b.date) + ')' : ''}</span></div>`;
      });
    }
    
    if (topFantasy.length) {
      html += `<div class="card-title" style="font-size:13px;margin:12px 0 8px">📊 Top Fantasy Performances</div>`;
      topFantasy.slice(0, 5).forEach(f => {
        html += `<div class="pi-item"><span class="pi-ico">🏅</span><span>${fmtNum(f.fantasy_points, 0)} pts · ${safe(f.runs, 0)}r / ${safe(f.wickets, 0)}w at ${f.venue || '?'} ${f.date ? '(' + fmtDate(f.date) + ')' : ''}</span></div>`;
      });
    }
    
    box.innerHTML = html || emptyHint('No milestones data available for this player.');
  } catch (e) {
    box.innerHTML = errorRow(e.message);
  }
}

/* ================================================================
   PAGE 8: MY TEAMS
================================================================= */
function setupMyTeamsPage() {
  el('myTeamsLoginBtn').addEventListener('click', () => goToPage('settings'));
}

let activeMatchTeamTab = 'upcoming';
let matchTeamsRefreshTimer = null;
let loadedAdminMatchTeams = { unlocked: [], locked: [], past: [] };

function setupMatchTeamsPage() {
  el('matchTeamsLoginBtn').addEventListener('click', () => goToPage('settings'));
  el('adminTeamsUpgradeBtn').addEventListener('click', () => goToPage('subscription'));
  el('adminTeamMatchSearch').addEventListener('input', () => {
    renderAdminMatchTeamsForUser();
    switchMatchTeamTab(activeMatchTeamTab);
  });
  el('adminTeamPlatformFilter').addEventListener('change', () => {
    renderAdminMatchTeamsForUser();
    switchMatchTeamTab(activeMatchTeamTab);
  });
  document.querySelectorAll('#page-matchteams [data-matchteamtab]').forEach(tab => {
    tab.addEventListener('click', () => switchMatchTeamTab(tab.dataset.matchteamtab));
  });
}

function switchMatchTeamTab(name) {
  activeMatchTeamTab = name === 'past' ? 'past' : 'upcoming';
  document.querySelectorAll('#page-matchteams [data-matchteamtab]').forEach(tab => {
    tab.classList.toggle('active', tab.dataset.matchteamtab === activeMatchTeamTab);
  });
  el('adminTeamsUpcomingPanel').style.display = activeMatchTeamTab === 'upcoming' ? 'block' : 'none';
  el('adminTeamsPastPanel').style.display = activeMatchTeamTab === 'past' ? 'block' : 'none';
}

/* ================================================================
   SMART ROLE EXTRACTOR & 1-CLICK MULTI-TEAM UTILITIES
================================================================= */
function smartExtractRolesAndPlayers(playersList, capt = '', vc = '') {
  if (typeof playersList === 'string') {
    try { playersList = JSON.parse(playersList); } catch (e) { playersList = []; }
  }
  if (!Array.isArray(playersList)) playersList = [];

  const normalized = playersList.map(p => {
    if (typeof p === 'string') return { name: p.trim(), role: '', credit: 8.5, team: '' };
    return {
      name: (p.name || p.player || p.player_name || 'Player').trim(),
      role: (p.role || '').toUpperCase().trim(),
      credit: p.credit || p.credits || 8.5,
      team: p.team || '',
    };
  });

  const roles = { WK: [], BAT: [], AR: [], BOWL: [], UNKNOWN: [] };

  normalized.forEach(p => {
    const isCap = p.name === capt || (capt && p.name.toLowerCase().includes(capt.toLowerCase()));
    const isVc = p.name === vc || (vc && p.name.toLowerCase().includes(vc.toLowerCase()));
    const item = { name: p.name, credit: p.credit, isCap, isVc, team: p.team };

    let r = p.role ? normalizeRole(p.role) : 'UNKNOWN';
    if (!roles[r]) r = 'UNKNOWN';

    if (roles[r]) {
      roles[r].push(item);
    }
  });

  return roles;
}

function formatSingleTeamAsText(t, indexStr = '') {
  let players = t.players;
  if (typeof players === 'string') { try { players = JSON.parse(players); } catch (e) { players = []; } }
  if (!Array.isArray(players)) players = [];
  const capt = t.captain || t.captain_name || '—';
  const vc = t.viceCaptain || t.vice_captain || '—';
  const teamName = t.name || t.team_name || (indexStr ? `Team ${indexStr}` : 'AI XI');
  const match = t.match_label || t.match || `${t.team1 || ''} vs ${t.team2 || ''}`.trim() || 'Cricket Match';

  let txt = `🏏 ${teamName.toUpperCase()}\n`;
  txt += `🏆 Match: ${match}\n`;
  txt += `👑 Captain: ${capt} (2x)\n`;
  txt += `⚡ Vice-Captain: ${vc} (1.5x)\n`;
  txt += `👥 Playing XI:\n`;

  players.forEach((p, i) => {
    const name = typeof p === 'string' ? p : (p.name || p.player || p.player_name || 'Player');
    const isC = name === capt || (capt && name.toLowerCase().includes(capt.toLowerCase()));
    const isVc = name === vc || (vc && name.toLowerCase().includes(vc.toLowerCase()));
    txt += `${i + 1}. ${name}${isC ? ' (C)' : isVc ? ' (VC)' : ''}\n`;
  });
  return txt;
}

function formatAllTeamsAsText(teamsList, title = 'CRICKET AI TEAMS') {
  if (!Array.isArray(teamsList) || !teamsList.length) return 'No teams available.';
  let txt = `⚡ ${title} (${teamsList.length} TEAMS) ⚡\n`;
  txt += `Generated by Cricket AI Predictor\n`;
  txt += `═══════════════════════════\n\n`;

  teamsList.forEach((t, i) => {
    txt += `--- TEAM ${i + 1}: ${t.name || 'AI XI'} ---\n`;
    txt += formatSingleTeamAsText(t, i + 1);
    txt += `\n`;
  });
  return txt;
}

async function copyAllTeamsToClipboard(teamsList, title = 'CRICKET AI TEAMS') {
  const text = formatAllTeamsAsText(teamsList, title);
  try {
    await navigator.clipboard.writeText(text);
    alert(`✅ ${teamsList.length} Team(s) Copied to Clipboard!\nReady to paste in WhatsApp, Telegram, or Dream11.`);
  } catch (err) {
    const ta = document.createElement('textarea');
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand('copy');
    document.body.removeChild(ta);
    alert(`✅ ${teamsList.length} Team(s) Copied to Clipboard!`);
  }
}

function shareAllTeamsToWhatsApp(teamsList, title = 'CRICKET AI TEAMS') {
  const text = formatAllTeamsAsText(teamsList, title);
  const url = `https://api.whatsapp.com/send?text=${encodeURIComponent(text)}`;
  window.open(url, '_blank');
}

function downloadAllTeamsAsCSV(teamsList, filename = 'cricket_ai_teams.csv') {
  if (!Array.isArray(teamsList) || !teamsList.length) return;
  let csv = 'Team Number,Team Name,Match,Captain,Vice Captain,P1,P2,P3,P4,P5,P6,P7,P8,P9,P10,P11\n';

  teamsList.forEach((t, idx) => {
    let players = t.players;
    if (typeof players === 'string') { try { players = JSON.parse(players); } catch (e) { players = []; } }
    if (!Array.isArray(players)) players = [];
    const playerNames = players.map(p => typeof p === 'string' ? p : (p.name || p.player || 'Player'));
    while (playerNames.length < 11) playerNames.push('');

    const row = [
      idx + 1,
      `"${(t.name || '').replace(/"/g, '""')}"`,
      `"${(t.match_label || t.match || '').replace(/"/g, '""')}"`,
      `"${(t.captain || '').replace(/"/g, '""')}"`,
      `"${(t.vice_captain || t.viceCaptain || '').replace(/"/g, '""')}"`,
      ...playerNames.map(n => `"${n.replace(/"/g, '""')}"`),
    ];
    csv += row.join(',') + '\n';
  });

  const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
}

window.copySingleTeam = async function(teamObj) {
  const text = formatSingleTeamAsText(teamObj);
  try {
    await navigator.clipboard.writeText(text);
    alert('✅ Team XI Copied to Clipboard!');
  } catch(e) {
    alert(text);
  }
};

window.shareSingleTeam = function(teamObj) {
  const text = formatSingleTeamAsText(teamObj);
  window.open(`https://api.whatsapp.com/send?text=${encodeURIComponent(text)}`, '_blank');
};

function renderSavedTeamDetails(t, readOnly = false) {
  let players = t.players;
  if (typeof players === 'string') {
    try { players = JSON.parse(players); } catch (e) { players = []; }
  }
  if (!Array.isArray(players)) players = [];

  const capt = t.captain || t.captain_name || '';
  const vc = t.viceCaptain || t.vice_captain || '';
  const venue = t.venue || 'Venue Not Specified';
  const contest = (t.contestType || t.contest_type || 'grand_league').replace('_', ' ');

  if (!players.length) {
    return `<div style="padding:12px;color:var(--text3);font-size:13px">No player details saved for this team.</div>`;
  }

  const roles = smartExtractRolesAndPlayers(players, capt, vc);
  const singleTeamJson = JSON.stringify({ ...t, players, captain: capt, vice_captain: vc }).replace(/'/g, "&apos;").replace(/"/g, '&quot;');

  return `
    <div style="background:rgba(0,0,0,0.3);border-radius:12px;padding:14px;margin-top:10px;border:1px solid rgba(255,255,255,0.08)">
      <div class="row-between" style="margin-bottom:12px;border-bottom:1px solid rgba(255,255,255,0.06);padding-bottom:8px;flex-wrap:wrap;gap:8px">
        <span style="font-size:12px;color:var(--text3)">📍 ${esc(venue)} · 🏆 ${esc(contest)}</span>
        <div style="display:flex;align-items:center;gap:8px">
          <span style="font-size:12px;color:var(--text3);margin-right:4px">👑 C: <b style="color:#f59e0b">${esc(capt || '—')}</b> · VC: <b style="color:#8b5cf6">${esc(vc || '—')}</b></span>
          ${readOnly ? '' : `
            <button class="btn-multi-copy" style="font-size:11px;padding:4px 9px" onclick='window.copySingleTeam(${singleTeamJson})'>📋 Copy XI</button>
            <button class="btn-multi-share" style="font-size:11px;padding:4px 9px" onclick='window.shareSingleTeam(${singleTeamJson})'>💬 Share</button>
          `}
        </div>
      </div>
      <div class="team-side-by-side">
        <!-- Left Column: Squad & Player Names List -->
        <div class="team-players-side">
          <div style="font-size:13px;font-weight:700;color:var(--text);margin-bottom:10px;padding-bottom:6px;border-bottom:1px solid rgba(255,255,255,0.08);display:flex;align-items:center;justify-content:space-between">
            <span>📋 Playing XI Squad</span>
            <span style="font-size:11px;color:var(--text3)">11 Players</span>
          </div>
          ${Object.keys(roles).map(roleKey => {
            const list = sortPlayersForPitch(roles[roleKey], roleKey);
            if (!list.length) return '';
            return `
              <div style="margin-bottom:10px">
                <div class="pf-role-label" style="text-align:left;color:var(--purple);font-size:11px;margin-bottom:6px">${roleKey} (${list.length})</div>
                ${list.map(p => `
                  <div class="pi-item" style="padding:6px 10px;font-size:12px;margin-bottom:4px;background:rgba(255,255,255,0.03);border-radius:6px;display:flex;justify-content:space-between;align-items:center">
                    <span>
                      ${p.isCap ? '<b style="color:#f59e0b;margin-right:4px">[C]</b>' : ''}
                      ${p.isVc ? '<b style="color:#8b5cf6;margin-right:4px">[VC]</b>' : ''}
                      <b>${esc(p.name)}</b> ${p.team ? `<span style="color:var(--text3)">(${esc(p.team)})</span>` : ''}
                    </span>
                    <span style="color:var(--text3);font-weight:600">${fmtNum(p.credit, 1)} Cr</span>
                  </div>
                `).join('')}
              </div>
            `;
          }).join('')}
        </div>

        <!-- Right Column: Pitch Field Visualizer -->
        <div class="team-pitch-side">
          <div class="pitch-field">
            ${Object.keys(roles).map(roleKey => {
              const list = sortPlayersForPitch(roles[roleKey], roleKey);
              if (!list.length) return '';
              return `<div class="pitch-role-row pitch-role-${roleKey.toLowerCase()}">
                <div class="pf-role-label">${roleLabel(roleKey)}</div>
                <div class="pf-row">${list.map((p, pIdx) => {
                  const tag = p.isCap ? 'C' : p.isVc ? 'VC' : null;
                  const isDark = pIdx % 3 === 2;
                  return `<div class="pf-player">
                    <div class="pf-avatar" style="background:${colorForName(p.name)}">
                      ${initials(p.name)}
                      ${tag ? `<span class="pf-tag ${tag === 'VC' ? 'vc' : ''}">${tag}</span>` : ''}
                      <span class="pf-dt-tag">DT</span>
                    </div>
                    <div class="pf-name-box ${isDark ? 'dark' : ''}" title="${esc(p.name)}">${esc(shortPlayerName(p.name))}</div>
                    <div class="pf-subtext">${p.pts !== undefined ? fmtNum(p.pts, 0) + ' Pts' : fmtNum(p.credit || 8.5, 1) + ' Cr'}</div>
                  </div>`;
                }).join('')}</div>
              </div>`;
            }).join('')}
          </div>
        </div>
      </div>
    </div>
  `;
}

async function loadMyTeamsPage() {
  const loggedIn = !!state.currentUser;
  el('myTeamsLoginPrompt').style.display = loggedIn ? 'none' : 'block';
  el('userSectionLoggedIn').style.display = loggedIn ? 'block' : 'none';
  if (!loggedIn) return;

  const list = el('myTeamsList');
  list.innerHTML = loadingRow('Loading your teams…');
  try {
    const data = await apiGet('/teams');
    const teams = data.teams || [];
    setText('myTeamsCount', `${data.count !== undefined ? data.count : teams.length} saved`);
    if (!teams.length) { list.innerHTML = emptyHint('No saved teams yet — generate one on the AI Team Generator or Manual Builder page and click "Save This Team".'); return; }

    const toolbarHtml = `
      <div class="multi-team-toolbar">
        <div class="mt-title">⚡ 1-Click Multi-Team Actions (${teams.length} Teams)</div>
        <button class="btn-multi-copy" id="copyAllMyTeamsBtn">📋 Copy All (${teams.length})</button>
        <button class="btn-multi-share" id="shareAllMyTeamsBtn">💬 WhatsApp Share</button>
        <button class="btn-multi-download" id="downloadAllMyTeamsBtn">📥 Download CSV</button>
      </div>
    `;

    const cardsHtml = teams.map(t => {
      const isManual = (t.name || '').includes('(Manual)');
      const badge = isManual ? '<span class="powered-tag" style="background:rgba(139,92,246,0.2);color:#a78bfa;margin-left:6px">Manual</span>' : '<span class="powered-tag" style="background:rgba(34,197,94,0.2);color:#4ade80;margin-left:6px">AI Team</span>';
      return `
      <div class="card" style="margin-bottom:12px;padding:14px">
        <div class="row-between" style="align-items:center">
          <div class="dr-main">
            <div class="dr-title" style="font-size:15px;font-weight:600">${esc(safe(t.name, t.match_label || t.match))} ${badge}</div>
            <div class="dr-sub" style="margin-top:4px">${esc(safe(t.match_label || t.match, ''))} · C: <b>${esc(safe(t.captain, '—'))}</b> · VC: <b>${esc(safe(t.viceCaptain || t.vice_captain, '—'))}</b></div>
          </div>
          <div class="row-gap" style="align-items:center">
            <div class="dr-value" style="font-weight:700;color:var(--green);font-size:15px;margin-right:8px">${fmtNum(t.totalPoints || t.total_points, 0)} pts</div>
            <div class="dr-actions">
              <button class="dr-btn" data-view="${t.id}">👁️ View XI</button>
              <button class="dr-btn" data-rename="${t.id}">✏️ Rename</button>
              <button class="dr-btn danger" data-delete="${t.id}">🗑️ Delete</button>
            </div>
          </div>
        </div>
        <div id="savedTeamDetail_${t.id}" style="display:none">
          ${renderSavedTeamDetails(t)}
        </div>
      </div>`;
    }).join('');

    list.innerHTML = toolbarHtml + cardsHtml;

    el('copyAllMyTeamsBtn').addEventListener('click', () => copyAllTeamsToClipboard(teams, 'MY SAVED TEAMS'));
    el('shareAllMyTeamsBtn').addEventListener('click', () => shareAllTeamsToWhatsApp(teams, 'MY SAVED TEAMS'));
    el('downloadAllMyTeamsBtn').addEventListener('click', () => downloadAllTeamsAsCSV(teams, 'my_saved_teams.csv'));

    list.querySelectorAll('[data-view]').forEach(b => b.addEventListener('click', (e) => {
      e.stopPropagation();
      const id = b.dataset.view;
      const detailEl = el(`savedTeamDetail_${id}`);
      if (detailEl) {
        const isHidden = detailEl.style.display === 'none';
        detailEl.style.display = isHidden ? 'block' : 'none';
        b.textContent = isHidden ? '🙈 Hide XI' : '👁️ View XI';
      }
    }));

    list.querySelectorAll('[data-delete]').forEach(b => b.addEventListener('click', async (e) => {
      e.stopPropagation();
      if (!confirm('Delete this team?')) return;
      try { await apiDelete(`/teams/${b.dataset.delete}`); loadMyTeamsPage(); }
      catch (err) { alert(`Could not delete: ${err.message}`); }
    }));

    list.querySelectorAll('[data-rename]').forEach(b => b.addEventListener('click', async (e) => {
      e.stopPropagation();
      const name = prompt('New team name:');
      if (!name) return;
      try { await apiPatch(`/teams/${b.dataset.rename}`, { name }); loadMyTeamsPage(); }
      catch (err) { alert(`Could not rename: ${err.message}`); }
    }));
  } catch (e) {
    list.innerHTML = errorRow(e.message);
  }
}

/* ================================================================
   USER SECTION: Admin's Match Teams (subscription-gated)
================================================================= */
function timeUntil(iso) {
  if (!iso) return '—';
  const diffMs = new Date(iso).getTime() - Date.now();
  if (diffMs <= 0) return 'unlocking…';
  const mins = Math.round(diffMs / 60000);
  if (mins < 60) return `${mins}m`;
  const hrs = Math.floor(mins / 60);
  const remMins = mins % 60;
  if (hrs < 24) return `${hrs}h ${remMins}m`;
  const days = Math.floor(hrs / 24);
  return `${days}d ${hrs % 24}h`;
}

function renderAdminTeamCard(t, readOnly = false) {
  let players = t.players;
  if (typeof players === 'string') { try { players = JSON.parse(players); } catch (e) { players = []; } }
  if (!Array.isArray(players)) players = [];
  const detailPayload = {
    players: players.map(p => (typeof p === 'string') ? { name: p } : p),
    captain: t.captain, viceCaptain: t.vice_captain,
    venue: t.venue, contestType: t.platform,
    name: t.name || 'Admin Pick',
    match_label: t.match_label || `${t.team1 || ''} vs ${t.team2 || ''}`
  };
  const newBadge = isAdminTeamSeen(t.id) ? '' : '<span class="match-team-new-badge">Naya</span>';
  const updatedAt = t.updated_at ? new Date(t.updated_at).getTime() : 0;
  const createdAt = t.created_at ? new Date(t.created_at).getTime() : 0;
  const updatedBadge = updatedAt > createdAt + 1000
    ? '<span class="powered-tag" style="background:rgba(245,158,11,0.2);color:#fbbf24;margin-left:6px">Updated</span>'
    : '';
  return `
    <div class="card" style="margin-bottom:12px;padding:14px">
      <div class="row-between" style="align-items:center">
        <div class="dr-main">
          <div class="dr-title" style="font-size:15px;font-weight:600">${esc(safe(t.name, 'Admin Pick'))} <span class="powered-tag" style="background:rgba(212,175,55,0.2);color:#d4af37;margin-left:6px">🛡 Admin</span>${newBadge}${updatedBadge}</div>
          <div class="dr-sub" style="margin-top:4px">${esc(safe(t.match_label, `${t.team1 || ''} vs ${t.team2 || ''}`))} · C: <b>${esc(safe(t.captain, '—'))}</b> · VC: <b>${esc(safe(t.vice_captain, '—'))}</b></div>
          <div class="match-team-platform">${esc(safe(t.platform, 'Dream11'))}</div>
          ${t.notes ? `<div class="match-team-note"><b>Why this XI?</b> ${esc(t.notes)}</div>` : ''}
        </div>
        <div class="dr-actions">
          <button class="dr-btn" data-viewamt="${t.id}">👁️ View XI</button>
        </div>
      </div>
      <div id="adminTeamDetail_${t.id}" style="display:none">
        ${renderSavedTeamDetails(detailPayload, readOnly)}
      </div>
    </div>`;
}

function getAdminTeamSeenStorageKey() {
  const user = state.currentUser || {};
  const userKey = user.id || user.username || user.email || 'unknown';
  return `cricket_seen_admin_teams:${String(userKey)}`;
}

function isAdminTeamSeen(teamId) {
  try {
    const seenIds = JSON.parse(localStorage.getItem(getAdminTeamSeenStorageKey()) || '[]');
    return Array.isArray(seenIds) && seenIds.includes(String(teamId));
  } catch (error) {
    return false;
  }
}

function markAdminTeamSeen(teamId, button) {
  try {
    const storageKey = getAdminTeamSeenStorageKey();
    const storedIds = JSON.parse(localStorage.getItem(storageKey) || '[]');
    const seenIds = Array.isArray(storedIds) ? storedIds.map(String) : [];
    if (!seenIds.includes(String(teamId))) {
      seenIds.push(String(teamId));
      localStorage.setItem(storageKey, JSON.stringify(seenIds));
    }
  } catch (error) {
    console.warn('Could not save viewed match-team state:', error);
  }
  button.closest('.card')?.querySelector('.match-team-new-badge')?.remove();
}

function filteredAdminMatchTeams(teams) {
  const search = (el('adminTeamMatchSearch')?.value || '').trim().toLocaleLowerCase();
  const platform = (el('adminTeamPlatformFilter')?.value || '').trim().toLocaleLowerCase();
  return teams.filter(team => {
    const matchText = [team.match_label, team.team1, team.team2, team.name, team.platform]
      .filter(Boolean).join(' ').toLocaleLowerCase();
    const matchesSearch = !search || matchText.includes(search);
    const matchesPlatform = !platform || String(team.platform || 'Dream11').trim().toLocaleLowerCase() === platform;
    return matchesSearch && matchesPlatform;
  });
}

function renderAdminMatchTeamsForUser() {
  const unlocked = filteredAdminMatchTeams(loadedAdminMatchTeams.unlocked);
  const locked = filteredAdminMatchTeams(loadedAdminMatchTeams.locked);
  const past = filteredAdminMatchTeams(loadedAdminMatchTeams.past);
  const hasFilters = !!(el('adminTeamMatchSearch')?.value.trim() || el('adminTeamPlatformFilter')?.value);
  const unlockedBox = el('adminTeamsUnlockedBox');
  const lockedBox = el('adminTeamsLockedBox');
  const upcomingEmptyBox = el('adminTeamsUpcomingEmptyBox');
  const pastBox = el('adminTeamsPastBox');
  const pastEmptyBox = el('adminTeamsPastEmptyBox');
  const unlockedList = el('adminTeamsUnlockedList');
  const pastList = el('adminTeamsPastList');

  unlockedBox.style.display = unlocked.length ? 'block' : 'none';
  setText('adminTeamsUnlockedCount', `${unlocked.length}`);
  if (unlocked.length) {
    const toolbarHtml = `
      <div class="multi-team-toolbar">
        <div class="mt-title">⚡ 1-Click Multi-Team Actions (${unlocked.length} Admin Picks)</div>
        <button class="btn-multi-copy" id="copyAllAdminTeamsBtn">📋 Copy All (${unlocked.length})</button>
        <button class="btn-multi-share" id="shareAllAdminTeamsBtn">💬 WhatsApp Share</button>
        <button class="btn-multi-download" id="downloadAllAdminTeamsBtn">📥 Download CSV</button>
      </div>
    `;
    unlockedList.innerHTML = toolbarHtml + unlocked.map(renderAdminTeamCard).join('');
    el('copyAllAdminTeamsBtn').addEventListener('click', () => copyAllTeamsToClipboard(unlocked, 'ADMIN MATCH TEAMS'));
    el('shareAllAdminTeamsBtn').addEventListener('click', () => shareAllTeamsToWhatsApp(unlocked, 'ADMIN MATCH TEAMS'));
    el('downloadAllAdminTeamsBtn').addEventListener('click', () => downloadAllTeamsAsCSV(unlocked, 'admin_match_teams.csv'));
  } else {
    unlockedList.innerHTML = '';
  }

  lockedBox.style.display = locked.length ? 'block' : 'none';
  setText('adminTeamsLockedCount', `${locked.length}`);
  el('adminTeamsLockedList').innerHTML = locked.map(team => `
    <div class="card match-team-locked-card" style="margin-bottom:10px;padding:14px">
      <div class="row-between" style="align-items:center">
        <div class="dr-main">
          <div class="dr-title" style="font-size:14px;font-weight:600">${esc(safe(team.match_label, `${team.team1 || ''} vs ${team.team2 || ''}`))}${isAdminTeamSeen(team.id) ? '' : '<span class="match-team-new-badge">Naya</span>'}</div>
          <div class="dr-sub" style="margin-top:4px">${esc(safe(team.venue, ''))}</div>
          <div class="match-team-platform">${esc(safe(team.platform, 'Dream11'))}</div>
          ${team.notes ? `<div class="match-team-note"><b>Why this XI?</b> ${esc(team.notes)}</div>` : ''}
        </div>
        <span class="powered-tag match-team-unlock-tag">🔒 Unlocks in ${timeUntil(team.unlocks_at)}</span>
      </div>
    </div>`).join('');

  upcomingEmptyBox.style.display = unlocked.length ? 'none' : 'block';
  const upcomingMessage = hasFilters && !locked.length
    ? 'Is filter ya search se koi upcoming team nahi mili.'
    : locked.length
      ? `Abhi koi team unlock nahi hui. Agli team ${new Date(locked[0].unlocks_at).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' })} IST par unlock hogi.`
      : 'Abhi koi upcoming match team available nahi hai.';
  setText('adminTeamsUpcomingEmptyMessage', upcomingMessage);

  pastBox.style.display = past.length ? 'block' : 'none';
  setText('adminTeamsPastCount', `${past.length}`);
  pastList.innerHTML = past.map(team => renderAdminTeamCard(team, true)).join('');
  pastEmptyBox.style.display = past.length ? 'none' : 'block';
  setText('adminTeamsPastEmptyMessage', hasFilters
    ? 'Is filter ya search se koi past team nahi mili.'
    : 'Pichhle 7 din mein koi completed match team nahi hai.');

  [unlockedList, pastList].forEach(list => {
    list.querySelectorAll('[data-viewamt]').forEach(button => button.addEventListener('click', event => {
      event.stopPropagation();
      const teamId = button.dataset.viewamt;
      const detail = el(`adminTeamDetail_${teamId}`);
      const isHidden = detail.style.display === 'none';
      detail.style.display = isHidden ? 'block' : 'none';
      button.textContent = isHidden ? '🙈 Hide XI' : '👁️ View XI';
      if (isHidden) markAdminTeamSeen(teamId, button);
    }));
  });
}

async function loadAdminMatchTeamsForUser() {
  const noSub = el('adminTeamsNoSubBox');
  const content = el('adminTeamsContent');
  const unlockedBox = el('adminTeamsUnlockedBox');
  const lockedBox = el('adminTeamsLockedBox');
  const upcomingEmptyBox = el('adminTeamsUpcomingEmptyBox');
  const pastBox = el('adminTeamsPastBox');
  const pastEmptyBox = el('adminTeamsPastEmptyBox');
  const errorBox = el('adminTeamsErrorBox');
  [noSub, content, unlockedBox, lockedBox, upcomingEmptyBox, pastBox, pastEmptyBox, errorBox]
    .forEach(box => { box.style.display = 'none'; });

  try {
    const data = await apiGet('/user/match-teams');
    if (!data.has_active_subscription) {
      noSub.style.display = 'block';
      return;
    }
    content.style.display = 'block';
    loadedAdminMatchTeams = {
      unlocked: data.unlocked || [],
      locked: data.locked || [],
      past: data.past || [],
    };
    const allTeams = Object.values(loadedAdminMatchTeams).flat();
    const platforms = [...new Set(allTeams.map(team => String(team.platform || 'Dream11').trim()).filter(Boolean))]
      .sort((a, b) => a.localeCompare(b));
    const platformFilter = el('adminTeamPlatformFilter');
    const selectedPlatform = platformFilter.value;
    platformFilter.innerHTML = '<option value="">All platforms</option>' +
      platforms.map(value => `<option value="${esc(value)}">${esc(value)}</option>`).join('');
    if (platforms.includes(selectedPlatform)) platformFilter.value = selectedPlatform;
    renderAdminMatchTeamsForUser();

    switchMatchTeamTab(activeMatchTeamTab);
  } catch (e) {
    errorBox.style.display = 'block';
    errorBox.innerHTML = errorRow(e.message);
  }
}

async function loadMatchTeamsPage() {
  const loggedIn = !!state.currentUser;
  el('matchTeamsLoginPrompt').style.display = loggedIn ? 'none' : 'block';
  el('matchTeamsLoggedIn').style.display = loggedIn ? 'block' : 'none';
  if (!loggedIn) return;

  if (!matchTeamsRefreshTimer) {
    matchTeamsRefreshTimer = setInterval(() => {
      if (currentPage === 'matchteams' && state.currentUser) loadAdminMatchTeamsForUser();
    }, 30000);
  }
  await loadAdminMatchTeamsForUser();
}

/* ================================================================
   PAGE 9: SUBSCRIPTION
================================================================= */
// Backend currently only sells a single merged plan (see subscription.py
// PLAN_DISPLAY / PLAN_LIMITS). Keep this in sync with the backend — it is
// display-only; the real price/plan validity is enforced server-side in
// payment.py's PLAN_AMOUNT_PAISE.
const PLAN_CATALOG = [
  {
    id: 'free', name: 'Free', price: '₹0', period: '/forever',
    badge: 'Free plan',
    features: ['1 AI team generation per day', 'Cricket statistics and match analysis'],
  },
  {
    id: 'premium', name: 'Premium', price: '₹17', period: '/30 days',
    badge: '30-day access',
    features: ['Up to 999 team generations per India calendar day', 'Up to 40 teams per batch', 'Premium access for 30 days'],
  },
];

function setupSubscriptionPage() {
  el('subLoginBtn').addEventListener('click', () => goToPage('settings'));
}

async function loadSubscriptionPage() {
  const loggedIn = !!state.currentUser;
  el('subLoginPrompt').style.display = loggedIn ? 'none' : 'block';
  el('subBox').style.display = loggedIn ? 'block' : 'none';
  if (!loggedIn) return;

  const statusBox = el('subCurrentStatus');
  statusBox.innerHTML = loadingRow('Loading…');
  let currentPlan = null;
  try {
    const data = await apiGet(`/subscription/${encodeURIComponent(state.currentUser.id)}`);
    currentPlan = data.plan;
    const expiresSoon = data.plan !== 'free'
      && data.status === 'active'
      && data.expires_at
      && new Date(data.expires_at).getTime() > Date.now()
      && data.days_remaining !== null
      && data.days_remaining <= 3;
    statusBox.innerHTML = `
      <div class="pi-item"><span class="pi-ico">👑</span><span>Plan: <b>${esc(safe(data.plan, 'Free'))}</b></span></div>
      <div class="pi-item"><span class="pi-ico">📅</span><span>Status: ${esc(safe(data.status, 'inactive'))}${data.expires_at ? ' · Expires: ' + fmtDate(data.expires_at) : ''}</span></div>
      ${expiresSoon ? `<div class="card" style="margin-top:12px;border-color:#f59e0b"><div class="card-sub">Your Premium access expires in ${Math.max(0, data.days_remaining)} day(s). Renew now to avoid interruption.</div><button class="btn btn-generate" data-renew-soon style="width:auto;margin-top:8px">Renew Premium</button></div>` : ''}
    `;
  } catch (e) {
    statusBox.innerHTML = `<div class="pi-item"><span class="pi-ico">👑</span><span>Plan: <b>Free</b> (no active subscription)</span></div>`;
  }

  const grid = el('subPlansGrid');
  grid.innerHTML = PLAN_CATALOG.map(p => `
    <div class="plan-card ${currentPlan === p.id ? 'current' : ''}">
      <div class="plan-name">${p.name}</div>
      <div class="plan-price">${p.price}<span>${p.period}</span></div>
      ${p.badge ? `<div class="plan-badge">${esc(p.badge)}</div>` : ''}
      <ul class="plan-features">${p.features.map(f => `<li>✓ ${esc(f)}</li>`).join('')}</ul>
      ${p.id === 'free'
        ? `<button class="plan-btn" type="button" disabled>${currentPlan === 'free' ? 'Current Plan' : 'Free Plan'}</button>`
        : `<button class="plan-btn" data-plan="${p.id}">${currentPlan === p.id ? 'Renew Plan' : 'Pay & Activate'}</button>`}
    </div>`).join('');

  const renewSoonButton = statusBox.querySelector('[data-renew-soon]');
  if (renewSoonButton) {
    renewSoonButton.addEventListener('click', () => {
      grid.querySelector('[data-plan="premium"]')?.click();
    });
  }
  grid.querySelectorAll('[data-plan]').forEach(btn => btn.addEventListener('click', () => startCheckout(btn)));
}

/* ----------------------------------------------------------------
   Real Razorpay checkout flow:
     1. /payment/create-order  -> get a razorpay_order_id (server-priced)
     2. Razorpay Checkout widget -> user actually pays
     3. /payment/verify        -> HMAC-verified server-side, THEN activates
   No client-side call can activate a paid plan without step 3 succeeding.
------------------------------------------------------------------- */
async function startCheckout(btn) {
  const plan = btn.dataset.plan;
  if (typeof Razorpay === 'undefined') {
    alert('Payment widget failed to load. Check your connection and reload the page.');
    return;
  }

  btn.disabled = true;
  const originalLabel = btn.textContent;
  btn.textContent = 'Preparing checkout…';

  let order;
  try {
    order = await apiPost('/payment/create-order', { plan });
  } catch (e) {
    alert(`Could not start checkout: ${e.message}`);
    btn.disabled = false; btn.textContent = originalLabel;
    return;
  }

  btn.textContent = 'Waiting for payment…';

  const rzp = new Razorpay({
    key: order.razorpay_key_id,
    order_id: order.razorpay_order_id,
    amount: order.amount,
    currency: order.currency || 'INR',
    name: 'Cricket AI',
    description: order.description || `${order.plan_display?.name || plan} Plan`,
    theme: order.theme || { color: '#1a472a' },
    prefill: {
      name: state.currentUser.full_name || state.currentUser.username || '',
      email: state.currentUser.email || '',
      contact: state.currentUser.phone || '',
    },
    handler: async function (response) {
      btn.textContent = 'Verifying payment…';
      try {
        await apiPost('/payment/verify', {
          razorpay_order_id: response.razorpay_order_id,
          razorpay_payment_id: response.razorpay_payment_id,
          razorpay_signature: response.razorpay_signature,
        });
        alert('🎉 Payment successful! Your plan is now active.');
      } catch (e) {
        alert(`Payment went through but verification failed: ${e.message}\nContact support with order ID ${response.razorpay_order_id}.`);
      } finally {
        loadSubscriptionPage();
      }
    },
    modal: {
      ondismiss: function () {
        btn.disabled = false;
        btn.textContent = originalLabel;
      },
    },
  });

  rzp.on('payment.failed', function (response) {
    alert(`Payment failed: ${response.error?.description || 'Unknown error'}`);
    btn.disabled = false;
    btn.textContent = originalLabel;
  });

  rzp.open();
}

/* ================================================================
   PAGE 10: PAYMENT HISTORY
================================================================= */
function setupPaymentsPage() {
  el('paymentsLoginBtn').addEventListener('click', () => goToPage('settings'));
}

async function loadPaymentsPage() {
  const loggedIn = !!state.currentUser;
  el('paymentsLoginPrompt').style.display = loggedIn ? 'none' : 'block';
  el('paymentsBox').style.display = loggedIn ? 'block' : 'none';
  if (!loggedIn) return;

  const box = el('paymentsList');
  box.innerHTML = loadingRow('Loading…');
  try {
    const data = await apiGet(`/payment/history/${encodeURIComponent(state.currentUser.id)}`);
    const payments = data.payments || data.history || [];
    if (!payments.length) { box.innerHTML = emptyHint('No payments yet.'); return; }
    box.innerHTML = payments.map(p => `
      <div class="data-row" style="cursor:default">
        <div class="dr-main">
          <div class="dr-title">${esc(safe(p.plan, 'Plan'))} · ₹${safe(p.amount, '—')}</div>
          <div class="dr-sub">${fmtDate(p.created_at)} · Order: ${esc(safe(p.razorpay_order_id, '—'))}</div>
        </div>
        <div class="dr-value"><span class="badge-pill ${p.status === 'paid' || p.status === 'success' ? 'badge-green' : p.status === 'failed' ? 'badge-red' : 'badge-gold'}">${esc(safe(p.status, 'pending'))}</span></div>
      </div>`).join('');
  } catch (e) {
    box.innerHTML = errorRow(e.message);
  }
}

/* ================================================================
   PAGE 12: SETTINGS (Auth)
================================================================= */
function showAuthPanel(name) {
  document.querySelectorAll('#page-settings [data-authtab]').forEach(t => t.classList.remove('active'));
  const tab = document.querySelector(`#page-settings [data-authtab="${name}"]`);
  if (tab) tab.classList.add('active');
  ['login', 'register', 'otp', 'forgot', '2FA'].forEach(n => {
    const panel = el(`authPanel${n === '2FA' ? '2FA' : n[0].toUpperCase() + n.slice(1)}`);
    if (panel) panel.style.display = (n.toLowerCase() === name.toLowerCase()) ? 'flex' : 'none';
  });
  hideInlineError('authError');
}

function setupSettingsPage() {
  document.querySelectorAll('#page-settings [data-authtab]').forEach(tab => {
    tab.addEventListener('click', () => showAuthPanel(tab.dataset.authtab));
  });

  el('loginBtn').addEventListener('click', doLogin);
  el('authPanelRegister').addEventListener('submit', (event) => {
    event.preventDefault();
    doRegister();
  });
  el('otpRequestBtn').addEventListener('click', doOtpRequest);
  el('otpVerifyBtn').addEventListener('click', doOtpVerify);
  el('settingsLogoutBtn').addEventListener('click', doLogout);
  el('twoFaVerifyBtn').addEventListener('click', do2FAVerify);
  el('backToLoginFrom2FA').addEventListener('click', () => { state.pendingTwoFaToken = null; showAuthPanel('login'); });

  el('forgotPasswordLink').addEventListener('click', () => showAuthPanel('forgot'));
  el('backToLoginLink').addEventListener('click', () => showAuthPanel('login'));
  el('forgotSendOtpBtn').addEventListener('click', doForgotSendOtp);
  el('forgotResetBtn').addEventListener('click', doForgotReset);

  el('changePasswordBtn').addEventListener('click', doChangePassword);

  el('verifyEmailSendBtn').addEventListener('click', doVerifyEmailSend);
  el('verifyEmailConfirmBtn').addEventListener('click', doVerifyEmailConfirm);

  el('start2faBtn').addEventListener('click', doStart2FASetup);
  el('confirm2faEnableBtn').addEventListener('click', doConfirm2FAEnable);
  el('disable2faBtn').addEventListener('click', doDisable2FA);
  el('logoutAllBtn').addEventListener('click', doLogoutAllDevices);

  el('privacyExportBtn').addEventListener('click', doPrivacyExport);
  el('privacyDeactivateBtn').addEventListener('click', doPrivacyDeactivate);
  el('privacyDeleteAccountBtn').addEventListener('click', doPrivacyDeleteAccount);

  setupPasswordToggles();
  setupPasswordStrengthMeter('regPassword', 'regPwStrengthFill', 'regPwStrengthLabel');
  setupPasswordStrengthMeter('cpNewPassword', 'cpPwStrengthFill', 'cpPwStrengthLabel');

  initGoogleSignIn();
}

/* Eye-icon show/hide toggle — works for any input with a matching .pw-toggle-btn */
function setupPasswordToggles() {
  document.querySelectorAll('.pw-toggle-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      const input = el(btn.dataset.target);
      if (!input) return;
      const showing = input.type === 'password';
      input.type = showing ? 'text' : 'password';
      btn.classList.toggle('showing', showing);
      btn.textContent = showing ? '🙈' : '👁';
    });
  });
}

function toggleLandingPassword(inputId, button) {
  const input = el(inputId);
  if (!input) return;
  const showing = input.type === 'password';
  input.type = showing ? 'text' : 'password';
  button.textContent = showing ? '🙈' : '👁';
  button.setAttribute('aria-label', showing ? 'Hide password' : 'Show password');
}

/* Live password-strength meter — mirrors the backend rule (8+ chars, 1 letter, 1 number) */
function setupPasswordStrengthMeter(inputId, fillId, labelId) {
  const input = el(inputId), fill = el(fillId), label = el(labelId);
  if (!input || !fill || !label) return;
  input.addEventListener('input', () => {
    const v = input.value;
    fill.className = 'pw-strength-fill';
    if (!v) { label.textContent = ''; return; }
    const hasLetter = /[A-Za-z]/.test(v), hasNumber = /\d/.test(v), hasSpecial = /[^A-Za-z0-9]/.test(v);
    let score = 0;
    if (v.length >= 8) score++;
    if (hasLetter && hasNumber) score++;
    if (v.length >= 12 && hasSpecial) score++;
    if (score <= 1) { fill.classList.add('weak'); label.textContent = 'Weak — kam se kam 8 chars, 1 letter + 1 number chahiye'; }
    else if (score === 2) { fill.classList.add('medium'); label.textContent = 'Medium — thoda aur strong bana sakte ho'; }
    else { fill.classList.add('strong'); label.textContent = 'Strong password 💪'; }
  });
}

async function doLogin() {
  hideInlineError('authError');
  const identifier = el('loginIdentifier').value.trim();
  const password = el('loginPassword').value;
  if (!identifier || !password) { showInlineError('authError', 'Identifier and password required.'); return; }
  try {
    const data = await apiPost('/auth/login', { identifier, password });
    if (data.requires_2fa) {
      state.pendingTwoFaToken = data.two_fa_token;
      showAuthPanel('2FA');
      el('twoFaCode').value = '';
      el('twoFaCode').focus();
      return;
    }
    setTokens(data.access_token, data.refresh_token);
    state.currentUser = data.user;
    updateAuthUI();
    renderSettingsLoggedIn();
    goToPage(state.pendingPageAfterLogin || 'settings');
    state.pendingPageAfterLogin = null;
  } catch (e) {
    showInlineError('authError', e.message);
  }
}

async function do2FAVerify() {
  hideInlineError('authError');
  const code = el('twoFaCode').value.trim();
  if (!code) { showInlineError('authError', '6-digit code daalo.'); return; }
  if (!state.pendingTwoFaToken) { showInlineError('authError', '2FA session expire ho gaya — dobara login karo.'); showAuthPanel('login'); return; }
  try {
    const data = await apiPost('/auth/2fa/login-verify', { two_fa_token: state.pendingTwoFaToken, code });
    state.pendingTwoFaToken = null;
    setTokens(data.access_token, data.refresh_token);
    state.currentUser = data.user;
    updateAuthUI();
    renderSettingsLoggedIn();
    goToPage(state.pendingPageAfterLogin || 'settings');
    state.pendingPageAfterLogin = null;
  } catch (e) {
    showInlineError('authError', e.message);
  }
}

async function doRegister() {
  hideInlineError('authError');
  const button = el('registerBtn');
  const originalLabel = button.textContent;
  button.disabled = true;
  button.textContent = 'Creating account…';
  try {
    const data = await apiPost('/auth/register', {
      username: el('regUsername').value.trim(),
      email: el('regEmail').value.trim(),
      phone: el('regPhone').value.trim() || null,
      full_name: el('regFullName').value.trim(),
      password: el('regPassword').value,
      terms_accepted: el('regTermsAccepted').checked,
    });
    // Registration already returns a valid session.
    setTokens(data.access_token, data.refresh_token);
    state.currentUser = data.user;
    updateAuthUI();
    renderSettingsLoggedIn();
  } catch (e) {
    showInlineError('authError', e.message);
  } finally {
    button.disabled = false;
    button.textContent = originalLabel;
  }
}

async function doOtpRequest() {
  hideInlineError('authError');
  const email = el('otpEmail').value.trim();
  if (!email) { showInlineError('authError', 'Email required.'); return; }
  try {
    await apiPost('/auth/otp/request', { email });
    showInlineError('authError', '');
    el('authError').className = 'inline-success';
    showInlineError('authError', '✅ OTP sent — check your email.');
  } catch (e) {
    el('authError').className = 'inline-error';
    showInlineError('authError', e.message);
  }
}

async function doOtpVerify() {
  hideInlineError('authError');
  el('authError').className = 'inline-error';
  const email = el('otpEmail').value.trim();
  const otp = el('otpCode').value.trim();
  try {
    const data = await apiPost('/auth/otp/verify', { email, otp });
    setTokens(data.access_token, data.refresh_token);
    state.currentUser = data.user;
    updateAuthUI();
    renderSettingsLoggedIn();
  } catch (e) {
    showInlineError('authError', e.message);
  }
}

async function doForgotSendOtp() {
  hideInlineError('authError');
  el('authError').className = 'inline-error';
  const email = el('forgotEmail').value.trim();
  if (!email) { showInlineError('authError', 'Email required.'); return; }
  const btn = el('forgotSendOtpBtn');
  const original = btn.textContent;
  btn.disabled = true; btn.textContent = 'Sending…';
  try {
    const data = await apiPost('/auth/password/forgot', { email });
    el('forgotStep2').style.display = 'block';
    el('authError').className = 'inline-success';
    showInlineError('authError', `✅ ${data.message || 'Agar account exist karta hai, OTP bhej diya gaya hai.'}`);
  } catch (e) {
    showInlineError('authError', e.message);
  } finally {
    btn.disabled = false; btn.textContent = original;
  }
}

async function doForgotReset() {
  hideInlineError('authError');
  el('authError').className = 'inline-error';
  const email = el('forgotEmail').value.trim();
  const otp = el('forgotOtpCode').value.trim();
  const new_password = el('forgotNewPassword').value;
  if (!otp || !new_password) { showInlineError('authError', 'OTP aur naya password dono chahiye.'); return; }
  try {
    const data = await apiPost('/auth/password/reset', { email, otp, new_password });
    setTokens(data.access_token, data.refresh_token);
    state.currentUser = data.user;
    updateAuthUI();
    renderSettingsLoggedIn();
    el('forgotEmail').value = ''; el('forgotOtpCode').value = ''; el('forgotNewPassword').value = '';
    el('forgotStep2').style.display = 'none';
  } catch (e) {
    showInlineError('authError', e.message);
  }
}

async function doChangePassword() {
  hideInlineError('changePasswordMsg');
  el('changePasswordMsg').className = 'inline-error';
  const current_password = el('cpCurrentPassword').value;
  const new_password = el('cpNewPassword').value;
  if (!current_password || !new_password) {
    showInlineError('changePasswordMsg', 'Dono fields bharo.');
    return;
  }
  const btn = el('changePasswordBtn');
  const original = btn.textContent;
  btn.disabled = true; btn.textContent = 'Updating…';
  try {
    await apiPost('/auth/password/change', { current_password, new_password });
    el('changePasswordMsg').className = 'inline-success';
    showInlineError('changePasswordMsg', '✅ Password successfully update ho gaya.');
    el('cpCurrentPassword').value = ''; el('cpNewPassword').value = '';
    el('cpPwStrengthFill').className = 'pw-strength-fill'; el('cpPwStrengthLabel').textContent = '';
  } catch (e) {
    showInlineError('changePasswordMsg', e.message);
  } finally {
    btn.disabled = false; btn.textContent = original;
  }
}

async function doVerifyEmailSend() {
  hideInlineError('verifyEmailMsg');
  el('verifyEmailMsg').className = 'inline-error';
  const btn = el('verifyEmailSendBtn');
  const original = btn.textContent;
  btn.disabled = true; btn.textContent = 'Sending…';
  try {
    const data = await apiPost('/auth/verify/request');
    if (data.already_verified) {
      el('verifyEmailMsg').className = 'inline-success';
      showInlineError('verifyEmailMsg', '✅ Email already verified hai.');
      state.currentUser.email_verified = true;
      renderVerifyEmailBox();
      return;
    }
    el('verifyEmailStep2').style.display = 'block';
    el('verifyEmailMsg').className = 'inline-success';
    showInlineError('verifyEmailMsg', `✅ ${data.message || 'OTP bhej diya gaya hai — apna inbox check karo.'}`);
  } catch (e) {
    showInlineError('verifyEmailMsg', e.message);
  } finally {
    btn.disabled = false; btn.textContent = original;
  }
}

async function doVerifyEmailConfirm() {
  hideInlineError('verifyEmailMsg');
  el('verifyEmailMsg').className = 'inline-error';
  const otp = el('verifyEmailOtpCode').value.trim();
  if (!otp) { showInlineError('verifyEmailMsg', 'OTP daalo.'); return; }
  const btn = el('verifyEmailConfirmBtn');
  const original = btn.textContent;
  btn.disabled = true; btn.textContent = 'Verifying…';
  try {
    const user = await apiPost('/auth/verify/confirm', { otp });
    state.currentUser = { ...state.currentUser, ...user };
    el('verifyEmailOtpCode').value = '';
    el('verifyEmailMsg').className = 'inline-success';
    showInlineError('verifyEmailMsg', '✅ Email verify ho gaya!');
    renderSettingsLoggedIn();
  } catch (e) {
    showInlineError('verifyEmailMsg', e.message);
  } finally {
    btn.disabled = false; btn.textContent = original;
  }
}

function doLogout() {
  clearTokens();
  state.currentUser = null;
  state.authInProgress = false;
  updateAuthUI();
  el('settingsLoggedOut').style.display = 'block';
  el('settingsLoggedIn').style.display = 'none';
  currentPage = 'dashboard';
}

async function doPrivacyExport() {
  hideInlineError('privacyMsg');
  try {
    const data = await apiGet('/auth/me/data-export');
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `cricketai-my-data-${Date.now()}.json`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  } catch (e) {
    showInlineError('privacyMsg', e.message);
  }
}

async function doPrivacyDeactivate() {
  hideInlineError('privacyMsg');
  if (!confirm('Pakka apna account deactivate karna hai? Login block ho jaayega — reactivate karne ke liye support se contact karna hoga.')) return;
  try {
    await apiPost('/auth/me/deactivate', {});
    alert('Account deactivate ho gaya. Ab logout kar rahe hain.');
    doLogout();
  } catch (e) {
    showInlineError('privacyMsg', e.message);
  }
}

async function doPrivacyDeleteAccount() {
  hideInlineError('privacyMsg');
  const username = state.currentUser?.username || '';
  const confirmation = prompt(
    `This permanently deletes your account. Type your username (${username}) to continue:`,
  );
  if (confirmation === null) return;
  if (confirmation.trim().toLowerCase() !== username.toLowerCase()) {
    showInlineError('privacyMsg', 'Username did not match; the account was not deleted.');
    return;
  }
  if (!confirm(
    'Permanently delete your profile, 2FA, sessions, saved teams, and preferences? Your subscription will be cancelled. Payment records will be retained under an anonymized ID. This cannot be undone.',
  )) return;

  try {
    await apiDelete('/auth/me', { confirmation: confirmation.trim() });
    clearTokens();
    localStorage.removeItem('cricket_theme');
    state.currentUser = null;
    updateAuthUI();
    currentPage = 'dashboard';
    document.querySelectorAll('.page-view').forEach(page => {
      page.classList.toggle('active', page.id === 'page-dashboard');
    });
    setText('pageTitle', PAGE_TITLES.dashboard);
    alert('Account permanently deleted. Payment records were retained under an anonymized ID.');
  } catch (e) {
    showInlineError('privacyMsg', e.message);
  }
}

function renderSettingsLoggedIn() {
  const loggedIn = !!state.currentUser;
  el('settingsLoggedOut').style.display = loggedIn ? 'none' : 'block';
  el('settingsLoggedIn').style.display = loggedIn ? 'block' : 'none';
  el('changePasswordBox').style.display = loggedIn ? 'block' : 'none';
  el('verifyEmailBox').style.display = loggedIn ? 'block' : 'none';
  el('securityBox').style.display = loggedIn ? 'block' : 'none';
  el('sessionsBox').style.display = loggedIn ? 'block' : 'none';
  el('privacyBox').style.display = loggedIn ? 'block' : 'none';
  if (!loggedIn) return;
  const u = state.currentUser;
  el('profileBox').innerHTML = `
    <div class="pi-item"><span class="pi-ico">👤</span><span>${esc(u.full_name || u.username)} (@${esc(u.username)})</span></div>
    <div class="pi-item"><span class="pi-ico">✉️</span><span>${esc(u.email)}${u.phone ? ' · ' + esc(u.phone) : ''}
      ${u.email_verified ? '<span class="badge-verified">✅ Verified</span>' : '<span class="badge-unverified">⚠️ Not verified</span>'}</span></div>
    <div class="pi-item"><span class="pi-ico">🛡</span><span>Role: ${esc(u.role)} · Joined: ${fmtDate(u.created_at)}</span></div>
  `;
  renderVerifyEmailBox();
  renderSecurityBox();
}

function renderVerifyEmailBox() {
  const u = state.currentUser;
  if (!u) return;
  if (u.email_verified) {
    el('verifyEmailStatus').textContent = `✅ ${u.email} is verified.`;
    el('verifyEmailSendBtn').style.display = 'none';
    el('verifyEmailStep2').style.display = 'none';
  } else {
    el('verifyEmailStatus').textContent = `⚠️ ${u.email} is not verified yet. Verify to secure your account.`;
    el('verifyEmailSendBtn').style.display = 'inline-block';
  }
}

/* ---------------------------------------------------------------
   Security — Two-Factor Auth (TOTP) + "Where you're logged in"
--------------------------------------------------------------- */
function renderSecurityBox() {
  const u = state.currentUser;
  el('securityBox').style.display = u ? 'block' : 'none';
  el('sessionsBox').style.display = u ? 'block' : 'none';
  if (!u) return;

  el('twoFaOffState').style.display = (!u.two_factor_enabled && !state.twoFaSetup) ? 'block' : 'none';
  el('twoFaSetupState').style.display = (!u.two_factor_enabled && state.twoFaSetup) ? 'block' : 'none';
  el('twoFaOnState').style.display = u.two_factor_enabled ? 'block' : 'none';

  if (state.twoFaSetup) {
    el('twoFaSecretDisplay').textContent = `${state.twoFaSetup.secret}  (or open: ${state.twoFaSetup.otpauth_url})`;
  }
  loadSessions();
}

async function doStart2FASetup() {
  hideInlineError('twoFaMsg');
  try {
    const data = await apiPost('/auth/2fa/setup');
    state.twoFaSetup = data;
    renderSecurityBox();
  } catch (e) {
    showInlineError('twoFaMsg', e.message);
  }
}

async function doConfirm2FAEnable() {
  hideInlineError('twoFaMsg');
  const code = el('twoFaEnableCode').value.trim();
  if (!code) { showInlineError('twoFaMsg', '6-digit code daalo.'); return; }
  try {
    const user = await apiPost('/auth/2fa/enable', { code });
    state.currentUser = { ...state.currentUser, ...user };
    state.twoFaSetup = null;
    el('twoFaEnableCode').value = '';
    el('twoFaMsg').className = 'inline-success';
    showInlineError('twoFaMsg', '✅ 2FA enable ho gaya! Ab login pe authenticator code bhi maangega.');
    renderSecurityBox();
  } catch (e) {
    el('twoFaMsg').className = 'inline-error';
    showInlineError('twoFaMsg', e.message);
  }
}

async function doDisable2FA() {
  hideInlineError('twoFaMsg');
  el('twoFaMsg').className = 'inline-error';
  const password = el('disable2faPassword').value;
  if (!password) { showInlineError('twoFaMsg', 'Password daalo.'); return; }
  try {
    const user = await apiPost('/auth/2fa/disable', { password });
    state.currentUser = { ...state.currentUser, ...user };
    el('disable2faPassword').value = '';
    el('twoFaMsg').className = 'inline-success';
    showInlineError('twoFaMsg', '2FA disable kar diya gaya.');
    renderSecurityBox();
  } catch (e) {
    showInlineError('twoFaMsg', e.message);
  }
}

async function loadSessions() {
  hideInlineError('sessionsMsg');
  try {
    const data = await apiGet('/auth/sessions');
    const sessions = data.sessions || [];
    el('sessionsList').innerHTML = sessions.length ? sessions.map(s => `
      <div class="pi-item" data-session-id="${s.id}">
        <span class="pi-ico">💻</span>
        <span>
          <b>${esc(s.device_name)}</b>${s.ip_address ? ' · ' + esc(s.ip_address) : ''}<br>
          <span class="card-sub">Last active: ${fmtDate(s.last_used_at)}</span>
        </span>
        <button class="btn btn-outline-purple session-revoke-btn" data-session-id="${s.id}" style="width:auto;margin-left:auto">Log out</button>
      </div>
    `).join('') : emptyHint('Koi active session nahi mila.');
    document.querySelectorAll('.session-revoke-btn').forEach(btn => {
      btn.addEventListener('click', () => doRevokeSession(btn.dataset.sessionId));
    });
  } catch (e) {
    showInlineError('sessionsMsg', e.message);
  }
}

async function doRevokeSession(sessionId) {
  try {
    await apiPost(`/auth/sessions/${sessionId}/revoke`);
    loadSessions();
  } catch (e) {
    showInlineError('sessionsMsg', e.message);
  }
}

async function doLogoutAllDevices() {
  hideInlineError('sessionsMsg');
  try {
    await apiPost('/auth/logout-all');
    // Current device's tokens are invalidated too — send everyone back to login.
    clearTokens();
    state.currentUser = null;
    state.authInProgress = false;
    updateAuthUI();
  } catch (e) {
    showInlineError('sessionsMsg', e.message);
  }
}

/* ---------------------------------------------------------------
   Shared auth UI (topbar chip + login modal)
--------------------------------------------------------------- */
function updateAuthUI() {
  const loggedIn = !!state.currentUser;
  applyAuthGate();
  const signUpButton = el('topbarSignUpBtn');
  if (signUpButton) signUpButton.hidden = loggedIn;
  const nameLabel = el('userNameLabel'), planLabel = el('userPlanLabel'), avatar = el('userAvatar');
  if (loggedIn) {
    const u = state.currentUser;
    nameLabel.textContent = `Hello, ${u.full_name || u.username}`;
    planLabel.textContent = u.role === 'admin' ? 'Admin' : 'Fantasy Manager';
    avatar.textContent = initials(u.full_name || u.username);
  } else {
    nameLabel.textContent = 'Guest';
    planLabel.textContent = 'Tap to login';
    avatar.textContent = '?';
  }
  renderSettingsLoggedIn();
}

// Pages that require login — public pages are always accessible
const AUTH_REQUIRED_PAGES = new Set(['myteams', 'matchteams', 'subscription', 'payments']);

function applyAuthGate() {
  const loggedIn = !!state.currentUser;
  const landing = el('landingScreen');
  const appShell = el('appShell');
  // Always show appShell so public pages (dashboard, stats, venue etc.) are visible.
  // Landing screen is only shown if the user is NOT logged in AND NOT in authInProgress
  // AND is NOT already viewing the app shell (i.e. first visit with no token stored).
  // We hide landing as soon as app data loads regardless of login state.
  if (landing) landing.style.display = 'none';
  if (appShell) appShell.style.display = 'flex';
}

function openAuthPage(mode = 'login') {
  state.authInProgress = true;
  applyAuthGate();
  goToPage('settings');
  showAuthPanel(mode);
  document.getElementById('settingsLoggedOut')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function openLoginModal() {
  el('loginModalOverlay').classList.add('open');
  showModalOtpStep();
}
function closeLoginModal() {
  el('loginModalOverlay').classList.remove('open');
  hideInlineError('modalAuthError');
  hideInlineError('modalOtpError');
  showModalLoginStep();
}
function showModalLoginStep() {
  el('modalLoginStep').style.display = 'block';
  el('modalOtpStep').style.display = 'none';
  el('modalTwoFaStep').style.display = 'none';
  state.pendingTwoFaToken = null;
}
function showModalOtpStep() {
  hideInlineError('modalAuthError');
  hideInlineError('modalOtpError');
  el('modalLoginStep').style.display = 'none';
  el('modalTwoFaStep').style.display = 'none';
  el('modalOtpStep').style.display = 'block';
  el('modalOtpCodeGroup').style.display = 'none';
  el('modalOtpVerifyBtn').style.display = 'none';
  el('modalOtpEmail').focus();
}
async function requestModalOtp() {
  hideInlineError('modalOtpError');
  const email = el('modalOtpEmail').value.trim();
  if (!email) {
    showInlineError('modalOtpError', 'Email required.');
    return;
  }
  const button = el('modalOtpRequestBtn');
  button.disabled = true;
  try {
    const result = await apiPost('/auth/otp/request', { email });
    el('modalOtpCodeGroup').style.display = 'block';
    el('modalOtpVerifyBtn').style.display = 'inline-flex';
    el('modalOtpError').className = 'inline-success';
    showInlineError('modalOtpError', result.message || 'OTP sent. Check your email.');
    el('modalOtpCode').focus();
  } catch (error) {
    el('modalOtpError').className = 'inline-error';
    showInlineError('modalOtpError', error.message);
  } finally {
    button.disabled = false;
  }
}
async function verifyModalOtp() {
  hideInlineError('modalOtpError');
  const email = el('modalOtpEmail').value.trim();
  const otp = el('modalOtpCode').value.trim();
  if (!email || !otp) {
    showInlineError('modalOtpError', 'Email and OTP are required.');
    return;
  }
  const button = el('modalOtpVerifyBtn');
  button.disabled = true;
  try {
    const data = await apiPost('/auth/otp/verify', { email, otp });
    setTokens(data.access_token, data.refresh_token);
    state.currentUser = data.user;
    state.authInProgress = false;
    closeLoginModal();
    updateAuthUI();
    const nextPage = state.pendingPageAfterLogin;
    state.pendingPageAfterLogin = null;
    if (nextPage) goToPage(nextPage);
    else refreshCurrentPage();
  } catch (error) {
    el('modalOtpError').className = 'inline-error';
    showInlineError('modalOtpError', error.message);
  } finally {
    button.disabled = false;
  }
}
function showModalTwoFaStep() {
  el('modalLoginStep').style.display = 'none';
  el('modalOtpStep').style.display = 'none';
  el('modalTwoFaStep').style.display = 'block';
  el('modalTwoFaCode').value = '';
  el('modalTwoFaCode').focus();
}

/* ---------------------------------------------------------------
   AI Explainability — "why this prediction" card
   Never show a bare predicted-points number: pair it with confidence
   and a plain-language reasons checklist.
--------------------------------------------------------------- */
function openExplainCard(playerName, team, breakdown) {
  const b = breakdown || {};
  const pts = b.predicted_points !== undefined ? b.predicted_points : '—';
  const conf = b.confidence_pct !== undefined ? `${fmtNum(b.confidence_pct, 0)}%` : '—';
  const reasons = Array.isArray(b.reasons) && b.reasons.length ? b.reasons : ['No explanation data available yet.'];
  const risk = b.risk_label || '';

  const av = el('explainAvatar');
  av.textContent = initials(playerName);
  av.style.background = colorForName(playerName);
  setText('explainName', playerName || 'Player');
  setText('explainSub', team || '');
  setText('explainPts', pts);
  setText('explainConf', conf);
  el('explainReasons').innerHTML = reasons.map(r => `
    <div class="explain-reason-row"><span class="explain-reason-check">✓</span><span>${esc(r)}</span></div>
  `).join('');
  const performance = el('explainPerformance');
  if (performance) {
    const profile = b.profile || {};
    const recent = profile.recent_form || {};
    const batting = recent.batting || {};
    const bowling = recent.bowling || {};
    const fielding = recent.fielding || {};
    const venue = (profile.venue_record || [])[0] || {};
    const pitch = (profile.pitch_record || [])[0] || {};
    const cells = [
      ['Last 5/10', recent.matches ? `${recent.matches} matches` : '—'],
      ['Bat avg / SR', `${safe(batting.average)} / ${safe(batting.strike_rate)}`],
      ['Wickets / economy', `${safe(bowling.wickets)} / ${safe(bowling.economy)}`],
      ['Fielding pts', safe(fielding.fantasy_points, '0')],
      ['Best venue', safe(venue.venue, '—')],
      ['Pitch record', pitch.pitch_type ? `${pitch.pitch_type}: ${safe(pitch.avg_fantasy_pts)} pts` : '—'],
    ];
    performance.innerHTML = cells.map(([label, value]) => `<div class="player-analysis-cell"><span>${esc(label)}</span><b>${esc(value)}</b></div>`).join('');
  }
  const tag = el('explainRiskTag');
  if (risk) { tag.textContent = `${risk} RISK`; tag.className = `explain-risk-tag ${risk}`; tag.style.display = 'inline-block'; }
  else { tag.style.display = 'none'; }

  el('explainModalOverlay').classList.add('open');
}
function closeExplainCard() {
  el('explainModalOverlay').classList.remove('open');
}
async function openExplainCardForPlayer(playerName, team) {
  // Used where we only have a player name (e.g. top players list) — fetch
  // a fresh single-player prediction + explanation from the backend.
  openExplainCard(playerName, team, { reasons: ['Loading…'] });
  try {
    const [prediction, profile] = await Promise.all([
      apiPost(`/predict/player?player_name=${encodeURIComponent(playerName)}`),
      apiGet(`/players/${encodeURIComponent(playerName)}/profile?last_n=10`),
    ]);
    openExplainCard(playerName, team, { ...(prediction.explanation || {}), profile });
  } catch (e) {
    openExplainCard(playerName, team, { reasons: ['Could not load explanation right now.'] });
  }
}
function setupExplainModal() {
  el('explainModalClose').addEventListener('click', closeExplainCard);
  el('explainModalOverlay').addEventListener('click', (e) => { if (e.target.id === 'explainModalOverlay') closeExplainCard(); });
}

function setupPlayerIntelModal() {
  const closeBtn = el('playerIntelModalClose');
  const overlay = el('playerIntelModalOverlay');
  if (closeBtn) closeBtn.addEventListener('click', () => { if (overlay) overlay.style.display = 'none'; });
  if (overlay) overlay.addEventListener('click', (e) => { if (e.target.id === 'playerIntelModalOverlay') overlay.style.display = 'none'; });
}

function setupChatAssistant() {
  const panel = el('chatPanel');
  const fab = el('chatFabBtn');
  const closeBtn = el('chatCloseBtn');
  const clearBtn = el('chatClearBtn');
  const languageSelect = el('chatLanguageSelect');
  const messages = el('chatMessages');
  const input = el('chatInput');
  const sendBtn = el('chatSendBtn');
  if (!panel || !fab || !closeBtn || !clearBtn || !languageSelect || !messages || !input || !sendBtn) return;

  let context = {};
  let sending = false;
  let language = 'hinglish';
  try {
    language = localStorage.getItem('cricketai_chat_language') === 'en' ? 'en' : 'hinglish';
  } catch (error) {
    console.warn('Could not restore the assistant language preference.', error);
  }
  languageSelect.value = language;

  function welcomeMessage() {
    return language === 'en'
      ? 'Hello! 👋 I can help with fantasy cricket. Ask me about captain picks, teams, venues, or player form.'
      : 'Namaste! 👋 Main tumhari fantasy team banane mein madad kar sakta hoon. Kuch bhi pucho — jaise "MI vs CSK captain kaun banau?"';
  }

  function setOpen(open) {
    panel.classList.toggle('open', open);
    panel.setAttribute('aria-hidden', String(!open));
    fab.setAttribute('aria-expanded', String(open));
    if (open) input.focus();
    else fab.focus();
  }

  function appendMessage(text, className) {
    const message = document.createElement('div');
    message.className = `chat-msg ${className}`;
    message.textContent = text;
    messages.appendChild(message);
    messages.scrollTop = messages.scrollHeight;
    return message;
  }

  function clearConversation() {
    if (sending) return;
    context = {};
    input.value = '';
    messages.replaceChildren();
    appendMessage(welcomeMessage(), 'chat-msg-bot');
  }

  async function sendMessage() {
    const message = input.value.trim();
    if (!message || sending) return;

    sending = true;
    input.value = '';
    input.disabled = true;
    sendBtn.disabled = true;
    clearBtn.disabled = true;
    appendMessage(message, 'chat-msg-user');
    const pending = appendMessage(language === 'en' ? 'Thinking…' : 'Soch raha hoon…', 'chat-msg-bot');

    try {
      const result = await apiPost('/chat', { message, context, language });
      if (!result || typeof result.reply !== 'string' || !result.reply.trim()) {
        throw new Error('Assistant returned an empty response.');
      }
      if (result.context && typeof result.context === 'object') context = result.context;
      pending.remove();
      appendMessage(
        result.reply,
        result.translation_available === false ? 'chat-msg-error' : 'chat-msg-bot'
      );
    } catch (error) {
      pending.remove();
      appendMessage(`Reply nahi mil paaya: ${error.message}`, 'chat-msg-error');
    } finally {
      sending = false;
      input.disabled = false;
      sendBtn.disabled = false;
      clearBtn.disabled = false;
      input.focus();
    }
  }

  fab.addEventListener('click', () => setOpen(!panel.classList.contains('open')));
  closeBtn.addEventListener('click', () => setOpen(false));
  clearBtn.addEventListener('click', clearConversation);
  languageSelect.addEventListener('change', () => {
    language = languageSelect.value === 'en' ? 'en' : 'hinglish';
    try {
      localStorage.setItem('cricketai_chat_language', language);
    } catch (error) {
      console.warn('Could not save the assistant language preference.', error);
    }
    input.placeholder = language === 'en' ? 'Ask a cricket question…' : 'Apna sawaal type karo…';
    if (messages.childElementCount === 1 && messages.firstElementChild?.classList.contains('chat-msg-bot')) {
      messages.firstElementChild.textContent = welcomeMessage();
    }
  });
  input.placeholder = language === 'en' ? 'Ask a cricket question…' : 'Apna sawaal type karo…';
  sendBtn.addEventListener('click', sendMessage);
  input.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      sendMessage();
    }
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && panel.classList.contains('open')) setOpen(false);
  });
}

/* ---------------------------------------------------------------
   Google Login ("Sign in with Google" — Google Identity Services)
   Set window.CRICKET_GOOGLE_CLIENT_ID before script.js loads (same
   pattern as window.CRICKET_API_BASE) to enable this. If unset, the
   buttons stay hidden and everyone just uses password/OTP login.
--------------------------------------------------------------- */
async function initGoogleSignIn() {
  let clientId = (typeof window !== 'undefined' && window.CRICKET_GOOGLE_CLIENT_ID) || '';
  if (!clientId) {
    try {
      const publicConfig = await apiGet('/public-config');
      clientId = publicConfig.google_client_id || '';
      if (typeof window !== 'undefined') window.CRICKET_GOOGLE_CLIENT_ID = clientId;
    } catch (error) {
      console.warn('Google Sign-In configuration unavailable:', error.message);
      return;
    }
  }
  if (!clientId) {
    document.querySelectorAll('.google-fallback-btn').forEach(button => {
      button.addEventListener('click', () => {
        const form = button.closest('form');
        const errorId = form?.id === 'landingSignUpForm' ? 'landingRegisterError' : 'landingLoginError';
        showInlineError(errorId, 'Google Sign-In configure nahi hai. Backend .env mein GOOGLE_CLIENT_ID set karke restart karo.');
      }, { once: true });
    });
    return;
  }
  if (typeof google === 'undefined' || !google.accounts || !google.accounts.id) {
    // GSI script may still be loading — retry shortly.
    setTimeout(initGoogleSignIn, 300);
    return;
  }
  google.accounts.id.initialize({
    client_id: clientId,
    callback: handleGoogleCredentialResponse,
  });

  const settingsBtn = el('googleSignInBtn');
  const modalBtn = el('modalGoogleSignInBtn');
  const landingButtons = [el('landingGoogleSignInBtn'), el('landingGoogleSignUpBtn')].filter(Boolean);
  landingButtons.forEach(button => {
    button.innerHTML = '';
    google.accounts.id.renderButton(button, { theme: 'outline', size: 'large', width: 120, text: 'continue_with' });
  });
  if (settingsBtn) {
    settingsBtn.style.display = 'block';
    el('googleAuthDivider').style.display = 'block';
    google.accounts.id.renderButton(settingsBtn, { theme: 'outline', size: 'large', width: 280 });
  }
  if (modalBtn) {
    modalBtn.style.display = 'block';
    el('modalGoogleDivider').style.display = 'block';
    google.accounts.id.renderButton(modalBtn, { theme: 'outline', size: 'large', width: 280 });
  }
}

async function handleGoogleCredentialResponse(response) {
  const errorTargets = ['authError', 'modalAuthError'].filter(id => el(id));
  try {
    const termsAccepted = [...document.querySelectorAll('.google-terms-accepted')].some(input => input.checked);
    const data = await apiPost('/auth/google', {
      id_token: response.credential,
      terms_accepted: termsAccepted,
    });
    setTokens(data.access_token, data.refresh_token);
    state.currentUser = data.user;
    updateAuthUI();
    closeLoginModal();
    goToPage(state.pendingPageAfterLogin || 'settings');
    state.pendingPageAfterLogin = null;
    refreshCurrentPage();
  } catch (e) {
    errorTargets.forEach(id => showInlineError(id, e.message));
  }
}

function setupAuthChrome() {
  el('topbarSignUpBtn')?.addEventListener('click', () => openAuthPage('register'));
  el('userChip').addEventListener('click', () => {
    if (state.currentUser) { goToPage('settings'); }
    else { openLoginModal(); }
  });
  el('loginModalClose').addEventListener('click', closeLoginModal);
  el('loginModalOverlay').addEventListener('click', (e) => { if (e.target.id === 'loginModalOverlay') closeLoginModal(); });
  el('modalSignInBtn').addEventListener('click', () => {
    el('modalSignInBtn').classList.add('active');
    el('modalSignUpBtn').classList.remove('active');
    el('modalIdentifier').focus();
  });
  el('modalSignUpBtn').addEventListener('click', () => {
    closeLoginModal();
    openAuthPage('register');
  });
  el('modalLoginBtn').addEventListener('click', async () => {
    hideInlineError('modalAuthError');
    const identifier = el('modalIdentifier').value.trim();
    const password = el('modalPassword').value;
    if (!identifier || !password) { showInlineError('modalAuthError', 'Identifier and password required.'); return; }
    try {
      const data = await apiPost('/auth/login', { identifier, password });
      if (data.requires_2fa) {
        state.pendingTwoFaToken = data.two_fa_token;
        showModalTwoFaStep();
        return;
      }
      setTokens(data.access_token, data.refresh_token);
      state.currentUser = data.user;
      updateAuthUI();
      closeLoginModal();
      // refresh whichever gated page is currently active
      refreshCurrentPage();
    } catch (e) {
      showInlineError('modalAuthError', e.message);
    }
  });
  el('modalTwoFaVerifyBtn').addEventListener('click', async () => {
    hideInlineError('modalTwoFaError');
    const code = el('modalTwoFaCode').value.trim();
    if (!code) { showInlineError('modalTwoFaError', '6-digit code daalo.'); return; }
    if (!state.pendingTwoFaToken) { showInlineError('modalTwoFaError', 'Session expire ho gaya — dobara login karo.'); showModalLoginStep(); return; }
    try {
      const data = await apiPost('/auth/2fa/login-verify', { two_fa_token: state.pendingTwoFaToken, code });
      state.pendingTwoFaToken = null;
      setTokens(data.access_token, data.refresh_token);
      state.currentUser = data.user;
      updateAuthUI();
      closeLoginModal();
      refreshCurrentPage();
    } catch (e) {
      showInlineError('modalTwoFaError', e.message);
    }
  });
  el('modalBackToLoginFrom2FA').addEventListener('click', showModalLoginStep);
  el('modalForgotLink').addEventListener('click', () => {
    closeLoginModal();
    openAuthPage('forgot');
  });
  el('modalOtpLink').addEventListener('click', showModalOtpStep);
  el('modalBackToLoginFromOtp').addEventListener('click', showModalLoginStep);
  el('modalOtpRequestBtn').addEventListener('click', requestModalOtp);
  el('modalOtpVerifyBtn').addEventListener('click', verifyModalOtp);

  ['sidebarUpgradeBtn', 'topbarUpgradeBtn'].forEach(id => {
    const b = el(id);
    if (b) b.addEventListener('click', () => goToPage('subscription'));
  });
}

/* ---------------------------------------------------------------
   Router — sidebar nav switches between page-views
--------------------------------------------------------------- */
const PAGE_TITLES = {
  dashboard: 'Dashboard',
  generator: 'AI Team Generator',
  manual: 'Manual Team Builder',
  live: 'Live Matches',
  stats: 'Player Stats',
  analysis: 'Match Analysis',
  venue: 'Venue Analysis',
  rankings: 'Rankings',
  myteams: 'My Teams',
  matchteams: 'Match Teams',
  subscription: 'Subscription',
  payments: 'Payment History',
  admin: 'Admin Panel',
  settings: 'Settings',
};

let currentPage = 'dashboard';

function goToPage(page) {
  if (page === 'logout') { doLogout(); return; }
  // Only block auth-required pages (personal data) — public pages are always accessible
  if (!state.currentUser && AUTH_REQUIRED_PAGES.has(page)) {
    state.pendingPageAfterLogin = page;
    openLoginModal();
    return;
  }
  currentPage = page;
  document.querySelectorAll('.side-link').forEach(l => l.classList.toggle('active', l.dataset.page === page));
  document.querySelectorAll('.page-view').forEach(p => p.classList.toggle('active', p.id === `page-${page}`));
  setText('pageTitle', PAGE_TITLES[page] || page);
  el('sidebar').classList.remove('open');
  el('sidebarScrim').classList.remove('open');
  loadPageData(page);
}

function refreshCurrentPage() { loadPageData(currentPage); }

const pageLoadedOnce = new Set();
function loadPageData(page) {
  // Gated pages need a fresh render every time auth state might have changed
  if (page === 'myteams') { loadMyTeamsPage(); return; }
  if (page === 'matchteams') { loadMatchTeamsPage(); return; }
  if (page === 'subscription') { loadSubscriptionPage(); return; }
  if (page === 'payments') { loadPaymentsPage(); return; }
  if (page === 'settings') { renderSettingsLoggedIn(); return; }

  if (pageLoadedOnce.has(page)) return;
  pageLoadedOnce.add(page);

  if (page === 'analysis') { loadAnalysisTab('powerplay'); }
  if (page === 'insights') { loadInsightsTab('differential'); }
  // generator / live / stats / venue / rankings are lazy: user triggers loads via buttons.
  // venue page pre-renders its list once teams/venues are ready.
}

function setupNav() {
  document.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-page]');
    if (btn && btn.dataset.page) {
      e.preventDefault();
      goToPage(btn.dataset.page);
    }
  });
}

function setupLandingAuth() {
  const signIn = el('landingSignInBtn');
  const signUp = el('landingSignUpBtn');
  const primary = el('landingPrimaryBtn');
  const forgot = el('landingForgotBtn');
  if (signIn) signIn.addEventListener('click', openLoginModal);
  if (primary) primary.addEventListener('click', openLoginModal);
  if (signUp) signUp.addEventListener('click', () => openAuthPage('register'));
  if (forgot) forgot.addEventListener('click', () => openAuthPage('forgot'));
  const signInCard = el('landingSignInForm');
  const signUpCard = el('landingSignUpForm');
  const showMobileAuth = (mode) => {
    if (!signInCard || !signUpCard || window.innerWidth > 760) return;
    signInCard.style.display = mode === 'signin' ? 'flex' : 'none';
    signUpCard.style.display = mode === 'signup' ? 'flex' : 'none';
    document.querySelectorAll('.auth-mode-switch button').forEach(button => {
      const isSignIn = button.id.includes('SignIn');
      button.classList.toggle('active', mode === (isSignIn ? 'signin' : 'signup'));
    });
    window.scrollTo({ top: 0, behavior: 'smooth' });
  };
  ['authModeSignIn', 'authModeSignInRight'].forEach(id => el(id)?.addEventListener('click', () => showMobileAuth('signin')));
  ['authModeSignUp', 'authModeSignUpRight'].forEach(id => el(id)?.addEventListener('click', () => showMobileAuth('signup')));
  if (window.innerWidth <= 760) showMobileAuth('signin');
  const signInForm = el('landingSignInForm');
  const signUpForm = el('landingSignUpForm');
  const cardSignUp = el('landingCardSignUpBtn');
  const cardSignIn = el('landingCardSignInBtn');
  if (cardSignUp) cardSignUp.addEventListener('click', () => { el('landingSignUpForm')?.scrollIntoView({ behavior: 'smooth', block: 'center' }); });
  if (cardSignIn) cardSignIn.addEventListener('click', () => { el('landingSignInForm')?.scrollIntoView({ behavior: 'smooth', block: 'center' }); });
  if (signInForm) signInForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    hideInlineError('landingLoginError');
    try {
      const data = await apiPost('/auth/login', {
        identifier: el('landingLoginIdentifier').value.trim(),
        password: el('landingLoginPassword').value,
      });
      if (data.requires_2fa) {
        state.pendingTwoFaToken = data.two_fa_token;
        openLoginModal();
        showModalTwoFaStep();
        return;
      }
      setTokens(data.access_token, data.refresh_token);
      state.currentUser = data.user;
      state.authInProgress = false;
      updateAuthUI();
    } catch (error) {
      showInlineError('landingLoginError', error.message);
    }
  });
  if (signUpForm) signUpForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    hideInlineError('landingRegisterError');
    try {
      const username = el('landingRegUsername').value.trim();
      const password = el('landingRegPassword').value;
      const data = await apiPost('/auth/register', {
        username,
        email: el('landingRegEmail').value.trim(),
        full_name: el('landingRegName').value.trim(),
        phone: null,
        password,
        terms_accepted: el('landingTermsAccepted').checked,
      });
      setTokens(data.access_token, data.refresh_token);
      state.currentUser = data.user;
      state.authInProgress = false;
      updateAuthUI();
    } catch (error) {
      showInlineError('landingRegisterError', error.message);
    }
  });
}

function initThemeManager() {
  const toggleBtn = document.getElementById('themeToggleBtn');
  const themeOptDark = document.getElementById('themeOptDark');
  const themeOptLight = document.getElementById('themeOptLight');

  function getTheme() {
    try {
      return localStorage.getItem('cricket_theme') === 'dark' ? 'dark' : 'light';
    } catch (e) {
      return 'light';
    }
  }
  function applyTheme(theme, save = true) {
    const resolved = theme === 'dark' ? 'dark' : 'light';
    document.documentElement.setAttribute('data-theme', resolved);
    if (save) {
      try { localStorage.setItem('cricket_theme', resolved); } catch(e) {}
    }
    if (toggleBtn) {
      toggleBtn.innerHTML = theme === 'light' ? '🌙' : '☀️';
      toggleBtn.title = theme === 'light' ? 'Switch to Dark Mode' : 'Switch to Light Mode';
    }
    if (themeOptDark && themeOptLight) {
      if (theme === 'light') {
        themeOptDark.classList.remove('active');
        themeOptLight.classList.add('active');
      } else {
        themeOptLight.classList.remove('active');
        themeOptDark.classList.add('active');
      }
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

  if (themeOptDark) {
    themeOptDark.addEventListener('click', () => applyTheme('dark', true));
  }
  if (themeOptLight) {
    themeOptLight.addEventListener('click', () => applyTheme('light', true));
  }
}

document.addEventListener('DOMContentLoaded', () => {
  if (!getToken()) {
    if ('scrollRestoration' in history) history.scrollRestoration = 'manual';
    window.scrollTo(0, 0);
  }
  initThemeManager();
  setupNav();
  setupGenerator();
  setupGeneratorPage();
  setupManualBuilder();
  setupLivePage();
  setupStatsPage();
  setupAnalysisPage();
  setupVenuePage();
  setupInsightsPage();
  setupH2HPage();
  setupRankingsPage();
  setupMyTeamsPage();
  setupMatchTeamsPage();
  setupSubscriptionPage();
  setupPaymentsPage();
  setupSettingsPage();
  setupAuthChrome();
  setupLandingAuth();
  setupExplainModal();
  setupPlayerIntelModal();
  setupChatAssistant();
  setupBacktestModal();
  setupAllVenueAutocompletes();
  setupAllTeamAutocompletes();
  el('hamburgerBtn').addEventListener('click', toggleSidebar);
  el('sidebarScrim').addEventListener('click', toggleSidebar);
  fetchAndRenderDashboardAccuracy();
  initApp();
});

function toggleSidebar() {
  el('sidebar').classList.toggle('open');
  el('sidebarScrim').classList.toggle('open');
}