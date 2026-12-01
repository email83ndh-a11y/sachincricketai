"""Provider-neutral contract and scoring helpers for normalized live cricket feeds."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from backend.database import calculate_fantasy_points


class LivePlayerStats(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    team: Optional[str] = Field(default=None, max_length=120)
    runs: int = Field(default=0, ge=0)
    balls_faced: int = Field(default=0, ge=0)
    fours: int = Field(default=0, ge=0)
    sixes: int = Field(default=0, ge=0)
    got_out: bool = False
    wickets: int = Field(default=0, ge=0)
    overs_bowled: float = Field(default=0, ge=0)
    runs_conceded: int = Field(default=0, ge=0)
    maidens: int = Field(default=0, ge=0)
    catches: int = Field(default=0, ge=0)
    stumpings: int = Field(default=0, ge=0)
    run_outs: int = Field(default=0, ge=0)
    wicket_kinds: list[str] = Field(default_factory=list)


class LiveXIPlayer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    team: Optional[str] = Field(default=None, max_length=120)
    is_confirmed: bool = True


class LiveIncident(BaseModel):
    model_config = ConfigDict(extra="forbid")

    player: str = Field(min_length=1, max_length=120)
    team: Optional[str] = Field(default=None, max_length=120)
    details: str = Field(default="", max_length=500)
    replacement: Optional[str] = Field(default=None, max_length=120)


class LiveBallEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(min_length=1, max_length=160)
    innings: int = Field(ge=1, le=5)
    over: int = Field(ge=0)
    ball: int = Field(ge=0)
    text: str = Field(default="", max_length=500)
    runs: int = Field(default=0, ge=0)
    wicket: bool = False


class LiveFeedUpdate(BaseModel):
    """Canonical provider payload; adapters map licensed feed formats to this schema."""

    model_config = ConfigDict(extra="forbid")

    match_id: str = Field(min_length=1, max_length=160)
    provider_match_id: Optional[str] = Field(default=None, max_length=160)
    team1: str = Field(min_length=1, max_length=120)
    team2: str = Field(min_length=1, max_length=120)
    venue: str = Field(default="", max_length=240)
    match_type: str = Field(default="T20", max_length=40)
    status: Literal["upcoming", "live", "innings_break", "completed", "abandoned"]
    score: str = Field(default="", max_length=500)
    toss_result: str = Field(default="", max_length=240)
    playing_xi: list[LiveXIPlayer] = Field(default_factory=list, max_length=30)
    injuries: list[LiveIncident] = Field(default_factory=list, max_length=50)
    replacements: list[LiveIncident] = Field(default_factory=list, max_length=50)
    balls: list[LiveBallEvent] = Field(default_factory=list, max_length=120)
    player_stats: list[LivePlayerStats] = Field(default_factory=list, max_length=60)
    updated_at: Optional[datetime] = None


def build_live_player_points(
    stats: list[LivePlayerStats],
    playing_xi: list[LiveXIPlayer],
) -> list[dict]:
    """Calculate fantasy points from the same scoring rules used by the app."""
    confirmed_xi = {
        player.name.casefold()
        for player in playing_xi
        if player.is_confirmed
    }
    leaderboard = []
    for player in stats:
        points = calculate_fantasy_points(
            runs=player.runs,
            balls_faced=player.balls_faced,
            fours=player.fours,
            sixes=player.sixes,
            got_out=player.got_out,
            wickets=player.wickets,
            overs_bowled=player.overs_bowled,
            runs_conceded=player.runs_conceded,
            maidens=player.maidens,
            catches=player.catches,
            stumpings=player.stumpings,
            run_outs=player.run_outs,
            wicket_kinds=player.wicket_kinds,
            is_playing_xi=player.name.casefold() in confirmed_xi,
        )
        leaderboard.append({
            "name": player.name,
            "team": player.team,
            "points": points,
            "stats": player.model_dump(exclude={"name", "team"}),
        })
    return sorted(leaderboard, key=lambda row: -row["points"])


def normalize_feed_update(update: LiveFeedUpdate) -> dict:
    data = update.model_dump(mode="json")
    data["updated_at"] = (
        update.updated_at or datetime.now(timezone.utc)
    ).isoformat()
    data["player_points"] = build_live_player_points(
        update.player_stats, update.playing_xi
    )
    return data


def apply_live_availability(update: LiveFeedUpdate) -> None:
    """Apply provider-confirmed XI and injury incidents to fantasy selection."""
    from backend.fantasy_team import update_player_status

    for player in update.playing_xi:
        if player.is_confirmed:
            update_player_status(
                player.name,
                is_playing=True,
                is_injured=False,
                news="Confirmed in playing XI",
            )

    for incident in update.injuries:
        update_player_status(
            incident.player,
            is_playing=False,
            is_injured=True,
            news=incident.details or "Reported injured by live provider",
        )
        if incident.replacement:
            update_player_status(
                incident.replacement,
                is_playing=True,
                is_injured=False,
                news=f"Replacement for {incident.player}",
            )

    for incident in update.replacements:
        update_player_status(
            incident.player,
            is_playing=False,
            is_injured=False,
            news=incident.details or "Replaced in live provider update",
        )
        if incident.replacement:
            update_player_status(
                incident.replacement,
                is_playing=True,
                is_injured=False,
                news=f"Replacement for {incident.player}",
            )
