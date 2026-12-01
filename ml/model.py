"""
model.py — Cricket AI ML Model Layer v2.0
Cricket AI Project — ML Module

PURPOSE:
    XGBoost batting aur bowling models ko train, save, load aur predict karna.
    features.py ke saath tightly integrated hai aur prediction_engine.py ke liye
    drop-in interface provide karta hai.

COMPLETE FEATURE LIST:
  ✅ CricketModel              — Unified bat+bowl model wrapper class
  ✅ CricketModel.train()      — XGBoost models train karo synthetic/real data se
  ✅ CricketModel.save()       — Models ko disk pe pickle karo
  ✅ CricketModel.load()       — Saved models ko disk se load karo
  ✅ CricketModel.predict()    — Player ka expected fantasy score predict karo
  ✅ CricketModel.predict_batting()      — Sirf batting score predict karo
  ✅ CricketModel.predict_bowling()      — Sirf bowling score predict karo
  ✅ CricketModel.predict_allrounder()   — Weighted bat+bowl blend predict karo
  ✅ CricketModel.feature_importance()   — Top features with importance scores
  ✅ CricketModel.evaluate()             — RMSE + R² on held-out data
  ✅ CricketModel.cross_validate()       — k-fold CV scores
  ✅ CricketModel.retrain_incremental()  — New match data se model update karo
  ✅ generate_training_data()  — Synthetic training dataset banana
  ✅ train_and_save()          — One-shot: train karo aur save karo
  ✅ load_models()             — Singleton: dono models ek baar load karo
  ✅ reset_singleton()         — Singleton reset (testing ke liye)
  ✅ ModelNotTrainedError      — Clean error handling
  ✅ ModelUnavailableError     — Dependency missing error
  ✅ Full type hints throughout
  ✅ Graceful fallbacks (never crashes if XGBoost unavailable)
  ✅ SHAP-compatible feature names (via features.py)
  ✅ Thread-safe singleton with double-checked locking

MODEL SPECS:
  Batting XGBoost:  40 input features → predicted Dream11 fantasy pts (0–200)
  Bowling XGBoost:  35 input features → predicted Dream11 fantasy pts (0–200)
  AllRounder:       Weighted blend (bat×0.55 + bowl×0.45)

INTEGRATES WITH:
    features.py          → get_feature_names_batting/bowling, build_*_vector()
    prediction_engine.py → ml_score() calls CricketModel.predict()
    saved_models/        → batting_xgb.pkl, bowling_xgb.pkl

STANDALONE USAGE:
    # Models train karo (pehli baar)
    python3 ml/model.py --train

    # Prediction test karo
    python3 ml/model.py --test

    # Feature importance dekho
    python3 ml/model.py --importance

    # Cross-validation chalao
    python3 ml/model.py --cv

    # Help
    python3 ml/model.py --help
"""

from __future__ import annotations

import logging
import pickle
import sys
import threading
import warnings
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("model")

# ── Optional heavy imports ────────────────────────────────────────────────────

try:
    import numpy as np

    _NP_AVAILABLE = True
except ImportError:
    _NP_AVAILABLE = False
    logger.warning("[model] numpy not installed — ML disabled")

try:
    from xgboost import XGBRegressor

    _XGB_AVAILABLE = True
except ImportError:
    _XGB_AVAILABLE = False
    logger.warning("[model] xgboost not installed — ML disabled")

try:
    from sklearn.metrics import mean_squared_error, r2_score
    from sklearn.model_selection import KFold, cross_val_score

    _SKLEARN_AVAILABLE = True
except ImportError:
    _SKLEARN_AVAILABLE = False
    logger.info("[model] scikit-learn not installed — eval/CV features disabled")

# features.py se import karo (same package)
try:
    from features import (batting_dict_to_vector, bowling_dict_to_vector,
                          get_feature_names_batting, get_feature_names_bowling,
                          validate_feature_vector)

    _FEATURES_AVAILABLE = True
except ImportError:
    try:
        from ml.features import (batting_dict_to_vector,
                                 bowling_dict_to_vector,
                                 get_feature_names_batting,
                                 get_feature_names_bowling,
                                 validate_feature_vector)

        _FEATURES_AVAILABLE = True
    except ImportError:
        _FEATURES_AVAILABLE = False
        logger.warning("[model] features.py not found — using fallback vectors")


# ─────────────────────────────────────────────────────────────────────────────
# PATHS
# ─────────────────────────────────────────────────────────────────────────────

_MODEL_DIR = Path(__file__).resolve().parent / "saved_models"
_BAT_MODEL_PATH = _MODEL_DIR / "batting_xgb.pkl"
_BOWL_MODEL_PATH = _MODEL_DIR / "bowling_xgb.pkl"


def _native_model_path(path: Path) -> Path:
    return path.with_suffix(".json")


def _save_native_model(model: Any, path: Path) -> None:
    try:
        model.save_model(path)
    except TypeError:
        model.get_booster().save_model(path)


# ─────────────────────────────────────────────────────────────────────────────
# CONSTANTS
# ─────────────────────────────────────────────────────────────────────────────

# Feature vector sizes — features.py ke saath sync rakho
BAT_FEATURE_COUNT = 43
BOWL_FEATURE_COUNT = 38

# AllRounder blend weights
_AR_BAT_WEIGHT = 0.55
_AR_BOWL_WEIGHT = 0.45

# Fantasy points range
_MIN_PTS = 0.0
_MAX_PTS = 200.0

# Default training samples
_DEFAULT_SYNTHETIC_SAMPLES = 3000

# XGBoost hyperparameters (Dream11 regression ke liye tuned)
_XGB_PARAMS_BAT: Dict[str, Any] = dict(
    n_estimators=400,
    max_depth=5,
    learning_rate=0.05,
    subsample=0.80,
    colsample_bytree=0.75,
    min_child_weight=3,
    gamma=0.1,
    reg_alpha=0.05,
    reg_lambda=1.5,
    random_state=42,
    n_jobs=-1,
    objective="reg:squarederror",
    eval_metric="rmse",
)

_XGB_PARAMS_BOWL: Dict[str, Any] = dict(
    n_estimators=350,
    max_depth=4,
    learning_rate=0.06,
    subsample=0.80,
    colsample_bytree=0.70,
    min_child_weight=4,
    gamma=0.15,
    reg_alpha=0.10,
    reg_lambda=1.5,
    random_state=42,
    n_jobs=-1,
    objective="reg:squarederror",
    eval_metric="rmse",
)


# ─────────────────────────────────────────────────────────────────────────────
# EXCEPTIONS
# ─────────────────────────────────────────────────────────────────────────────


class ModelNotTrainedError(RuntimeError):
    """Model load ya train nahi hua — predict() se pehle train() ya load() karo."""

    pass


class ModelUnavailableError(RuntimeError):
    """Required dependencies (numpy, xgboost) install nahi hain."""

    pass


# ─────────────────────────────────────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────────────────────────────────────


def _clamp(value: float, lo: float, hi: float) -> float:
    """Value ko [lo, hi] range mein clamp karo."""
    return max(lo, min(hi, value))


def _check_deps() -> bool:
    """numpy aur xgboost dono available hain?"""
    return _NP_AVAILABLE and _XGB_AVAILABLE


class _SimpleCtx:
    """
    Lightweight MatchConditions stand-in.
    Use karo jab full MatchConditions object available nahi hai.
    """

    __slots__ = (
        "pitch_type",
        "is_day_night",
        "dew_expected",
        "is_playoff",
        "venue_name",
        "venue_tier",
        "temperature",
        "humidity",
    )

    def __init__(self, d: Dict[str, Any]) -> None:
        self.pitch_type = str(d.get("pitch_type", "BALANCED")).upper()
        self.is_day_night = bool(d.get("is_day_night", False))
        self.dew_expected = bool(d.get("dew_expected", False))
        self.is_playoff = bool(d.get("is_playoff", False))
        self.venue_name = str(d.get("venue_name", ""))
        self.venue_tier = str(d.get("venue_tier", "neutral"))
        self.temperature = float(d.get("temperature", 28.0))
        self.humidity = float(d.get("humidity", 60.0))


def _to_ctx(conditions: Any) -> Any:
    """Dict ya object dono accept karo — consistent interface."""
    return _SimpleCtx(conditions) if isinstance(conditions, dict) else conditions


# ─────────────────────────────────────────────────────────────────────────────
# SYNTHETIC TRAINING DATA — LABEL GENERATORS
# ─────────────────────────────────────────────────────────────────────────────


def _d11_bat_pts(
    avg: float,
    sr: float,
    recent_avg: float,
    venue_avg: float,
    impact: float,
) -> float:
    """
    Batting ke liye realistic Dream11 pts estimate karo (label generation).

    Formula:
      base = career_avg × 0.6 + recent_avg × 0.4
      pts  = runs(1pt) + 4s bonus + 6s bonus + SR bonus + milestone bonus
      then venue & impact multipliers apply
    """
    base = avg * 0.6 + recent_avg * 0.4
    pts = base * 1.0  # 0.5 pt/run approx in Dream11, scaled up
    pts += base * 0.35 * 1.0  # 4s bonus (35% of runs hit in fours)
    pts += base * 0.12 * 2.0  # 6s bonus (12% of runs in sixes)

    # Strike rate bonus/penalty
    if sr >= 170:
        pts += 6.0
    elif sr >= 150:
        pts += 4.0
    elif sr >= 130:
        pts += 2.0
    elif sr < 70:
        pts -= 6.0
    elif sr < 80:
        pts -= 4.0

    # Milestone bonus
    if base >= 100:
        pts += 24.0
    elif base >= 50:
        pts += 8.0

    # Venue & impact multipliers
    venue_f = (venue_avg / max(avg, 1.0)) if avg > 0 else 1.0
    impact_f = 1.0 + (impact - 50.0) / 200.0
    pts *= _clamp(venue_f * impact_f, 0.6, 1.6)

    return _clamp(pts + 4.0, 4.0, _MAX_PTS)  # 4pt = playing XI base


def _d11_bowl_pts(
    wpm: float,
    eco: float,
    recent_wpm: float,
    venue_wpm: float,
    maidens: float,
) -> float:
    """
    Bowling ke liye realistic Dream11 pts estimate karo (label generation).

    Formula:
      avg_wkts = career_wpm × 0.55 + recent_wpm × 0.45
      pts = wickets(25pt each) + haul bonus + economy bonus + maiden bonus
      then venue multiplier apply
    """
    avg_wkts = wpm * 0.55 + recent_wpm * 0.45
    pts = avg_wkts * 25.0

    # Wicket haul bonuses
    if avg_wkts >= 5:
        pts += 16.0
    elif avg_wkts >= 4:
        pts += 8.0
    elif avg_wkts >= 3:
        pts += 4.0

    # Economy rate bonus/penalty
    if eco < 5:
        pts += 6.0
    elif eco < 6:
        pts += 4.0
    elif eco < 7:
        pts += 2.0
    elif eco > 10:
        pts -= 6.0
    elif eco > 9:
        pts -= 4.0
    elif eco > 8:
        pts -= 2.0

    # Maiden bonus
    pts += maidens * 4.0

    # Venue multiplier
    venue_f = (venue_wpm / max(wpm, 0.1)) if wpm > 0 else 1.0
    pts *= _clamp(venue_f, 0.7, 1.4)

    return _clamp(pts + 4.0, 4.0, _MAX_PTS)


# ─────────────────────────────────────────────────────────────────────────────
# SYNTHETIC TRAINING DATA GENERATOR
# ─────────────────────────────────────────────────────────────────────────────


def generate_training_data(
    n_batting: int = 2000,
    n_bowling: int = 1800,
    seed: int = 42,
) -> Tuple[Any, Any, Any, Any]:
    """
    Synthetic training data generate karo batting aur bowling models ke liye.

    Ek realistic random player population simulate karta hai jab tak
    real Cricsheet match data available nahi ho.

    Each batting row = 43 features matching BattingFeatures dataclass order.
    Each bowling row = 38 features matching BowlingFeatures dataclass order.

    Args:
        n_batting:   Batting training samples count (default: 2000)
        n_bowling:   Bowling training samples count (default: 1800)
        seed:        Random seed for reproducibility (default: 42)

    Returns:
        Tuple[X_bat, y_bat, X_bowl, y_bowl] as float32 numpy arrays.
        Real match data available hone par is function ko replace karo
        with your own data loader.

    Raises:
        ModelUnavailableError: agar numpy install nahi hai.
    """
    if not _NP_AVAILABLE:
        raise ModelUnavailableError("numpy required — pip install numpy")

    rng = np.random.default_rng(seed)

    # ─────────────────────────────────────────────────────────────────────────
    # BATTING ROWS — 43 features
    # Order must match BattingFeatures dataclass exactly
    # ─────────────────────────────────────────────────────────────────────────
    def _bat_row() -> Tuple[List[float], float]:
        # Career stats (8)
        avg = float(np.clip(rng.normal(32, 15), 5, 80))
        sr = float(np.clip(rng.normal(125, 25), 60, 210))
        mat = int(rng.integers(5, 200))
        runs = int(avg * mat * 0.65)
        f4 = int(runs * rng.uniform(0.30, 0.50))
        f6 = int(runs * rng.uniform(0.08, 0.20))
        f50 = int(rng.integers(0, max(1, mat // 5)))
        f100 = int(rng.integers(0, max(1, mat // 15)))

        # Recent form (6)
        r5 = [float(np.clip(rng.normal(avg, 20), 0, 150)) for _ in range(5)]
        r10 = r5 + [float(np.clip(rng.normal(avg, 20), 0, 150)) for _ in range(5)]
        ra5 = sum(r5) / 5
        ra10 = sum(r10) / 10
        dw = [0.30, 0.25, 0.20, 0.15, 0.10]
        fd = sum(w * v for w, v in zip(dw, r5))  # form_decay_score
        fr = float(rng.uniform(4, 10))  # form_rating
        cr = float(rng.uniform(3, 10))  # consistency_rating
        st = float(rng.uniform(0.2, 0.95))  # innings_stability

        # Venue stats (5)
        va = float(np.clip(rng.normal(avg * 1.05, 12), 5, 90))
        vsr = float(np.clip(rng.normal(sr * 1.02, 15), 60, 220))
        vm = int(rng.integers(1, 40))
        vf = int(rng.integers(0, max(1, vm // 4)))
        vbr = float(rng.uniform(0.25, 0.55))

        # Phase stats (6)
        pp_sr = float(np.clip(rng.normal(sr * 0.95, 20), 50, 200))
        pp_avg = float(np.clip(rng.normal(avg * 0.85, 12), 5, 70))
        md_sr = float(np.clip(rng.normal(sr * 1.00, 18), 60, 200))
        md_avg = float(np.clip(rng.normal(avg * 1.05, 14), 5, 80))
        dt_sr = float(np.clip(rng.normal(sr * 1.20, 30), 80, 230))
        dt_avg = float(np.clip(rng.normal(avg * 0.70, 12), 5, 60))

        # Match context — pitch (5 one-hot) + conditions (3) = 8
        pi = int(rng.integers(0, 5))
        pv = [
            1.0 if i == pi else 0.0 for i in range(5)
        ]  # batting/bowling/spin/pace/balanced
        dn = float(rng.integers(0, 2))
        dew = float(rng.integers(0, 2))
        po = float(rng.random() < 0.15)

        # H2H & opposition (4)
        ma = float(np.clip(rng.normal(0, 0.15), -0.5, 0.5))  # matchup_advantage
        opp = float(rng.uniform(0.3, 1.0))  # opposition_strength
        hb = float(rng.choice([0.93, 1.00, 1.08]))  # home_ground_boost
        h2h = float(np.clip(rng.normal(0, 10), -30, 30))  # h2h_sr_diff

        # Impact metrics (3)
        imp = float(np.clip(rng.normal(55, 20), 5, 100))  # impact_score
        bma = float(np.clip(rng.normal(avg * 1.1, 15), 5, 90))  # big_match_avg
        pri = float(rng.uniform(3, 10))  # pressure_index

        # Match format one-hot (3) — weighted toward T20 (app's primary format)
        fmt = rng.choice([0, 1, 2], p=[0.70, 0.20, 0.10])  # T20 / ODI / Test
        fmt_t20 = float(fmt == 0)
        fmt_odi = float(fmt == 1)
        fmt_test = float(fmt == 2)

        feats = [
            # Career (8)
            avg,
            sr,
            mat,
            runs,
            f4,
            f6,
            f50,
            f100,
            # Recent form (6)
            ra5,
            ra10,
            fd,
            fr,
            cr,
            st,
            # Venue (5)
            va,
            vsr,
            vm,
            vf,
            vbr,
            # Phase (6)
            pp_sr,
            pp_avg,
            md_sr,
            md_avg,
            dt_sr,
            dt_avg,
            # Match context (8)
            *pv,
            dn,
            dew,
            po,
            # H2H / opposition (4)
            ma,
            opp,
            hb,
            h2h,
            # Impact (3)
            imp,
            bma,
            pri,
            # Format one-hot (3)
            fmt_t20,
            fmt_odi,
            fmt_test,
        ]
        assert (
            len(feats) == BAT_FEATURE_COUNT
        ), f"bat row mismatch: got {len(feats)}, expected {BAT_FEATURE_COUNT}"
        label = _d11_bat_pts(avg, sr, ra5, va, imp)
        label += float(rng.normal(0, 5))  # realistic noise
        return feats, _clamp(label, 0.0, _MAX_PTS)

    bat_rows = [_bat_row() for _ in range(n_batting)]
    X_bat = np.array([r[0] for r in bat_rows], dtype=np.float32)
    y_bat = np.array([r[1] for r in bat_rows], dtype=np.float32)

    # ─────────────────────────────────────────────────────────────────────────
    # BOWLING ROWS — 38 features
    # Order must match BowlingFeatures dataclass exactly
    # ─────────────────────────────────────────────────────────────────────────
    def _bowl_row() -> Tuple[List[float], float]:
        # Career stats (8)
        wpm = float(np.clip(rng.normal(1.5, 0.7), 0.1, 5.0))
        eco = float(np.clip(rng.normal(7.5, 1.5), 4.5, 14.0))
        mat = int(rng.integers(5, 200))
        wkts = int(wpm * mat)
        bbm = int(rng.integers(1, 8))
        bavg = float(np.clip(rng.normal(28, 10), 10, 60))
        mdn = float(rng.uniform(0.0, 2.0))
        lbw = float(rng.uniform(0.10, 0.45))

        # Recent form (5)
        r5w = [float(np.clip(rng.normal(wpm, 0.8), 0, 7)) for _ in range(5)]
        r10w = r5w + [float(np.clip(rng.normal(wpm, 0.8), 0, 7)) for _ in range(5)]
        rw5 = sum(r5w) / 5
        rw10 = sum(r10w) / 10
        dw = [0.30, 0.25, 0.20, 0.15, 0.10]
        fd = sum(w * v for w, v in zip(dw, r5w))  # form_decay_wkts
        fr = float(rng.uniform(4, 10))  # form_rating
        cr = float(rng.uniform(3, 10))  # consistency_rating

        # Venue stats (4)
        vwpm = float(np.clip(rng.normal(wpm * 1.05, 0.5), 0.1, 5.0))
        veco = float(np.clip(rng.normal(eco * 0.97, 1.0), 4.0, 14.0))
        vm = int(rng.integers(1, 35))
        vdot = float(rng.uniform(0.25, 0.60))

        # Phase stats (6)
        pp_e = float(np.clip(rng.normal(7.0, 1.5), 4.0, 13.0))
        pp_w = float(np.clip(rng.normal(wpm * 0.8, 0.4), 0, 4))
        md_e = float(np.clip(rng.normal(eco, 1.2), 4.5, 13.0))
        md_w = float(np.clip(rng.normal(wpm, 0.5), 0, 5))
        dt_e = float(np.clip(rng.normal(9.5, 2.0), 5.0, 18.0))
        dt_w = float(np.clip(rng.normal(wpm * 0.7, 0.4), 0, 4))

        # Bowler type (3 one-hot)
        bt = int(rng.integers(0, 3))
        isp = 1.0 if bt == 0 else 0.0  # is_pace
        iss = 1.0 if bt == 1 else 0.0  # is_spin
        ism = 1.0 if bt == 2 else 0.0  # is_medium

        # Match context (6)
        pi = int(rng.integers(0, 5))
        bfr = 1.0 if pi in (1, 3) else 0.0  # pitch_bowling_friendly
        sfr = 1.0 if pi == 2 else 0.0  # pitch_spin_friendly
        pfr = 1.0 if pi == 3 else 0.0  # pitch_pace_friendly
        dn = float(rng.integers(0, 2))
        dew = float(rng.integers(0, 2))
        po = float(rng.random() < 0.15)

        # Opposition (3)
        obs = float(rng.uniform(0.3, 1.0))  # opposition_batting_strength
        md2 = float(rng.uniform(0.0, 1.0))  # matchup_danger
        abw = float(np.clip(rng.normal(18, 8), 5, 50))  # avg_balls_per_wicket

        # Match format one-hot (3) — weighted toward T20 (app's primary format)
        fmt = rng.choice([0, 1, 2], p=[0.70, 0.20, 0.10])  # T20 / ODI / Test
        fmt_t20 = float(fmt == 0)
        fmt_odi = float(fmt == 1)
        fmt_test = float(fmt == 2)

        feats = [
            # Career (8)
            wpm,
            eco,
            mat,
            wkts,
            bbm,
            bavg,
            mdn,
            lbw,
            # Recent form (5)
            rw5,
            rw10,
            fd,
            fr,
            cr,
            # Venue (4)
            vwpm,
            veco,
            vm,
            vdot,
            # Phase (6)
            pp_e,
            pp_w,
            md_e,
            md_w,
            dt_e,
            dt_w,
            # Bowler type (3)
            isp,
            iss,
            ism,
            # Match context (6)
            bfr,
            sfr,
            pfr,
            dn,
            dew,
            po,
            # Opposition (3)
            obs,
            md2,
            abw,
            # Format one-hot (3)
            fmt_t20,
            fmt_odi,
            fmt_test,
        ]
        assert (
            len(feats) == BOWL_FEATURE_COUNT
        ), f"bowl row mismatch: got {len(feats)}, expected {BOWL_FEATURE_COUNT}"
        label = _d11_bowl_pts(wpm, eco, rw5, vwpm, mdn)
        label += float(rng.normal(0, 4))  # realistic noise
        return feats, _clamp(label, 0.0, _MAX_PTS)

    bowl_rows = [_bowl_row() for _ in range(n_bowling)]
    X_bowl = np.array([r[0] for r in bowl_rows], dtype=np.float32)
    y_bowl = np.array([r[1] for r in bowl_rows], dtype=np.float32)

    logger.info(
        "Training data generated: bat=%d×%d  bowl=%d×%d",
        X_bat.shape[0],
        X_bat.shape[1],
        X_bowl.shape[0],
        X_bowl.shape[1],
    )
    return X_bat, y_bat, X_bowl, y_bowl


# ─────────────────────────────────────────────────────────────────────────────
# CRICKET MODEL CLASS
# ─────────────────────────────────────────────────────────────────────────────


class CricketModel:
    """
    Cricket AI ka core ML model wrapper.

    Do XGBoost regressors wrap karta hai:
      • _bat_model  — 43 features → batting expected fantasy pts  (0–200)
      • _bowl_model — 38 features → bowling expected fantasy pts  (0–200)

    AllRounder prediction: weighted blend (bat×0.55 + bowl×0.45)

    Quick Start:
        # Train + save (pehli baar, sirf ek baar karo)
        model = CricketModel().train().save()

        # Load + predict (har API request pe)
        model = CricketModel().load()
        pts = model.predict("Rohit Sharma", "BAT", bat_dict, bowl_dict, conditions)

        # Singleton pattern (production use)
        from ml.model import load_models
        model = load_models()
        pts = model.predict(...)
    """

    def __init__(self) -> None:
        self._bat_model: Optional[Any] = None
        self._bowl_model: Optional[Any] = None
        self._trained: bool = False

    # ──────────────────────────────────────────────────────────────────────────
    # TRAIN
    # ──────────────────────────────────────────────────────────────────────────

    def train(
        self,
        X_bat: Optional[Any] = None,
        y_bat: Optional[Any] = None,
        X_bowl: Optional[Any] = None,
        y_bowl: Optional[Any] = None,
        w_bat: Optional[Any] = None,
        w_bowl: Optional[Any] = None,
        n_synthetic: int = _DEFAULT_SYNTHETIC_SAMPLES,
        verbose: bool = True,
    ) -> "CricketModel":
        """
        XGBoost batting + bowling models train karo.

        Agar real data provide karo to usse use karta hai,
        warna generate_training_data() se synthetic data banata hai.

        Args:
            X_bat, y_bat:   Custom batting numpy arrays (None → synthetic)
            X_bowl, y_bowl: Custom bowling numpy arrays (None → synthetic)
            w_bat, w_bowl:  Optional per-sample weights (e.g. format-relevance
                             weight so Test-match rows don't dilute T20 predictions)
            n_synthetic:    Synthetic samples count (real data nahi hone par)
            verbose:        Progress print karo terminal pe

        Returns:
            self — method chaining ke liye: model.train().save()

        Raises:
            ModelUnavailableError: agar numpy ya xgboost nahi hai
        """
        if not _check_deps():
            raise ModelUnavailableError(
                "numpy aur xgboost dono chahiye:\n" "  pip install numpy xgboost"
            )

        # Synthetic data generate karo agar real data nahi diya
        if any(x is None for x in (X_bat, y_bat, X_bowl, y_bowl)):
            if verbose:
                print(
                    f"  📊 Synthetic training data generate ho raha hai "
                    f"({n_synthetic} batting, {int(n_synthetic * 0.9)} bowling)..."
                )
            X_bat, y_bat, X_bowl, y_bowl = generate_training_data(
                n_batting=n_synthetic,
                n_bowling=max(int(n_synthetic * 0.9), 500),
            )
            w_bat, w_bowl = None, None

        # Train batting model
        if verbose:
            print(
                f"  🏏 Batting XGBoost train ho raha hai  "
                f"({X_bat.shape[0]} samples × {X_bat.shape[1]} features)..."
            )
        self._bat_model = XGBRegressor(**_XGB_PARAMS_BAT)
        self._bat_model.fit(
            X_bat,
            y_bat,
            sample_weight=w_bat,
            eval_set=[(X_bat, y_bat)],
            verbose=False,
        )

        # Train bowling model
        if verbose:
            print(
                f"  🎳 Bowling XGBoost train ho raha hai  "
                f"({X_bowl.shape[0]} samples × {X_bowl.shape[1]} features)..."
            )
        self._bowl_model = XGBRegressor(**_XGB_PARAMS_BOWL)
        self._bowl_model.fit(
            X_bowl,
            y_bowl,
            sample_weight=w_bowl,
            eval_set=[(X_bowl, y_bowl)],
            verbose=False,
        )

        self._trained = True
        if verbose:
            print("  ✅ Dono models successfully trained!")
        logger.info("CricketModel: batting + bowling XGBoost models trained")
        return self

    # ──────────────────────────────────────────────────────────────────────────
    # SAVE
    # ──────────────────────────────────────────────────────────────────────────

    def save(
        self,
        bat_path: Optional[Path] = None,
        bowl_path: Optional[Path] = None,
    ) -> "CricketModel":
        """
        Trained models ko disk pe pickle karke save karo.

        Default paths:
          ml/saved_models/batting_xgb.pkl
          ml/saved_models/bowling_xgb.pkl

        Args:
            bat_path:  Custom path for batting model (None → default)
            bowl_path: Custom path for bowling model (None → default)

        Returns:
            self — method chaining ke liye

        Raises:
            ModelNotTrainedError: agar train() ya load() nahi hua pehle
        """
        if not self._trained:
            raise ModelNotTrainedError(
                "Pehle train() karo — save karne ke liye koi model nahi hai"
            )

        bat_path = bat_path or _BAT_MODEL_PATH
        bowl_path = bowl_path or _BOWL_MODEL_PATH
        bat_path.parent.mkdir(parents=True, exist_ok=True)

        _save_native_model(self._bat_model, _native_model_path(bat_path))
        _save_native_model(self._bowl_model, _native_model_path(bowl_path))
        import pickle
        try:
            with open(bat_path, "wb") as f:
                pickle.dump(self._bat_model, f)
            with open(bowl_path, "wb") as f:
                pickle.dump(self._bowl_model, f)
        except Exception as e:
            logger.warning("Could not dump pickle models: %s", e)

        print(f"  💾 Batting model saved  → {bat_path}")
        print(f"  💾 Bowling model saved  → {bowl_path}")
        logger.info("Models saved: bat=%s  bowl=%s", bat_path, bowl_path)
        return self

    # ──────────────────────────────────────────────────────────────────────────
    # LOAD
    # ──────────────────────────────────────────────────────────────────────────

    def load(
        self,
        bat_path: Optional[Path] = None,
        bowl_path: Optional[Path] = None,
    ) -> bool:
        """
        Disk se previously saved models load karo.

        Partial load bhi accept karta hai — agar sirf ek model mila
        to bhi True return karta hai (dusra role ke liye fallback work karega).

        Args:
            bat_path:  Custom batting model path (None → default)
            bowl_path: Custom bowling model path (None → default)

        Returns:
            True agar kam se kam ek model successfully load hua.
            False agar dependencies missing hain ya koi file nahi mili.
        """
        if not _check_deps():
            logger.warning("load(): numpy/xgboost missing — skip")
            return False

        bat_path = bat_path or _BAT_MODEL_PATH
        bowl_path = bowl_path or _BOWL_MODEL_PATH
        loaded = False

        for path, attr_name in (
            (bat_path, "_bat_model"),
            (bowl_path, "_bowl_model"),
        ):
            native_path = _native_model_path(path)
            if native_path.exists():
                try:
                    model = XGBRegressor()
                    model.load_model(native_path)
                    setattr(self, attr_name, model)
                    logger.info("Native XGBoost model loaded from: %s", native_path)
                    loaded = True
                    continue
                except Exception as exc:
                    logger.warning("Failed to load native model from %s: %s", native_path, exc)

            if path.exists():
                try:
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore", UserWarning)
                        with open(path, "rb") as f:
                            model = pickle.load(f)
                    setattr(self, attr_name, model)
                    try:
                        model.save_model(native_path)
                        logger.info("Migrated legacy model to native format: %s", native_path)
                    except Exception as exc:
                        logger.debug("Legacy model migration skipped for %s: %s", path, exc)
                    logger.info("Model loaded from: %s", path)
                    loaded = True
                except Exception as exc:
                    logger.warning("Failed to load model from %s: %s", path, exc)
            else:
                logger.debug("Model file not found: %s", path)

        if loaded:
            self._trained = True
        return loaded

    # ──────────────────────────────────────────────────────────────────────────
    # PREDICT — MAIN API
    # ──────────────────────────────────────────────────────────────────────────

    def predict(
        self,
        player_name: str,
        role: str,
        bat: Dict[str, Any],
        bowl: Dict[str, Any],
        conditions: Any,
    ) -> float:
        """
        Ek player ka expected Dream11 fantasy score predict karo.

        Role-based routing:
          BAT  → batting model only
          WK   → batting model (wicketkeepers primarily bat)
          BOWL → bowling model only
          AR   → batting × 0.55 + bowling × 0.45 blend

        Args:
            player_name: Display ke liye naam (sirf logging mein use hota hai)
            role:        "BAT" | "WK" | "BOWL" | "AR" (case-insensitive)
            bat:         Batting stats dict — stats.py batting_stats() format
            bowl:        Bowling stats dict — stats.py bowling_stats() format
            conditions:  MatchConditions object ya plain dict with keys:
                         pitch_type, is_day_night, dew_expected, is_playoff, venue_name

        Returns:
            Predicted fantasy pts as float (0.0–200.0).
            Returns 0.0 agar model ready nahi hai ya prediction fail ho jaaye —
            kabhi raise nahi karta (prediction_engine ke liye safe fallback).
        """
        if not self._trained:
            logger.debug(
                "predict(): model not trained — returning 0.0 for %s", player_name
            )
            return 0.0

        try:
            r = role.upper()

            if r in ("BAT", "WK"):
                return self.predict_batting(bat, conditions)

            elif r == "BOWL":
                return self.predict_bowling(bowl, conditions)

            elif r == "AR":
                return self.predict_allrounder(bat, bowl, conditions)

            else:
                logger.warning(
                    "predict(): unknown role '%s' for %s — falling back to batting",
                    role,
                    player_name,
                )
                return self.predict_batting(bat, conditions)

        except Exception as exc:
            logger.debug("predict() error for %s [%s]: %s", player_name, role, exc)
            return 0.0

    def predict_batting(
        self,
        bat: Dict[str, Any],
        conditions: Any,
    ) -> float:
        """
        Batting fantasy points predict karo.

        Primary path:  features.py ka full 40-feature vector
        Fallback path: 16-feature inline vector (prediction_engine.py compatible)

        Args:
            bat:        Batting stats dict
            conditions: Match conditions (dict ya MatchConditions object)

        Returns:
            Predicted batting pts (0.0–200.0). Never raises.
        """
        if self._bat_model is None:
            return 0.0
        try:
            feats = self._bat_vec(bat, conditions)
            if feats is None:
                return 0.0
            pred = float(self._bat_model.predict(feats)[0])
            return round(_clamp(pred, _MIN_PTS, _MAX_PTS), 2)
        except Exception as exc:
            logger.debug("predict_batting(): %s", exc)
            return 0.0

    def predict_bowling(
        self,
        bowl: Dict[str, Any],
        conditions: Any,
    ) -> float:
        """
        Bowling fantasy points predict karo.

        Primary path:  features.py ka full 35-feature vector
        Fallback path: 16-feature inline vector (prediction_engine.py compatible)

        Args:
            bowl:       Bowling stats dict
            conditions: Match conditions (dict ya MatchConditions object)

        Returns:
            Predicted bowling pts (0.0–200.0). Never raises.
        """
        if self._bowl_model is None:
            return 0.0
        try:
            feats = self._bowl_vec(bowl, conditions)
            if feats is None:
                return 0.0
            pred = float(self._bowl_model.predict(feats)[0])
            return round(_clamp(pred, _MIN_PTS, _MAX_PTS), 2)
        except Exception as exc:
            logger.debug("predict_bowling(): %s", exc)
            return 0.0

    def predict_allrounder(
        self,
        bat: Dict[str, Any],
        bowl: Dict[str, Any],
        conditions: Any,
        bat_weight: float = _AR_BAT_WEIGHT,
        bowl_weight: float = _AR_BOWL_WEIGHT,
    ) -> float:
        """
        AllRounder fantasy points predict karo — batting + bowling ka weighted blend.

        Default weights: bat×0.55 + bowl×0.45
        Custom weights bhi pass kar sakte ho agar koi AR predominantly bats ya bowls.

        Args:
            bat:         Batting stats dict
            bowl:        Bowling stats dict
            conditions:  Match conditions
            bat_weight:  Batting contribution weight (default: 0.55)
            bowl_weight: Bowling contribution weight (default: 0.45)

        Returns:
            Blended predicted pts (0.0–200.0). Never raises.
        """
        bp = self.predict_batting(bat, conditions)
        wp = self.predict_bowling(bowl, conditions)
        combined = bp * bat_weight + wp * bowl_weight
        return round(_clamp(combined, _MIN_PTS, _MAX_PTS), 2)

    # ──────────────────────────────────────────────────────────────────────────
    # EVALUATE
    # ──────────────────────────────────────────────────────────────────────────

    def evaluate(
        self,
        X_bat: Optional[Any] = None,
        y_bat: Optional[Any] = None,
        X_bowl: Optional[Any] = None,
        y_bowl: Optional[Any] = None,
        n_eval: int = 500,
    ) -> Dict[str, Dict[str, float]]:
        """
        Trained models ka RMSE + R² evaluate karo held-out test data pe.

        Args:
            X_bat, y_bat:   Test batting arrays (None → fresh synthetic data)
            X_bowl, y_bowl: Test bowling arrays (None → fresh synthetic data)
            n_eval:         Synthetic eval samples count (default: 500)

        Returns:
            {
              "batting": {"rmse": float, "r2": float, "samples": int},
              "bowling": {"rmse": float, "r2": float, "samples": int},
            }

        Raises:
            ModelNotTrainedError: agar train() ya load() pehle nahi hua
        """
        if not self._trained:
            raise ModelNotTrainedError("Pehle load() ya train() karo")

        if not _NP_AVAILABLE:
            return {}

        # Fresh test data (different seed se — training data se alag)
        if any(x is None for x in (X_bat, y_bat, X_bowl, y_bowl)):
            X_bat, y_bat, X_bowl, y_bowl = generate_training_data(
                n_batting=n_eval,
                n_bowling=n_eval,
                seed=999,  # alag seed — training data se overlap nahi hoga
            )

        results: Dict[str, Dict[str, float]] = {}

        for tag, mdl, X, y in (
            ("batting", self._bat_model, X_bat, y_bat),
            ("bowling", self._bowl_model, X_bowl, y_bowl),
        ):
            if mdl is None:
                results[tag] = {"rmse": -1.0, "r2": -1.0, "samples": 0}
                continue
            try:
                preds = mdl.predict(X)
                if _SKLEARN_AVAILABLE:
                    rmse = float(mean_squared_error(y, preds) ** 0.5)
                    r2 = float(r2_score(y, preds))
                else:
                    diff = np.array(preds) - np.array(y)
                    rmse = float(np.sqrt(np.mean(diff**2)))
                    ss_res = float(np.sum(diff**2))
                    ss_tot = float(np.sum((np.array(y) - np.mean(y)) ** 2))
                    r2 = 1.0 - (ss_res / ss_tot) if ss_tot > 0 else 0.0
                results[tag] = {
                    "rmse": round(rmse, 3),
                    "r2": round(r2, 4),
                    "samples": int(X.shape[0]),
                }
            except Exception as exc:
                logger.warning("evaluate() error for %s: %s", tag, exc)
                results[tag] = {"rmse": -1.0, "r2": -1.0, "samples": 0}

        return results

    # ──────────────────────────────────────────────────────────────────────────
    # CROSS VALIDATE
    # ──────────────────────────────────────────────────────────────────────────

    def cross_validate(
        self,
        k_folds: int = 5,
        n_synthetic: int = 1000,
        model_type: str = "batting",
    ) -> Dict[str, Any]:
        """
        k-fold cross-validation chalao — model generalization estimate karo.

        Args:
            k_folds:     Number of CV folds (default: 5)
            n_synthetic: Synthetic samples for CV (default: 1000)
            model_type:  "batting" ya "bowling"

        Returns:
            {
              "mean_rmse": float,
              "std_rmse":  float,
              "scores":    List[float],
              "folds":     int,
            }

        Raises:
            ModelNotTrainedError: agar train() ya load() pehle nahi hua
            ModelUnavailableError: agar dependencies missing hain
        """
        if not self._trained:
            raise ModelNotTrainedError("Pehle train() ya load() karo")
        if not _check_deps():
            raise ModelUnavailableError("numpy aur xgboost chahiye")

        is_bat = model_type.lower() == "batting"
        mdl = self._bat_model if is_bat else self._bowl_model
        if mdl is None:
            return {"mean_rmse": -1.0, "std_rmse": 0.0, "scores": [], "folds": 0}

        # Fresh synthetic data for CV
        X_bat, y_bat, X_bowl, y_bowl = generate_training_data(
            n_batting=n_synthetic,
            n_bowling=n_synthetic,
            seed=77,
        )
        X = X_bat if is_bat else X_bowl
        y = y_bat if is_bat else y_bowl

        kf = KFold(n_splits=k_folds, shuffle=True, random_state=42)
        scores = []

        for fold, (train_idx, val_idx) in enumerate(kf.split(X)):
            try:
                params = _XGB_PARAMS_BAT.copy() if is_bat else _XGB_PARAMS_BOWL.copy()
                params["n_estimators"] = 200  # faster CV
                fold_mdl = XGBRegressor(**params)
                fold_mdl.fit(
                    X[train_idx],
                    y[train_idx],
                    eval_set=[(X[val_idx], y[val_idx])],
                    verbose=False,
                )
                preds = fold_mdl.predict(X[val_idx])
                diff = np.array(preds) - np.array(y[val_idx])
                rmse = float(np.sqrt(np.mean(diff**2)))
                scores.append(round(rmse, 3))
                logger.debug("CV fold %d/%d RMSE: %.3f", fold + 1, k_folds, rmse)
            except Exception as exc:
                logger.warning("CV fold %d failed: %s", fold + 1, exc)

        return {
            "mean_rmse": round(float(np.mean(scores)), 3) if scores else -1.0,
            "std_rmse": round(float(np.std(scores)), 3) if scores else 0.0,
            "scores": scores,
            "folds": len(scores),
        }

    # ──────────────────────────────────────────────────────────────────────────
    # RETRAIN INCREMENTAL
    # ──────────────────────────────────────────────────────────────────────────

    def retrain_incremental(
        self,
        new_bat_rows: Optional[List[Dict[str, Any]]] = None,
        new_bowl_rows: Optional[List[Dict[str, Any]]] = None,
        save_after: bool = True,
        verbose: bool = True,
    ) -> "CricketModel":
        """
        Naye match data se model ko incrementally update karo.

        Real match results aane ke baad existing training data mein
        naya data add karke retrain karta hai.

        NOTE: Full retrain with augmented dataset — XGBoost warm_start
        reliable nahi hai regression mein, isliye full retrain better hai.

        Args:
            new_bat_rows:  List of batting stat dicts (stats.py format)
            new_bowl_rows: List of bowling stat dicts (stats.py format)
            save_after:    Retrain ke baad automatically save karo (default: True)
            verbose:       Progress print karo

        Returns:
            self — method chaining ke liye
        """
        if not _check_deps():
            raise ModelUnavailableError("numpy aur xgboost chahiye")

        if verbose:
            bat_n = len(new_bat_rows) if new_bat_rows else 0
            bowl_n = len(new_bowl_rows) if new_bowl_rows else 0
            print(
                f"  🔄 Incremental retrain: {bat_n} new batting rows, {bowl_n} new bowling rows"
            )

        # Base synthetic data + naya real data
        X_bat, y_bat, X_bowl, y_bowl = generate_training_data(
            n_batting=_DEFAULT_SYNTHETIC_SAMPLES,
            n_bowling=int(_DEFAULT_SYNTHETIC_SAMPLES * 0.9),
        )

        # Real data append karo agar diya hai
        if new_bat_rows and _FEATURES_AVAILABLE:
            try:
                new_feats = []
                new_labels = []
                for row in new_bat_rows:
                    vec = batting_dict_to_vector(row, row.get("conditions", {}))
                    if vec is not None and validate_feature_vector(
                        vec, BAT_FEATURE_COUNT
                    ):
                        new_feats.append(vec.flatten().tolist())
                        new_labels.append(float(row.get("actual_pts", 20.0)))
                if new_feats:
                    X_new = np.array(new_feats, dtype=np.float32)
                    y_new = np.array(new_labels, dtype=np.float32)
                    X_bat = np.vstack([X_bat, X_new])
                    y_bat = np.concatenate([y_bat, y_new])
                    if verbose:
                        print(
                            f"  ✅ {len(new_feats)} real batting rows added to training set"
                        )
            except Exception as exc:
                logger.warning("retrain_incremental: bat row append failed — %s", exc)

        if new_bowl_rows and _FEATURES_AVAILABLE:
            try:
                new_feats = []
                new_labels = []
                for row in new_bowl_rows:
                    vec = bowling_dict_to_vector(row, row.get("conditions", {}))
                    if vec is not None and validate_feature_vector(
                        vec, BOWL_FEATURE_COUNT
                    ):
                        new_feats.append(vec.flatten().tolist())
                        new_labels.append(float(row.get("actual_pts", 15.0)))
                if new_feats:
                    X_new = np.array(new_feats, dtype=np.float32)
                    y_new = np.array(new_labels, dtype=np.float32)
                    X_bowl = np.vstack([X_bowl, X_new])
                    y_bowl = np.concatenate([y_bowl, y_new])
                    if verbose:
                        print(
                            f"  ✅ {len(new_feats)} real bowling rows added to training set"
                        )
            except Exception as exc:
                logger.warning("retrain_incremental: bowl row append failed — %s", exc)

        # Full retrain on combined dataset
        self.train(
            X_bat=X_bat,
            y_bat=y_bat,
            X_bowl=X_bowl,
            y_bowl=y_bowl,
            verbose=verbose,
        )

        if save_after:
            self.save()

        return self

    # ──────────────────────────────────────────────────────────────────────────
    # FEATURE IMPORTANCE
    # ──────────────────────────────────────────────────────────────────────────

    def feature_importance(
        self,
        model_type: str = "batting",
        top_n: int = 15,
    ) -> List[Tuple[str, float]]:
        """
        Top N most important features return karo (XGBoost F-score based).

        SHAP-compatible feature names features.py se milte hain.
        Agar features.py available nahi hai to fallback names use hote hain.

        Args:
            model_type: "batting" ya "bowling"
            top_n:      Kitne features dikhane hain (default: 15)

        Returns:
            List[(feature_name, importance_score)] sorted descending by importance.
            Empty list agar model ready nahi hai.

        Raises:
            ModelNotTrainedError: agar train() ya load() pehle nahi hua
        """
        if not self._trained:
            raise ModelNotTrainedError("Pehle load() ya train() karo")

        is_bat = model_type.lower() == "batting"
        mdl = self._bat_model if is_bat else self._bowl_model
        if mdl is None:
            logger.warning("feature_importance(): %s model not available", model_type)
            return []

        # Feature names — features.py ya fallback
        if _FEATURES_AVAILABLE:
            names = (
                get_feature_names_batting() if is_bat else get_feature_names_bowling()
            )
        else:
            count = BAT_FEATURE_COUNT if is_bat else BOWL_FEATURE_COUNT
            names = [f"feature_{i:02d}" for i in range(count)]

        pairs = sorted(
            zip(names, mdl.feature_importances_.tolist()),
            key=lambda x: x[1],
            reverse=True,
        )
        return pairs[:top_n]

    # ──────────────────────────────────────────────────────────────────────────
    # PROPERTIES
    # ──────────────────────────────────────────────────────────────────────────

    @property
    def is_ready(self) -> bool:
        """True agar koi bhi model use ke liye ready hai."""
        return self._trained and (
            self._bat_model is not None or self._bowl_model is not None
        )

    @property
    def batting_ready(self) -> bool:
        """True agar batting model specifically ready hai."""
        return self._bat_model is not None

    @property
    def bowling_ready(self) -> bool:
        """True agar bowling model specifically ready hai."""
        return self._bowl_model is not None

    def status(self) -> Dict[str, Any]:
        """
        Model status dict return karo — health check ke liye useful.

        Returns:
            {
              "trained":        bool,
              "batting_ready":  bool,
              "bowling_ready":  bool,
              "numpy":          bool,
              "xgboost":        bool,
              "features_py":    bool,
              "sklearn":        bool,
            }
        """
        return {
            "trained": self._trained,
            "batting_ready": self._bat_model is not None,
            "bowling_ready": self._bowl_model is not None,
            "numpy": _NP_AVAILABLE,
            "xgboost": _XGB_AVAILABLE,
            "features_py": _FEATURES_AVAILABLE,
            "sklearn": _SKLEARN_AVAILABLE,
        }

    def __repr__(self) -> str:
        b = "✅" if self._bat_model else "❌"
        bw = "✅" if self._bowl_model else "❌"
        return (
            f"CricketModel(" f"batting={b}, bowling={bw}, " f"trained={self._trained})"
        )

    # ──────────────────────────────────────────────────────────────────────────
    # PRIVATE — FEATURE VECTOR BUILDERS
    # ──────────────────────────────────────────────────────────────────────────

    def _bat_vec(
        self,
        bat: Dict[str, Any],
        conditions: Any,
    ) -> Optional[Any]:
        """
        40-feature batting vector build karo.

        Two-tier approach:
          Tier 1: features.py ka full BattingFeatures vector (preferred)
          Tier 2: 16-feature inline vector (prediction_engine.py compatible fallback)

        Returns numpy array of shape (1, N) ya None agar build fail ho.
        """
        if not _NP_AVAILABLE:
            return None

        # ── Tier 1: Full 40-feature vector via features.py ──────────────────
        if _FEATURES_AVAILABLE:
            try:
                vec = batting_dict_to_vector(bat, conditions)
                if vec is not None and validate_feature_vector(vec, BAT_FEATURE_COUNT):
                    return vec.reshape(1, -1)
            except Exception as exc:
                logger.debug("_bat_vec tier-1 failed: %s", exc)

        # ── Tier 2: 16-feature fallback ─────────────────────────────────────
        try:
            ctx = _to_ctx(conditions)
            r = bat.get("recent_scores", [])
            ra5 = sum(r[:5]) / max(len(r[:5]), 1) if r else 0.0
            pt = getattr(ctx, "pitch_type", "BALANCED")

            return np.array(
                [
                    [
                        bat.get("career_avg", 0.0),
                        bat.get("career_sr", 0.0),
                        bat.get("venue_avg", 0.0),
                        ra5,
                        bat.get("form_rating", 0.0),
                        bat.get("consistency_rating", 0.0),
                        bat.get("pp_sr", 0.0),
                        bat.get("death_sr", 0.0),
                        bat.get("impact_score", 0.0),
                        bat.get("matches_played", 0.0),
                        1.0 if pt == "BATTING" else 0.0,
                        1.0 if pt == "BOWLING" else 0.0,
                        1.0 if pt == "SPIN" else 0.0,
                        1.0 if getattr(ctx, "is_day_night", False) else 0.0,
                        1.0 if getattr(ctx, "dew_expected", False) else 0.0,
                        1.0 if getattr(ctx, "is_playoff", False) else 0.0,
                    ]
                ],
                dtype=np.float32,
            )
        except Exception as exc:
            logger.debug("_bat_vec tier-2 fallback failed: %s", exc)
            return None

    def _bowl_vec(
        self,
        bowl: Dict[str, Any],
        conditions: Any,
    ) -> Optional[Any]:
        """
        35-feature bowling vector build karo.

        Two-tier approach:
          Tier 1: features.py ka full BowlingFeatures vector (preferred)
          Tier 2: 16-feature inline vector (prediction_engine.py compatible fallback)

        Returns numpy array of shape (1, N) ya None agar build fail ho.
        """
        if not _NP_AVAILABLE:
            return None

        # ── Tier 1: Full 35-feature vector via features.py ──────────────────
        if _FEATURES_AVAILABLE:
            try:
                vec = bowling_dict_to_vector(bowl, conditions)
                if vec is not None and validate_feature_vector(vec, BOWL_FEATURE_COUNT):
                    return vec.reshape(1, -1)
            except Exception as exc:
                logger.debug("_bowl_vec tier-1 failed: %s", exc)

        # ── Tier 2: 16-feature fallback ─────────────────────────────────────
        try:
            ctx = _to_ctx(conditions)
            rw = bowl.get("recent_wickets", [])
            rw5 = sum(rw[:5]) / max(len(rw[:5]), 1) if rw else 0.0
            pt = getattr(ctx, "pitch_type", "BALANCED")

            return np.array(
                [
                    [
                        bowl.get("career_wickets_per_match", 0.0),
                        bowl.get("career_economy", 8.5),
                        bowl.get("venue_wickets_per_match", 0.0),
                        rw5,
                        bowl.get("form_rating", 0.0),
                        bowl.get("consistency_rating", 0.0),
                        bowl.get("pp_economy", 8.5),
                        bowl.get("death_economy", 9.0),
                        bowl.get("avg_maidens", 0.0),
                        bowl.get("matches_played", 0.0),
                        1.0 if pt in ("BOWLING", "PACE") else 0.0,
                        1.0 if pt == "SPIN" and bowl.get("spin_type") else 0.0,
                        1.0 if pt == "PACE" and bowl.get("pace_type") else 0.0,
                        1.0 if getattr(ctx, "is_day_night", False) else 0.0,
                        1.0 if getattr(ctx, "dew_expected", False) else 0.0,
                        1.0 if getattr(ctx, "is_playoff", False) else 0.0,
                    ]
                ],
                dtype=np.float32,
            )
        except Exception as exc:
            logger.debug("_bowl_vec tier-2 fallback failed: %s", exc)
            return None


# ─────────────────────────────────────────────────────────────────────────────
# MODULE-LEVEL SINGLETON  (prediction_engine.py drop-in)
# ─────────────────────────────────────────────────────────────────────────────

_singleton: Optional[CricketModel] = None
_singleton_lock: threading.Lock = threading.Lock()


def load_models(
    bat_path: Optional[Path] = None,
    bowl_path: Optional[Path] = None,
) -> CricketModel:
    """
    Thread-safe singleton CricketModel return karo.

    Pehli call pe disk se models load karta hai,
    baad ki calls mein cached instance return karta hai —
    har API request pe disk I/O avoid karne ke liye.

    prediction_engine.py mein drop-in use:
        from ml.model import load_models
        model = load_models()
        pts   = model.predict(name, role, bat, bowl, conditions)

    Args:
        bat_path:  Custom batting model path (None → default)
        bowl_path: Custom bowling model path (None → default)

    Returns:
        Shared CricketModel instance (loaded or untrained).
    """
    global _singleton
    if _singleton is None:
        with _singleton_lock:
            if _singleton is None:  # double-checked locking
                _singleton = CricketModel()
                ok = _singleton.load(bat_path, bowl_path)
                if not ok:
                    logger.warning(
                        "load_models(): no saved models found at %s — "
                        "run 'python3 ml/model.py --train' first",
                        _MODEL_DIR,
                    )
    return _singleton


def reset_singleton() -> None:
    """
    Singleton ko reset karo — mainly testing ke liye.
    Production mein zaroorat nahi hoti.
    """
    global _singleton
    with _singleton_lock:
        _singleton = None
    logger.debug("CricketModel singleton reset")


def train_and_save(
    n_samples: int = _DEFAULT_SYNTHETIC_SAMPLES,
    bat_path: Optional[Path] = None,
    bowl_path: Optional[Path] = None,
    verbose: bool = True,
) -> CricketModel:
    """
    Convenience function: ek baar mein train karo aur save karo.

    Singleton bhi update karta hai — baad ki load_models() calls
    naye trained models use karenge bina restart ke.

    Args:
        n_samples: Training samples count (default: 3000)
        bat_path:  Custom batting model save path (None → default)
        bowl_path: Custom bowling model save path (None → default)
        verbose:   Progress print karo

    Returns:
        Trained + saved CricketModel instance.

    CLI equivalent:
        python3 ml/model.py --train --samples 3000
    """
    global _singleton
    model = CricketModel()
    model.train(n_synthetic=n_samples, verbose=verbose)
    model.save(bat_path, bowl_path)

    with _singleton_lock:
        _singleton = model  # singleton ko fresh model se update karo

    return model


# ─────────────────────────────────────────────────────────────────────────────
# STANDALONE CLI / DEMO
# ─────────────────────────────────────────────────────────────────────────────


def _demo_player_stats() -> Tuple[Dict, Dict, Dict]:
    """Demo stats — Wankhede batting pitch, D/N match."""
    bat = {
        "career_avg": 48.5,
        "career_sr": 142.0,
        "career_matches": 130,
        "career_runs": 4100,
        "career_fours": 350,
        "career_sixes": 155,
        "career_fifties": 28,
        "career_hundreds": 7,
        "recent_scores": [72, 15, 88, 40, 55],
        "form_rating": 7.8,
        "consistency_rating": 7.0,
        "venue_avg": 54.0,
        "venue_sr": 145.0,
        "venue_matches": 22,
        "venue_fifties": 8,
        "venue_boundary_rate": 0.40,
        "pp_sr": 148.0,
        "pp_avg": 38.0,
        "mid_sr": 138.0,
        "mid_avg": 50.0,
        "death_sr": 168.0,
        "death_avg": 25.0,
        "impact_score": 78.0,
        "big_match_avg": 55.0,
        "pressure_index": 8.2,
        "opposition_strength": 0.70,
        "matches_played": 130,
    }
    bowl = {
        "career_wickets_per_match": 2.1,
        "career_economy": 6.8,
        "career_matches": 100,
        "career_wickets": 210,
        "career_bbm": 6,
        "career_avg": 22.0,
        "avg_maidens": 0.8,
        "lbw_bowled_pct": 0.30,
        "recent_wickets": [3, 1, 2, 0, 4],
        "form_rating": 8.0,
        "consistency_rating": 7.5,
        "venue_wickets_per_match": 2.4,
        "venue_economy": 6.5,
        "venue_matches": 18,
        "venue_dot_pct": 0.45,
        "pp_economy": 6.5,
        "pp_wickets_rate": 1.4,
        "mid_economy": 6.8,
        "mid_wickets_rate": 1.8,
        "death_economy": 8.5,
        "death_wickets_rate": 1.0,
        "pace_type": True,
        "spin_type": False,
        "medium_type": False,
        "opposition_batting_strength": 0.60,
        "matches_played": 100,
    }
    conditions = {
        "pitch_type": "BATTING",
        "venue_name": "Wankhede Stadium",
        "venue_tier": "neutral",
        "is_day_night": True,
        "dew_expected": True,
        "is_playoff": False,
    }
    return bat, bowl, conditions


def _demo_predict(model: CricketModel) -> None:
    """Sample predictions print karo — 4 player roles."""
    bat, bowl, conditions = _demo_player_stats()

    print("\n  📊 Sample Predictions  (Wankhede • Batting pitch • D/N • Dew)")
    print("  " + "─" * 56)
    players = [
        ("Rohit Sharma", "BAT"),
        ("Jasprit Bumrah", "BOWL"),
        ("Hardik Pandya", "AR"),
        ("KL Rahul", "WK"),
    ]
    for name, role in players:
        pts = model.predict(name, role, bat, bowl, conditions)
        bar = "█" * int(pts / 5)
        print(f"    [{role:<4}] {name:<20}  {pts:>6.1f} pts  {bar}")
    print()


def _main() -> None:
    import argparse

    logging.basicConfig(
        level=logging.WARNING,
        format="%(levelname)s | %(name)s | %(message)s",
    )

    ap = argparse.ArgumentParser(
        description="Cricket AI — model.py CLI v2.0",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python3 ml/model.py --train                   # Pehli baar — 3000 samples
  python3 ml/model.py --train --samples 5000    # Zyada samples train karo
  python3 ml/model.py --test                    # Sample predictions test karo
  python3 ml/model.py --importance              # Top 15 features dekho
  python3 ml/model.py --eval                    # RMSE + R² evaluate karo
  python3 ml/model.py --cv                      # 5-fold cross validation
  python3 ml/model.py --status                  # Model status check karo
        """,
    )
    ap.add_argument("--train", action="store_true", help="Models train aur save karo")
    ap.add_argument("--test", action="store_true", help="Sample predictions chalao")
    ap.add_argument(
        "--importance",
        action="store_true",
        help="Feature importance print karo (top 15)",
    )
    ap.add_argument("--eval", action="store_true", help="RMSE + R² evaluation chalao")
    ap.add_argument("--cv", action="store_true", help="5-fold cross validation chalao")
    ap.add_argument(
        "--status", action="store_true", help="Model status + dependency check"
    )
    ap.add_argument(
        "--samples",
        type=int,
        default=_DEFAULT_SYNTHETIC_SAMPLES,
        help=f"Training samples count (default: {_DEFAULT_SYNTHETIC_SAMPLES})",
    )
    args = ap.parse_args()

    # Default: test chalao
    if not any(
        [args.train, args.test, args.importance, args.eval, args.cv, args.status]
    ):
        args.test = True

    print("\n" + "═" * 60)
    print("  Cricket AI — model.py v2.0")
    print("═" * 60)

    # Status / dependency check
    if args.status or True:  # always print at start
        print("\n  🔍 Dependency Status:")
        print(f"     numpy    : {'✅' if _NP_AVAILABLE  else '❌ pip install numpy'}")
        print(f"     xgboost  : {'✅' if _XGB_AVAILABLE else '❌ pip install xgboost'}")
        print(
            f"     sklearn  : {'✅' if _SKLEARN_AVAILABLE else '⚠️  optional (eval ke liye)'}"
        )
        print(
            f"     features : {'✅' if _FEATURES_AVAILABLE else '⚠️  features.py nahi mila'}"
        )

    if not _check_deps():
        print("\n  ❌ Critical dependencies missing — install karo aur dobara try karo")
        sys.exit(1)

    model = CricketModel()

    # ── TRAIN ─────────────────────────────────────────────────────────────────
    if args.train:
        print(f"\n  🏋️  Training ({args.samples} synthetic samples)...")
        model.train(n_synthetic=args.samples, verbose=True)
        model.save()

    # ── LOAD (agar train nahi kiya) ───────────────────────────────────────────
    else:
        print("\n  📂 Saved models load ho rahe hain...")
        ok = model.load()
        if ok:
            print("  ✅ Models loaded!")
        else:
            print(
                "\n  ⚠️  Saved models nahi mile.\n"
                "     Pehle train karo:\n"
                "       python3 ml/model.py --train"
            )
            if not (args.status):
                sys.exit(1)

    # ── STATUS DETAIL ─────────────────────────────────────────────────────────
    if args.status:
        s = model.status()
        print("\n  📊 Model Status:")
        for k, v in s.items():
            icon = "✅" if v else "❌"
            print(f"     {k:<20}: {icon} {v}")

    # ── TEST PREDICTIONS ──────────────────────────────────────────────────────
    if args.test:
        _demo_predict(model)

    # ── EVALUATE ──────────────────────────────────────────────────────────────
    if args.eval:
        print("\n  📈 Model Evaluation (500 held-out samples)...")
        results = model.evaluate(n_eval=500)
        for tag, metrics in results.items():
            if metrics.get("samples", 0) > 0:
                print(f"\n  {tag.title()} Model:")
                print(f"     RMSE    : {metrics['rmse']:.3f} pts")
                print(f"     R²      : {metrics['r2']:.4f}")
                print(f"     Samples : {metrics['samples']}")

    # ── CROSS VALIDATION ──────────────────────────────────────────────────────
    if args.cv:
        for mtype in ("batting", "bowling"):
            print(f"\n  🔄 {mtype.title()} 5-Fold Cross Validation (1000 samples)...")
            cv = model.cross_validate(k_folds=5, n_synthetic=1000, model_type=mtype)
            print(f"     Mean RMSE : {cv['mean_rmse']:.3f} pts")
            print(f"     Std  RMSE : {cv['std_rmse']:.3f} pts")
            print(f"     Fold scores: {cv['scores']}")

    # ── FEATURE IMPORTANCE ────────────────────────────────────────────────────
    if args.importance:
        for mtype in ("batting", "bowling"):
            imp = model.feature_importance(mtype, top_n=15)
            print(f"\n  🏆 Top 15 {mtype.title()} Features:")
            print(f"  {'#':>3}  {'Feature':<30} {'Score':>7}  Bar")
            print("  " + "─" * 60)
            for rank, (name, score) in enumerate(imp, 1):
                bar = "█" * max(1, int(score * 300))
                print(f"  {rank:>3}. {name:<30} {score:.4f}  {bar}")

    print("\n" + "═" * 60 + "\n")


if __name__ == "__main__":
    _main()