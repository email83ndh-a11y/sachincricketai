#!/usr/bin/env python3
"""
migrate_to_postgres_fixed.py
Cricket AI — SQLite → PostgreSQL Migration (Fixed & Production-Ready)

Run karo project root se:
    python3 migrate_to_postgres_fixed.py

SQLite data:
    ball_by_ball      : 3,611,664 rows  (~5-10 min)
    player_match_stats:   112,164 rows
    matches           :     5,138 rows
    players           :     3,587 rows
    + 10 more tables
"""

import os, sys, sqlite3, time, logging
from datetime import datetime

try:
    import psycopg2, psycopg2.extras, psycopg2.extensions
except ImportError:
    print("❌  psycopg2 missing.  Run:  pip install psycopg2-binary"); sys.exit(1)

try:
    from dotenv import load_dotenv; load_dotenv()
except ImportError:
    pass

# ── Logging ──────────────────────────────────────────────────────────────────
logging.basicConfig(level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("migrate")

# ── Config ───────────────────────────────────────────────────────────────────
SQLITE_DB   = os.getenv("SQLITE_DB",   "database/cricket_ai.db")
PG_HOST     = os.getenv("DB_HOST",     "localhost")
PG_PORT     = int(os.getenv("DB_PORT", "5432"))
PG_DB       = os.getenv("DB_NAME",     "cricket_ai")
PG_USER     = os.getenv("DB_USER",     "cricket_user")
PG_PASSWORD = os.getenv("DB_PASSWORD", "root157")
BATCH_SIZE  = 1000   # execute_values page size

# ── Connections ───────────────────────────────────────────────────────────────
def sqlite_conn():
    if not os.path.exists(SQLITE_DB):
        log.error(f"SQLite DB not found: {SQLITE_DB}"); sys.exit(1)
    c = sqlite3.connect(SQLITE_DB)
    c.row_factory = sqlite3.Row
    return c

def pg_conn():
    try:
        c = psycopg2.connect(host=PG_HOST, port=PG_PORT, dbname=PG_DB,
                             user=PG_USER, password=PG_PASSWORD, connect_timeout=10)
        c.autocommit = False
        return c
    except Exception as e:
        log.error(f"PostgreSQL connect failed: {e}")
        log.error(f"  host={PG_HOST} port={PG_PORT} db={PG_DB} user={PG_USER}")
        sys.exit(1)

# ── Schema (init_db se better — single source of truth) ─────────────────────
def create_pg_schema(pg):
    """
    database.py ka init_db() use karo — isi file ko schema authority maano.
    Ye approach ensure karta hai schema hamesha database.py se sync rahe.
    """
    log.info("Loading schema from backend/database.py ...")
    sys.path.insert(0, os.getcwd())
    try:
        import backend.database as db
        db.init_db()
        log.info("✅  PostgreSQL schema ready (via database.init_db)")
    except Exception as e:
        log.error(f"init_db failed: {e}")
        log.error("Manually run:  PYTHONPATH=. python3 backend/database.py")
        sys.exit(1)

# ── Helpers ───────────────────────────────────────────────────────────────────
def bool_v(v):
    """SQLite 0/1 → Python bool"""
    return None if v is None else bool(int(v))

def batch_insert(pg_cur, table, cols, rows, on_conflict="ON CONFLICT DO NOTHING"):
    if not rows:
        return
    sql = f"INSERT INTO {table} ({','.join(cols)}) VALUES %s {on_conflict}"
    psycopg2.extras.execute_values(pg_cur, sql, rows, page_size=BATCH_SIZE)

def reset_seq(pg_cur, table, pk="id"):
    try:
        pg_cur.execute(
            f"SELECT setval('{table}_{pk}_seq', COALESCE((SELECT MAX({pk}) FROM {table}),1))")
    except Exception:
        pass  # seq may not exist (TEXT pk tables like matches)

def table_exists_sqlite(sq_cur, table):
    sq_cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,))
    return sq_cur.fetchone() is not None

# ── Per-table migrators ───────────────────────────────────────────────────────

def mig_matches(sq, pg):
    bool_cols = {"is_playoff"}
    sq_cur = sq.cursor()
    sq_cur.execute("SELECT COUNT(*) FROM matches"); total = sq_cur.fetchone()[0]
    sq_cur.execute("SELECT * FROM matches")
    cols = [d[0] for d in sq_cur.description]
    pg_cur = pg.cursor(); batch = []; done = 0; t0 = time.time()
    for row in sq_cur:
        r = dict(row)
        batch.append(tuple(bool_v(r[c]) if c in bool_cols else r[c] for c in cols))
        if len(batch) >= BATCH_SIZE:
            batch_insert(pg_cur, "matches", cols, batch)
            pg.commit(); done += len(batch); batch = []
    if batch:
        batch_insert(pg_cur, "matches", cols, batch); pg.commit(); done += len(batch)
    log.info(f"  ✅  matches: {done:,}/{total:,}  ({time.time()-t0:.1f}s)")

def mig_players(sq, pg):
    bool_cols = {"is_active"}
    sq_cur = sq.cursor()
    sq_cur.execute("SELECT * FROM players")
    cols = [d[0] for d in sq_cur.description]
    pg_cur = pg.cursor(); batch = []
    for row in sq_cur:
        r = dict(row)
        batch.append(tuple(bool_v(r[c]) if c in bool_cols else r[c] for c in cols))
    batch_insert(pg_cur, "players", cols, batch)
    reset_seq(pg_cur, "players"); pg.commit()
    log.info(f"  ✅  players: {len(batch):,}")

def mig_venues(sq, pg):
    sq_cur = sq.cursor()
    sq_cur.execute("SELECT * FROM venues")
    cols = [d[0] for d in sq_cur.description]
    pg_cur = pg.cursor(); batch = []
    for row in sq_cur:
        batch.append(tuple(dict(row)[c] for c in cols))
    batch_insert(pg_cur, "venues", cols, batch)
    reset_seq(pg_cur, "venues"); pg.commit()
    log.info(f"  ✅  venues: {len(batch):,}")

def mig_users(sq, pg):
    """
    SQLite users table mein phone column NAHI hai (baad mein add hua PG migration se).
    Hum SQLite columns as-is lenge aur phone=NULL set karenge.
    """
    bool_cols = {"is_active"}
    sq_cur = sq.cursor()
    sq_cur.execute("SELECT * FROM users")
    sqlite_cols = [d[0] for d in sq_cur.description]
    # PG mein phone col hai, SQLite mein nahi — explicitly handle karo
    pg_cols = sqlite_cols + (["phone"] if "phone" not in sqlite_cols else [])
    pg_cur = pg.cursor(); batch = []
    for row in sq_cur:
        r = dict(row)
        vals = tuple(bool_v(r[c]) if c in bool_cols else r[c] for c in sqlite_cols)
        if "phone" not in sqlite_cols:
            vals = vals + (None,)
        batch.append(vals)
    if batch:
        batch_insert(pg_cur, "users", pg_cols, batch)
        reset_seq(pg_cur, "users"); pg.commit()
    log.info(f"  ✅  users: {len(batch):,}")

def mig_ball_by_ball(sq, pg):
    """Largest table — 3.6M rows. Batched with live progress."""
    bool_cols = {"is_wide","is_noball","is_bye","is_legbye","is_boundary","is_six","is_wicket"}
    sq_cur = sq.cursor()
    sq_cur.execute("SELECT COUNT(*) FROM ball_by_ball"); total = sq_cur.fetchone()[0]
    sq_cur.execute("SELECT * FROM ball_by_ball")
    cols = [d[0] for d in sq_cur.description]
    pg_cur = pg.cursor(); batch = []; done = 0; t0 = time.time()
    for row in sq_cur:
        r = dict(row)
        batch.append(tuple(bool_v(r[c]) if c in bool_cols else r[c] for c in cols))
        if len(batch) >= BATCH_SIZE:
            batch_insert(pg_cur, "ball_by_ball", cols, batch)
            pg.commit(); done += len(batch); batch = []
            if done % 100_000 == 0:
                pct = done*100//total; elapsed = time.time()-t0
                speed = done/elapsed if elapsed else 0
                eta = (total-done)/speed if speed else 0
                log.info(f"  ball_by_ball: {done:,}/{total:,} ({pct}%) "
                         f"— {elapsed:.0f}s elapsed, ETA {eta:.0f}s")
    if batch:
        batch_insert(pg_cur, "ball_by_ball", cols, batch)
        pg.commit(); done += len(batch)
    reset_seq(pg_cur, "ball_by_ball"); pg.commit()
    log.info(f"  ✅  ball_by_ball: {done:,}  ({time.time()-t0:.0f}s)")

def mig_player_match_stats(sq, pg):
    bool_cols = {"got_out","is_fifty","is_hundred","is_duck"}
    sq_cur = sq.cursor()
    sq_cur.execute("SELECT COUNT(*) FROM player_match_stats"); total = sq_cur.fetchone()[0]
    sq_cur.execute("SELECT * FROM player_match_stats")
    cols = [d[0] for d in sq_cur.description]
    pg_cur = pg.cursor(); batch = []; done = 0; t0 = time.time()
    for row in sq_cur:
        r = dict(row)
        batch.append(tuple(bool_v(r[c]) if c in bool_cols else r[c] for c in cols))
        if len(batch) >= BATCH_SIZE:
            batch_insert(pg_cur, "player_match_stats", cols, batch)
            pg.commit(); done += len(batch); batch = []
    if batch:
        batch_insert(pg_cur, "player_match_stats", cols, batch)
        pg.commit(); done += len(batch)
    reset_seq(pg_cur, "player_match_stats"); pg.commit()
    log.info(f"  ✅  player_match_stats: {done:,}  ({time.time()-t0:.1f}s)")

def mig_prediction_log(sq, pg):
    """
    CRITICAL: SQLite mein error_pts regular column hai.
    PostgreSQL mein GENERATED ALWAYS AS STORED hai — INSERT mein include mat karo.
    """
    sq_cur = sq.cursor()
    sq_cur.execute("SELECT * FROM prediction_log")
    all_cols = [d[0] for d in sq_cur.description]
    insert_cols = [c for c in all_cols if c != "error_pts"]  # ← skip generated col
    pg_cur = pg.cursor(); batch = []
    for row in sq_cur:
        r = dict(row)
        batch.append(tuple(r[c] for c in insert_cols))
    if batch:
        batch_insert(pg_cur, "prediction_log", insert_cols, batch)
        reset_seq(pg_cur, "prediction_log", pk="log_id"); pg.commit()
    log.info(f"  ✅  prediction_log: {len(batch):,}")

def mig_live_matches(sq, pg):
    bool_cols = {"squad_fetched","xi_confirmed","weather_fetched"}
    sq_cur = sq.cursor()
    sq_cur.execute("SELECT * FROM live_matches")
    cols = [d[0] for d in sq_cur.description]
    pg_cur = pg.cursor(); batch = []
    for row in sq_cur:
        r = dict(row)
        batch.append(tuple(bool_v(r[c]) if c in bool_cols else r[c] for c in cols))
    if batch:
        batch_insert(pg_cur, "live_matches", cols, batch)
        reset_seq(pg_cur, "live_matches"); pg.commit()
    log.info(f"  ✅  live_matches: {len(batch):,}")

def mig_simple(sq, pg, table, bool_cols=set(), pk="id"):
    """Generic migrator for tables with no special logic."""
    sq_cur = sq.cursor()
    if not table_exists_sqlite(sq_cur, table):
        log.info(f"  ⏭️   {table}: not in SQLite — skip (will be empty in PG)")
        return
    sq_cur.execute(f"SELECT COUNT(*) FROM '{table}'"); total = sq_cur.fetchone()[0]
    if total == 0:
        log.info(f"  ⏭️   {table}: 0 rows — skip"); return
    sq_cur.execute(f"SELECT * FROM '{table}'")
    cols = [d[0] for d in sq_cur.description]
    pg_cur = pg.cursor(); batch = []
    for row in sq_cur:
        r = dict(row)
        batch.append(tuple(bool_v(r[c]) if c in bool_cols else r[c] for c in cols))
        if len(batch) >= BATCH_SIZE:
            batch_insert(pg_cur, table, cols, batch); pg.commit(); batch = []
    if batch:
        batch_insert(pg_cur, table, cols, batch); pg.commit()
    if pk:
        reset_seq(pg_cur, table, pk=pk); pg.commit()
    log.info(f"  ✅  {table}: {total:,}")

# ── Verification ──────────────────────────────────────────────────────────────
def verify(sq, pg):
    print("\n" + "="*62)
    print("  VERIFICATION — SQLite vs PostgreSQL row counts")
    print("="*62)
    tables = [
        ("matches",            None),
        ("players",            None),
        ("venues",             None),
        ("users",              None),
        ("subscriptions",      None),
        ("payments",           None),
        ("ball_by_ball",       None),
        ("player_match_stats", None),
        ("player_credits",     None),
        ("player_ownership",   None),
        ("playing_xi",         None),
        ("live_matches",       None),
        ("match_weather",      None),
        ("prediction_log",     None),
        ("model_versions",     None),
        ("audit_log",          None),
        ("api_cache",          None),
        ("feature_store",      None),
        ("otp_codes",          "sqlite_skip"),  # doesn't exist in SQLite
    ]
    sq_cur = sq.cursor(); pg_cur = pg.cursor(); all_ok = True
    for table, flag in tables:
        if flag == "sqlite_skip":
            pg_cur.execute(f"SELECT COUNT(*) FROM {table}")
            pg_cnt = pg_cur.fetchone()[0]
            print(f"  ✅  {table:<30}  (new table, PG={pg_cnt})")
            continue
        sq_cur.execute(f"SELECT COUNT(*) FROM '{table}'")
        sq_cnt = sq_cur.fetchone()[0]
        pg_cur.execute(f"SELECT COUNT(*) FROM {table}")
        pg_cnt = pg_cur.fetchone()[0]
        ok = sq_cnt == pg_cnt
        status = "✅" if ok else "⚠️ MISMATCH"
        if not ok: all_ok = False
        print(f"  {status}  {table:<30}  SQLite={sq_cnt:>9,}  PG={pg_cnt:>9,}")
    print("="*62)
    if all_ok:
        print("  🎉  Migration COMPLETE — all counts match!")
    else:
        print("  ⚠️   Some mismatches — check logs above")
    print("="*62)

# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    print("="*62)
    print("  Cricket AI  —  SQLite → PostgreSQL Migration")
    print("="*62)
    print(f"  SQLite  : {SQLITE_DB}")
    print(f"  Postgres: {PG_USER}@{PG_HOST}:{PG_PORT}/{PG_DB}")
    print("="*62)

    sq = sqlite_conn()
    pg = pg_conn()
    log.info("Both DBs connected ✓")

    # Step 1: Create schema via database.py
    log.info("Step 1/3 — Creating PostgreSQL schema")
    create_pg_schema(pg)

    # Step 2: Migrate data in FK-dependency order
    log.info("Step 2/3 — Migrating data")
    t_start = time.time()

    log.info("→  matches")
    mig_matches(sq, pg)

    log.info("→  players")
    mig_players(sq, pg)

    log.info("→  venues")
    mig_venues(sq, pg)

    log.info("→  users")
    mig_users(sq, pg)

    log.info("→  subscriptions")
    mig_simple(sq, pg, "subscriptions")

    log.info("→  payments")
    mig_simple(sq, pg, "payments")

    log.info("→  audit_log")
    mig_simple(sq, pg, "audit_log")

    log.info("→  api_cache  (TEXT pk — no seq)")
    mig_simple(sq, pg, "api_cache", pk=None)

    log.info("→  model_versions")
    mig_simple(sq, pg, "model_versions", bool_cols={"is_active"})

    log.info("→  ball_by_ball  (3.6M rows — ~5 min)")
    mig_ball_by_ball(sq, pg)

    log.info("→  live_matches")
    mig_live_matches(sq, pg)

    log.info("→  match_weather")
    mig_simple(sq, pg, "match_weather", bool_cols={"dew_expected"})

    log.info("→  player_match_stats  (112K rows)")
    mig_player_match_stats(sq, pg)

    log.info("→  player_ownership")
    mig_simple(sq, pg, "player_ownership")

    log.info("→  player_credits")
    mig_simple(sq, pg, "player_credits")

    log.info("→  playing_xi")
    mig_simple(sq, pg, "playing_xi", bool_cols={"is_captain","is_keeper","is_confirmed"})

    log.info("→  prediction_log  (error_pts = GENERATED col, skip from INSERT)")
    mig_prediction_log(sq, pg)

    log.info("→  feature_store")
    mig_simple(sq, pg, "feature_store")

    # otp_codes: SQLite mein nahi hai — PG mein empty table already create ho gayi
    log.info("→  otp_codes: SQLite mein nahi — PG mein empty table already ready ✓")

    total_time = time.time() - t_start
    log.info(f"Data migration done in {total_time:.0f}s ({total_time/60:.1f} min)")

    # Step 3: Verify
    log.info("Step 3/3 — Verification")
    verify(sq, pg)

    sq.close(); pg.close()

if __name__ == "__main__":
    main()