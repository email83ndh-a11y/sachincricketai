# Cricket AI — Production-Ready Implementation Plan

## Gap Analysis: Backend Endpoints vs Frontend Implementations

### 🔴 MISSING: Entire pages with backend support but no frontend page

| # | Feature | Backend Endpoint(s) | Frontend Status | Priority |
|---|---------|-------------------|-----------------|----------|
| 1 | **Live Match Replay Engine** | `/live/candidates`, `/live/{match_id}/state`, `/live/{match_id}/fantasy` | Has page stubs but no working replay slider/state | HIGH |
| 2 | **Live Assistant** | `/live/assistant` | Not wired in frontend | MEDIUM |
| 3 | **Wagon Wheel & Bowler Economy** | `/ballbyball/{match_id}/wagon-wheel`, `/ballbyball/bowler/{bowler_name}/economy` | Buttons exist but no working logic | MEDIUM |
| 4 | **Fantasy Points Calculator** | `/fantasy/points` | UI exists but compute result display weak | LOW |
| 5 | **AI Team Optimize (swap suggestions)** | `/fantasy/team-optimize` | Button exists but disabled, no logic | MEDIUM |
| 6 | **Season Summary page** | `/season/{season}/summary`, `/season/{season}/matches` | Only leaderboard tab exists | MEDIUM |
| 7 | **Player vs Team record** | `/players/{player_name}/vs-team` | Not wired | LOW |
| 8 | **Player Milestones** | `/players/{player_name}/milestones` | Not wired | LOW |
| 9 | **Player Career (standalone)** | `/players/{player_name}/career` | Only available via profile | LOW |
| 10 | **Prediction Dashboard** | `/predict/accuracy-dashboard` | Not wired | MEDIUM |
| 11 | **Advanced Fantasy Team** | `/fantasy/advanced` | Not wired | MEDIUM |
| 12 | **Pitch AI Report** | `/venues/{venue_name}/ai-pitch-report` | Wired in insights tab | ✅ OK |
| 13 | **Venue Weather** | `/venues/{venue_name}/weather` | Wired in insights tab | ✅ OK |
| 14 | **Smart Alerts** | `/fantasy/smart-alerts` | Wired in insights tab | ✅ OK |
| 15 | **AI Captain Suggestions** | `/fantasy/captain-suggestions-ai` | Wired in insights tab | ✅ OK |
| 16 | **Differential Picks** | `/fantasy/differential-picks` | Wired in insights tab | ✅ OK |
| 17 | **Players to Avoid** | `/fantasy/players-to-avoid` | Wired in insights tab | ✅ OK |
| 18 | **Budget Optimize** | `/fantasy/budget-optimize` | Wired in insights tab | ✅ OK |
| 19 | **Playing XI Prediction** | `/fantasy/playing-xi` | Wired in insights tab | ✅ OK |
| 20 | **AI Explanation "Why This Pick?"** | `/players/{player_name}/ai-explanation` | Wired in AI Insights page | ✅ OK |

### 🟡 MISSING: Frontend features with incomplete implementations

| # | Feature | Current State | Fix Needed | Priority |
|---|---------|--------------|------------|----------|
| 21 | **Captains suggestions on dashboard** | Not loading on dashboard refresh | Wire to /fantasy/captain-suggestions | HIGH |
| 22 | **Predictions tab (analysis page)** | "dashboard" and "history" tabs not working | Wire `/predict/accuracy-dashboard` & `/predict/history` | HIGH |
| 23 | **Live Match Replay** | Slider and buttons exist but no logic | Implement `loadLiveCandidates`, replay slider, state/fantasy fetchers | HIGH |
| 24 | **Wagon Wheel functionality** | Buttons exist but no logic | Wire to `/ballbyball/{match_id}/wagon-wheel` | MEDIUM |
| 25 | **Bowler Economy Trend** | Buttons exist but no logic | Wire to `/ballbyball/bowler/{bowler_name}/economy` | MEDIUM |
| 26 | **AI Team Optimize button** | Disabled, no logic | Wire to `/fantasy/team-optimize` | MEDIUM |
| 27 | **Team queue session_key propagation** | `/teams` (save) not receiving session_key from generator | Fix in Script.JS | HIGH |
| 28 | **Advance queue on save** | saveGeneratedTeam sends to /teams but no queue advance | Add session_key & advance logic | HIGH |
| 29 | **Season Summary page** | Season leaderboard works but no summary endpoints | Create season-specific page section | MEDIUM |
| 30 | **Prediction Log tab** | Tab exists in match analysis but no content | Wire to `/predict/history` | MEDIUM |
| 31 | **Login modal — login success not redirecting properly** | After login, page refresh might not render correctly | Fix refreshCurrentPage() | MEDIUM |
| 32 | **Explain card for players on dashboard** | Top players list has onClick but explain modal may not show full data | Improve breakdown rendering | LOW |

### 🟢 EXISTING: Features adequately implemented

- Dashboard with match hero, pitch report, AI insights, top players
- AI Team Generator (single + multiple teams)
- Manual Team Builder with player autocomplete
- Live Matches browse/scorecard
- Player Stats search with profile (career, form, venue, vs-team, vs-bowler, captain%, risk meter)
- Match Analysis (powerplay, death overs, partnerships, toss)
- Venue Analysis (list + detail + pitch report)
- Rankings (top performers + season leaderboard)
- Head-to-Head (team vs team + batsman vs bowler)
- AI Insights (differentials, avoid, captain-ai, budget, playing-xi, alerts, live-assist, weather, pitch-ai)
- My Teams (CRUD)
- Subscription + Payment (Razorpay checkout)
- Admin Panel (overview, users, payments, system)
- Settings (login, register, OTP, forgot password, change password, email verification, Google sign-in)
- Team queue integration (generate idempotent, save-and-advance)

## Implementation Steps

### Step 1: Fix Critical Missing Features (High Priority)

1. **Wire Captain Suggestions on Dashboard** — `/fantasy/captain-suggestions` on dashboard load
2. **Fix Prediction Log & Dashboard tabs** — `/predict/history` and `/predict/accuracy-dashboard` 
3. **Wire Live Replay Engine** — `/live/candidates`, `/live/{match_id}/state`, `/live/{match_id}/fantasy`
4. **Fix Team Queue session_key propagation** — generator → save flow
5. **Wire Wagon Wheel & Economy Trend** — ball-by-ball analytics
6. **Wire AI Team Optimize** — swap suggestions

### Step 2: Medium Priority Features

7. **Season Summary page** — `/season/{season}/summary`
8. **Advanced Fantasy Team** — `/fantasy/advanced`
9. **Prediction Dashboard** — `/predict/accuracy-dashboard`
10. **Player vs Team & Milestones** — standalone wiring

### Step 3: Polish & Production Readiness

11. Error boundary improvements
12. Loading state refinements
13. Auth flow edge cases

