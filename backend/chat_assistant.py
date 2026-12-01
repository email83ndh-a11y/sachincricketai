"""
chat_assistant.py — AI Chat Assistant
Cricket AI Project

A conversational assistant that answers fantasy-cricket questions using the
app's OWN data (player form, venue stats, head-to-head, match simulation,
captain suggestions, subscription info) — not a black box. It:

  1. Classifies intent from the message (keyword/pattern based — fast,
     deterministic, zero external dependency).
  2. Resolves entities (player / team / venue) mentioned, falling back to
     whatever the user mentioned last in this conversation (`context`).
  3. Calls the real backend functions for that data.
  4. Formats a plain-language reply + structured `data` for the frontend.

Optional LLM polish: if an ANTHROPIC_API_KEY is present in the environment,
the structured facts are handed to the Claude API to phrase a more natural
reply. If the key is missing or the call fails for any reason, the
rule-based reply (already complete and accurate) is used as-is — the
assistant never blocks on the LLM call.
"""

from __future__ import annotations

import os
import re
import time
from typing import Optional

import requests

from backend.database import (
    read_session,
    search_players,
    resolve_player_name,
    get_player_recent_form,
    get_player_vs_venue,
    get_venue_stats,
    get_matchup_stats,
)

try:
    from backend.match_simulator import simulate_match
    HAS_SIM = True
except Exception:
    HAS_SIM = False

try:
    import backend.ai_features as ai_features
    HAS_AI_FEATURES = True
    feature_playing_xi_prediction = ai_features.feature_playing_xi_prediction
    feature_ai_explanation = ai_features.feature_ai_explanation
except Exception:
    HAS_AI_FEATURES = False
    feature_playing_xi_prediction = None
    feature_ai_explanation = None


# ── small caches (process-local, refreshed every 10 min) ──────────────────

_cache = {"teams": [], "venues": [], "ts": 0.0}

_TEAM_ALIASES = {
    "mi": "Mumbai Indians", "csk": "Chennai Super Kings", "rcb": "Royal Challengers Bengaluru",
    "kkr": "Kolkata Knight Riders", "srh": "Sunrisers Hyderabad", "dc": "Delhi Capitals",
    "pbks": "Punjab Kings", "rr": "Rajasthan Royals", "gt": "Gujarat Titans", "lsg": "Lucknow Super Giants",
}


def _refresh_lists():
    if time.time() - _cache["ts"] < 600 and _cache["teams"]:
        return
    try:
        with read_session() as conn:
            t = conn.execute(
                "SELECT DISTINCT team1 AS t FROM matches UNION SELECT DISTINCT team2 FROM matches"
            ).fetchall()
            v = conn.execute("SELECT DISTINCT venue FROM matches WHERE venue != ''").fetchall()
        _cache["teams"] = sorted({r["t"] for r in t if r["t"]})
        _cache["venues"] = sorted({r["venue"] for r in v if r["venue"]})
        _cache["ts"] = time.time()
    except Exception:
        pass


def _find_teams_in_text(text: str) -> list:
    _refresh_lists()
    low = text.lower()
    found = []
    for alias, full in _TEAM_ALIASES.items():
        if re.search(rf"\b{alias}\b", low) and full not in found:
            found.append(full)
    for team in _cache["teams"]:
        if team.lower() in low and team not in found:
            found.append(team)
    return found


def _find_venue_in_text(text: str) -> Optional[str]:
    _refresh_lists()
    low = text.lower()
    for venue in _cache["venues"]:
        if venue.lower() in low:
            return venue
    return None


# Common Hindi/English filler & connector words that show up around player
# names in chat messages ("Rohit Sharma KA form kaisa HAI"). If these leak
# into a search_players() query as a token, they can spuriously substring-
# match unrelated player names/initials (e.g. "ka" matching inside
# "Ashokan") and out-rank the actual player. Strip them before windowing.
_NAME_STOPWORDS = {
    "ka", "ki", "ke", "ko", "ne", "se", "me", "mein", "hai", "ho", "hoga", "hogi",
    "kya", "kaisa", "kaise", "kaisi", "kaun", "kaunsa", "kitna", "kitne", "kitni",
    "kyun", "kyu", "kyon", "liye", "wala", "wali", "abhi", "aur", "and", "the",
    "for", "is", "are", "will", "do", "does", "banayega", "banayegi", "khelega",
    "khelegi", "recommend", "suggest", "karo", "kardo", "batao", "bata", "predict",
    "prediction", "form", "recent", "stats", "average", "score", "runs", "wickets",
    "team", "meri", "mera", "my", "rate", "rating", "vs", "versus", "against",
    "please", "pls", "plz", "today", "match", "player", "who", "what", "how",
    "optimize", "optimise", "improve", "sudharo", "behtar", "banao", "banado",
    "credit", "credits", "budget", "best", "generate", "create", "build", "this",
}


def _clean_words(text: str) -> list:
    words = re.findall(r"[A-Za-z][A-Za-z.'\-]*", text)
    return [w for w in words if w.lower() not in _NAME_STOPWORDS]


def _find_player_in_text(text: str) -> Optional[str]:
    # try progressively shorter capitalized windows, then fall back to a
    # general fuzzy search on the whole message
    words = _clean_words(text)
    for size in (3, 2, 1):
        for i in range(len(words) - size + 1):
            chunk = " ".join(words[i:i + size])
            if len(chunk) < 3:
                continue
            matches = search_players(chunk, limit=1)
            if matches:
                return matches[0]["name"]
    matches = search_players(text, limit=1)
    return matches[0]["name"] if matches else None


# ── intent classification ──────────────────────────────────────────────────

_INTENT_PATTERNS = [
    ("greeting", r"\b(hi|hello|hey|namaste|yo)\b"),
    ("help", r"\b(help|what can you do|kya kar sakte ho|kya madad)\b"),
    ("smart_alerts", r"\b(alert|toss update|deadline|injury news|weather alert|kya update hai)\b"),
    ("live_assistant", r"\b(live match|live tips|live fantasy|abhi kaisa chal raha)\b"),
    ("budget_optimization", r"\b(\d+\s*credit|budget me team|budget optimization|within budget)\b"),
    ("team_optimization", r"\b(optimi[sz]e|improve my team|team sudharo|team behtar)\b"),
    ("explanation", r"\b(why|kyun|kyu|explain|reason.*recommend|kaise recommend)\b"),
    ("team_generator", r"\b(generate team|build.*team|banao.*team|banado.*team|safe team|budget team|grand league team|\bgl team\b|fantasy team banao|team suggest)\b"),
    ("team_rating", r"\b(rate my team|team rating|team ko rate|kaisi hai meri team|rate this team)\b"),
    ("differential", r"\b(differential|low ownership|hidden gem|underrated pick)\b"),
    ("avoid", r"\b(avoid|kise na le|risky player|kaun mat le|players? to avoid|drop kise)\b"),
    ("playing_xi", r"\b(playing xi|will play|khelega|khelegi|probable xi|playing 11|playing eleven)\b"),
    ("weather", r"\b(weather|rain|baarish|dew|wind|humidity)\b"),
    ("performance_predict", r"\b(kitne runs|kitne wickets|performance predict|score predict|kitna score|predict.*performance)\b"),
    ("winner_prediction", r"\b(match winner|winner prediction|winning probability|who.?ll win|kaun jeetega)\b"),
    ("simulate", r"\b(simulate|simulation|win probability|predict.*match)\b"),
    ("captain", r"\b(captain|vice.?captain|\bvc\b|kisko captain)\b"),
    ("h2h", r"\b(h2h|head.?to.?head|\bvs\b|versus)\b"),
    ("venue", r"\b(venue|pitch|stadium|ground)\b"),
    ("subscription", r"\b(plan|subscription|price|pricing|upgrade|pro plan|elite)\b"),
    ("form", r"\b(form|stats|recent form|last 5|last 10|kaisa khel|kaise khel|average|strike rate|economy)\b"),
]


def _classify(text: str) -> str:
    low = text.lower()
    for name, pattern in _INTENT_PATTERNS:
        if re.search(pattern, low):
            return name
    return "unknown"


# ── reply builders ──────────────────────────────────────────────────────────

def _reply_form(player: str) -> tuple:
    data = get_player_recent_form(player, last_n=10)
    if not data.get("matches"):
        return (f"Mujhe {player} ke recent match-by-match stats abhi DB mein nahi mile "
                f"(playing XI / match data import pending ho sakta hai). Player ka naam "
                f"thoda alag try karo, ya /players/search se spelling check karo."), data
    bat = data["batting"]
    bowl = data["bowling"]
    parts = [f"📊 **{player}** — last {data['matches']} matches:"]
    if bat.get("runs"):
        parts.append(f"🏏 {bat['runs']} runs (avg {bat.get('average','—')}, SR {bat.get('strike_rate','—')})"
                     + (f", {bat['fifties']} fifties" if bat.get("fifties") else ""))
    if bowl.get("wickets"):
        parts.append(f"🎯 {bowl['wickets']} wickets (econ {bowl.get('economy','—')})")
    parts.append(f"⭐ Avg fantasy points: {data.get('avg_fantasy_pts', 0)}")
    return " ".join(parts), data


def _reply_venue(venue: str) -> tuple:
    if HAS_AI_FEATURES:
        data = ai_features.feature_venue_analysis(venue)
        if "error" not in data:
            return data.get("message", ""), data
    data = get_venue_stats(venue)
    if not data.get("matches"):
        return f"{venue} ke baare mein abhi enough match data nahi hai DB mein.", data
    inn1 = data.get("innings", {}).get("1", {})
    reply = (f"🏟️ **{venue}** — {data['matches']} matches analysed. "
             f"Avg 1st innings score: {inn1.get('avg_score','—')} "
             f"({data.get('pitch_type','BALANCED')} pitch). "
             f"Toss winner bats: {data.get('toss_bat_pct','—')}% of the time.")
    return reply, data


def _reply_h2h(team1: str, team2: str) -> tuple:
    with read_session() as conn:
        rows = conn.execute(
            """
            SELECT winner FROM matches
            WHERE (team1 = ? AND team2 = ?) OR (team1 = ? AND team2 = ?)
            ORDER BY date DESC LIMIT 20
            """,
            (team1, team2, team2, team1),
        ).fetchall()
    matches = [dict(r) for r in rows]
    t1w = sum(1 for m in matches if m["winner"] == team1)
    t2w = sum(1 for m in matches if m["winner"] == team2)
    data = {"team1": team1, "team2": team2, "total": len(matches), f"{team1}_wins": t1w, f"{team2}_wins": t2w}
    if not matches:
        return f"{team1} vs {team2} — DB mein koi previous match nahi mila.", data
    reply = (f"⚔️ **{team1} vs {team2}** (last {len(matches)} matches): "
             f"{team1} won {t1w}, {team2} won {t2w}.")
    return reply, data


def _reply_simulate(team1: str, team2: str, venue: Optional[str]) -> tuple:
    if not HAS_SIM:
        return "Match simulation engine load nahi ho paya.", {}
    data = simulate_match(team1, team2, venue=venue, n_simulations=1000)
    wp = data["win_probability"]
    reply = (f"🎯 Ran 1000 simulations: **{team1} {wp[team1]}%** vs **{team2} {wp[team2]}%** "
             f"(tie {data['tie_pct']}%). Projected — "
             f"{data['bat_first']}: ~{data['projected_score'][data['bat_first']]['p50']}, "
             f"{data['bat_second']}: ~{data['projected_score'][data['bat_second']]['p50']}. "
             f"Confidence: {data['confidence']}.")
    return reply, data


def _reply_captain(team1: str, team2: str, venue: str = "") -> tuple:
    if not HAS_AI_FEATURES:
        return "Captain suggestion engine abhi available nahi hai.", {}
    try:
        data = ai_features.feature_captain_vc(team1, team2, venue or None)
        return data.get("message", "Captain suggestion abhi nahi ban payi."), data
    except Exception as e:
        return f"Captain suggestion abhi nahi ban paya: {e}", {}


def _find_player_list_in_text(text: str) -> list:
    """For team-rating / team-optimization: pull out a comma/'and'/'aur'
    separated list of player names, ignoring trailing action phrases like
    'meri team optimize karo' or '85 credit me best team banao'."""
    chunks = re.split(r",|\band\b|\baur\b", text, flags=re.I)
    found = []
    for chunk in chunks:
        # only keep the actual name words in this chunk — drops filler like
        # "meri", "team", "optimize", "karo", "banao", "credit", etc. so a
        # trailing instruction phrase never gets treated as a player name.
        words = _clean_words(chunk)
        name_query = " ".join(words).strip(" .!?-")
        if len(name_query) < 3:
            continue
        matches = search_players(name_query, limit=1)
        if matches:
            name = matches[0]["name"]
            if name not in found:
                found.append(name)
    return found


def _reply_team_generator(team1: str, team2: str, venue: Optional[str], mode: str) -> tuple:
    if not HAS_AI_FEATURES:
        return "Team generator abhi available nahi hai.", {}
    data = ai_features.feature_team_generator(team1, team2, venue, mode=mode)
    return data.get("message", "Team generate nahi ho payi."), data


def _reply_team_rating(players: list, team1: str, team2: str, venue: Optional[str]) -> tuple:
    if not HAS_AI_FEATURES:
        return "Team rating engine abhi available nahi hai.", {}
    data = ai_features.feature_team_rating(players, team1, team2, venue)
    return data.get("message", "Rating nahi ban payi."), data


def _reply_differential(team1: str, team2: str, venue: Optional[str]) -> tuple:
    if not HAS_AI_FEATURES:
        return "Differential picks engine abhi available nahi hai.", {}
    data = ai_features.feature_differential_picks(team1, team2, venue)
    return data.get("message", "Differential picks nahi mile."), data


def _reply_avoid(team1: str, team2: str, venue: Optional[str]) -> tuple:
    if not HAS_AI_FEATURES:
        return "Avoid-list engine abhi available nahi hai.", {}
    data = ai_features.feature_players_to_avoid(team1, team2, venue)
    return data.get("message", "Avoid list nahi ban payi."), data


def _reply_playing_xi(team: str, opponent: Optional[str]) -> tuple:
    if not HAS_AI_FEATURES:
        return "Playing XI prediction engine abhi available nahi hai.", {}
    data = ai_features.feature_playing_xi_prediction(team, opponent)
    return data.get("message", "Playing XI predict nahi ho payi."), data


def _reply_weather(venue: str, city: Optional[str] = None) -> tuple:
    if not HAS_AI_FEATURES:
        return "Weather engine abhi available nahi hai.", {}
    data = ai_features.feature_weather_analysis(venue, city)
    return data.get("message", "Weather data nahi mila."), data


def _reply_performance(player: str, team1: Optional[str], team2: Optional[str], venue: Optional[str]) -> tuple:
    if not HAS_AI_FEATURES:
        return "Performance prediction engine abhi available nahi hai.", {}
    data = ai_features.feature_performance_prediction(player, team1, team2, venue)
    return data.get("message", "Performance predict nahi ho payi."), data


def _reply_player_h2h(batsman: str, bowler: str) -> tuple:
    if not HAS_AI_FEATURES:
        return "Player H2H engine abhi available nahi hai.", {}
    data = ai_features.feature_player_h2h(batsman, bowler)
    return data.get("message", "H2H data nahi mila."), data


def _build_analyst_selection_explanation(player: str, team1: Optional[str], team2: Optional[str], venue: Optional[str]) -> tuple:
    """Return product-style analyst rationale for why a player was selected."""
    resolved = resolve_player_name(player) or player
    form = get_player_recent_form(resolved, last_n=10)
    if not form.get("matches"):
        return _reply_explanation(resolved, team1, team2, venue)

    recent = (form.get("form") or [])[:5]
    form_score = 0.0
    if recent:
        recent_scores = [float(item.get("fantasy_points") or 0) for item in recent]
        top_recent = sorted(recent_scores, reverse=True)[:3]
        form_score = round(sum(top_recent) / len(top_recent), 1)
    else:
        form_score = round(float(form.get("avg_fantasy_pts") or 0), 1)

    venue_score = 0.0
    if venue:
        venue_profile = get_player_vs_venue(resolved, venue)
        venue_score = round(float(venue_profile.get("avg_fp") or form_score), 1)
    else:
        venue_score = round(float(form.get("avg_fantasy_pts") or form_score), 1)

    positions = [
        int(item.get("batting_position"))
        for item in recent
        if item.get("batting_position") not in (None, 0)
    ]
    if positions:
        expected_position = round(sum(positions) / len(positions), 0)
    else:
        expected_position = 4

    xi_probability = 0
    xi_team = team1 or team2
    xi_fn = feature_playing_xi_prediction if feature_playing_xi_prediction else (
        ai_features.feature_playing_xi_prediction if ai_features is not None and hasattr(ai_features, "feature_playing_xi_prediction") else None
    )
    if xi_team and xi_fn:
        xi_data = xi_fn(xi_team, opponent=(team2 if team1 else None), last_n=5)
        for row in xi_data.get("predicted_xi", []):
            if (resolve_player_name(row.get("player") or "") or row.get("player")) == resolved:
                xi_probability = int(row.get("playing_probability_pct") or 0)
                break

    role_hint = "opponent weakness against this role profile" if expected_position <= 4 else "matchup fit in middle-order finishing role"
    reason_lines = [
        "Selected because:",
        f"- 5-match form score {int(round(form_score))}",
        f"- Venue score {int(round(venue_score))}",
        f"- Expected batting position {int(expected_position)}",
        f"- {role_hint}",
        f"- XI probability {xi_probability}% expected XI probability",
    ]

    data = {
        "player": resolved,
        "team1": team1,
        "team2": team2,
        "venue": venue,
        "analyst_reason": reason_lines,
        "form_score": form_score,
        "venue_score": venue_score,
        "expected_batting_position": int(expected_position),
        "expected_xi_probability": xi_probability,
    }
    reply = "\n".join(reason_lines)
    return reply, data


def _reply_explanation(player: str, team1: Optional[str], team2: Optional[str], venue: Optional[str]) -> tuple:
    if not HAS_AI_FEATURES:
        return "Explanation engine abhi available nahi hai.", {}
    data = ai_features.feature_ai_explanation(player, team1, team2, venue)
    return data.get("message", "Explanation nahi ban payi."), data


def _reply_team_optimization(players: list, team1: str, team2: str, venue: Optional[str]) -> tuple:
    if not HAS_AI_FEATURES:
        return "Team optimization engine abhi available nahi hai.", {}
    data = ai_features.feature_team_optimization(players, team1, team2, venue)
    return data.get("message", "Optimization suggestion nahi ban payi."), data


def _reply_budget_optimization(team1: str, team2: str, venue: Optional[str], budget: float) -> tuple:
    if not HAS_AI_FEATURES:
        return "Budget optimization engine abhi available nahi hai.", {}
    data = ai_features.feature_budget_optimization(team1, team2, venue, budget)
    return data.get("message", "Budget team nahi ban payi."), data


def _reply_live_assistant(team1: Optional[str], team2: Optional[str]) -> tuple:
    if not HAS_AI_FEATURES:
        return "Live match assistant abhi available nahi hai.", {}
    data = ai_features.feature_live_match_assistant(team1, team2)
    return data.get("message", "Live match info nahi mili."), data


def _reply_smart_alerts(team1: Optional[str], team2: Optional[str]) -> tuple:
    if not HAS_AI_FEATURES:
        return "Alerts engine abhi available nahi hai.", {}
    data = ai_features.feature_smart_alerts(team1, team2)
    return data.get("message", "Koi alert nahi mila."), data


_HELP_TEXT = (
    "🤖 Main ye kar sakta hoon:\n"
    "• 👑 Captain/VC suggestion — \"MI vs CSK ke liye captain suggest karo\"\n"
    "• 🤖 AI team generator — \"MI vs CSK ke liye safe/budget/GL team banao\"\n"
    "• 💰 Budget optimization — \"85 credit me best team banao\"\n"
    "• 🔄 Team optimization — \"Rohit, Kohli... meri team optimize karo\"\n"
    "• ⭐ Team rating — \"Rohit, Kohli, Bumrah... rate my team\"\n"
    "• 🎯 Differential picks & 🚫 Players to avoid\n"
    "• 📈 Performance prediction & 🧠 AI explanation (\"kyun recommend kiya?\")\n"
    "• 🌦️ Pitch report & ☁️ Weather analysis\n"
    "• 📋 Playing XI prediction & 🔔 Smart alerts (toss/injury/deadline)\n"
    "• ⚔️ Team & player H2H, 🏟️ venue analysis, 🎲 match winner prediction\n"
    "• 📡 Live match assistant & 📊 recent form/stats\n"
    "• Subscription plans — \"pro plan ka price?\"\n"
    "Hindi ya English, jaise bhi comfortable ho, pucho!"
)


# ── optional LLM polish ─────────────────────────────────────────────────────

def _llm_polish(
    user_message: str,
    rule_based_reply: str,
    facts: dict,
    language: str = "hinglish",
) -> Optional[str]:
    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        return None
    model = os.getenv("ANTHROPIC_CHAT_MODEL", "claude-sonnet-4-6")  # update via env if a newer model is released
    try:
        resp = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": model,
                "max_tokens": 300,
                "system": (
                    "You are a friendly cricket-fantasy assistant inside an app. "
                    + (
                        "Translate the given reply into clear, natural English. "
                        "Preserve player/team/venue names and every number exactly. "
                        if language == "en"
                        else "Rephrase the given facts into a short, natural, conversational reply "
                        "(Hinglish tone is welcome). "
                    )
                    + "NEVER invent stats not present in the facts. Keep it under 80 words."
                ),
                "messages": [{
                    "role": "user",
                    "content": f"User asked: {user_message!r}\n\nFacts:\n{rule_based_reply}\n\nRaw data: {facts}",
                }],
            },
            timeout=8,
        )
        if resp.status_code != 200:
            return None
        blocks = resp.json().get("content", [])
        text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
        return text or None
    except Exception:
        return None


# ── main entrypoint ──────────────────────────────────────────────────────────

def handle_message(
    message: str,
    context: Optional[dict] = None,
    language: str = "hinglish",
) -> dict:
    context = context or {}
    message = (message or "").strip()
    language = language if language in {"hinglish", "en"} else "hinglish"
    if language == "en" and not os.getenv("ANTHROPIC_API_KEY"):
        return {
            "reply": (
                "English translation is not configured on this server. "
                "Ask the administrator to configure ANTHROPIC_API_KEY, or switch "
                "the assistant language to Hinglish."
            ),
            "intent": "translation_unavailable",
            "data": {},
            "context": context,
            "translation_available": False,
        }
    if not message:
        return {
            "reply": "Ask me a cricket or fantasy question. 🙂" if language == "en" else "Kuch puchho na! 🙂",
            "intent": "empty",
            "data": {},
            "context": context,
            "translation_available": True,
        }

    intent = _classify(message)
    teams = _find_teams_in_text(message)
    venue = _find_venue_in_text(message)
    player = None
    player_list = []
    budget_amt = None

    if intent in ("team_rating", "team_optimization"):
        player_list = _find_player_list_in_text(message)

    if intent == "budget_optimization":
        m = re.search(r"(\d{2,3})\s*credit", message.lower())
        budget_amt = float(m.group(1)) if m else 85.0

    if intent in ("form", "playing_xi", "performance_predict", "explanation") or (intent == "unknown" and not teams):
        player = _find_player_in_text(message) or context.get("last_player")

    # player-vs-player H2H: two distinct player names in the same message
    h2h_players = None
    if intent == "h2h" and not teams:
        words = re.split(r"\bvs\b|\bversus\b", message, flags=re.I)
        if len(words) == 2:
            p1_matches = search_players(words[0].strip(), limit=1)
            p2_matches = search_players(words[1].strip(), limit=1)
            if p1_matches and p2_matches:
                h2h_players = (p1_matches[0]["name"], p2_matches[0]["name"])

    if len(teams) < 2:
        # fill in from context if user is following up ("aur captain?")
        prev_teams = context.get("last_teams") or []
        for t in prev_teams:
            if t not in teams:
                teams.append(t)
    venue = venue or context.get("last_venue")

    facts: dict = {}
    if intent == "greeting":
        reply = "👋 Namaste! Main tumhara fantasy cricket assistant hoon. Kuch bhi pucho — captain pick, team generator, differential picks, pitch/weather report, ya playing XI!"
    elif intent == "help":
        reply = _HELP_TEXT
    elif intent == "subscription":
        reply = "💳 Free / Pro / Elite plans available hain — pricing aur daily limits ke liye Subscription page check karo."
    elif intent == "smart_alerts":
        reply, facts = _reply_smart_alerts(teams[0] if teams else None, teams[1] if len(teams) > 1 else None)
    elif intent == "live_assistant":
        reply, facts = _reply_live_assistant(teams[0] if teams else None, teams[1] if len(teams) > 1 else None)
    elif intent == "budget_optimization" and len(teams) >= 2:
        reply, facts = _reply_budget_optimization(teams[0], teams[1], venue, budget_amt)
    elif intent == "team_optimization" and player_list:
        reply, facts = _reply_team_optimization(player_list, teams[0] if teams else "", teams[1] if len(teams) > 1 else "", venue)
    elif intent == "explanation" and player:
        reply, facts = _build_analyst_selection_explanation(
            player,
            teams[0] if teams else None,
            teams[1] if len(teams) > 1 else None,
            venue,
        )
    elif intent == "venue" and venue:
        reply, facts = _reply_venue(venue)
    elif intent == "weather" and (venue or teams):
        reply, facts = _reply_weather(venue or (teams[0] if teams else ""), None)
    elif intent == "team_generator" and len(teams) >= 2:
        low = message.lower()
        mode = ("BUDGET" if "budget" in low else
                "GL" if ("grand league" in low or " gl " in f" {low} " or "gl team" in low) else
                "H2H" if "h2h" in low else "SAFE")
        reply, facts = _reply_team_generator(teams[0], teams[1], venue, mode)
    elif intent == "team_rating" and player_list:
        reply, facts = _reply_team_rating(player_list, teams[0] if teams else "", teams[1] if len(teams) > 1 else "", venue)
    elif intent == "differential" and len(teams) >= 2:
        reply, facts = _reply_differential(teams[0], teams[1], venue)
    elif intent == "avoid" and len(teams) >= 2:
        reply, facts = _reply_avoid(teams[0], teams[1], venue)
    elif intent == "playing_xi" and teams:
        reply, facts = _reply_playing_xi(teams[0], teams[1] if len(teams) > 1 else None)
    elif intent == "performance_predict" and player:
        reply, facts = _reply_performance(player, teams[0] if teams else None, teams[1] if len(teams) > 1 else None, venue)
    elif intent == "h2h" and h2h_players:
        reply, facts = _reply_player_h2h(h2h_players[0], h2h_players[1])
    elif intent == "h2h" and len(teams) >= 2:
        reply, facts = _reply_h2h(teams[0], teams[1])
    elif intent in ("simulate", "winner_prediction") and len(teams) >= 2:
        reply, facts = _reply_simulate(teams[0], teams[1], venue)
    elif intent == "captain" and len(teams) >= 2:
        reply, facts = _reply_captain(teams[0], teams[1], venue or "")
    elif player:
        reply, facts = _reply_form(player)
    elif len(teams) >= 2:
        reply, facts = _reply_h2h(teams[0], teams[1])
    elif venue:
        reply, facts = _reply_venue(venue)
    else:
        reply = ("Samajh nahi paya 🤔 — kisi player, team (vs), ya venue ka naam "
                  "mention karo. Type \"help\" to see what I can do.")

    polished = _llm_polish(message, reply, facts, language=language)
    if polished:
        reply = polished
    elif language == "en":
        return {
            "reply": (
                "I couldn't translate this reply right now. Please try again, "
                "or switch the assistant language to Hinglish."
            ),
            "intent": intent,
            "data": {},
            "context": context,
            "translation_available": False,
        }

    new_context = {
        "last_player": player or context.get("last_player"),
        "last_teams": teams or context.get("last_teams"),
        "last_venue": venue or context.get("last_venue"),
    }

    return {
        "reply": reply,
        "intent": intent,
        "data": facts,
        "context": new_context,
        "translation_available": True,
    }