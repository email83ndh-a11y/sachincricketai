import os, sys, sqlite3, time, logging
from dotenv import load_dotenv
load_dotenv()
import psycopg2, psycopg2.extras

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)-8s | %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("migrate")

SQLITE_DB   = "database/cricket_ai.db"
PG_HOST     = os.getenv("DB_HOST", "localhost")
PG_PORT     = int(os.getenv("DB_PORT", "5432"))
PG_DB       = os.getenv("DB_NAME", "cricket_ai")
PG_USER     = os.getenv("DB_USER", "cricket_user")
PG_PASSWORD = os.getenv("DB_PASSWORD", "root157")
BATCH       = 1000

def bool_v(v): return None if v is None else bool(int(v))
def reset_seq(cur, t, pk="id"):
    try: cur.execute(f"SELECT setval('{t}_{pk}_seq', COALESCE((SELECT MAX({pk}) FROM {t}),1))")
    except: pass

sq = sqlite3.connect(SQLITE_DB); sq.row_factory = sqlite3.Row
pg = psycopg2.connect(host=PG_HOST, port=PG_PORT, dbname=PG_DB, user=PG_USER, password=PG_PASSWORD)
pg.autocommit = False
log.info("Connected to both DBs")

sys.path.insert(0, "."); import backend.database as db; db.init_db()
log.info("Schema ready")

def mig(table, bool_cols=set(), pk="id", skip_cols=set()):
    sq_cur = sq.cursor()
    sq_cur.execute(f"SELECT COUNT(*) FROM '{table}'"); total = sq_cur.fetchone()[0]
    if total == 0: log.info(f"  skip {table} (0 rows)"); return
    sq_cur.execute(f"SELECT * FROM '{table}'")
    cols = [d[0] for d in sq_cur.description]
    ins_cols = [c for c in cols if c not in skip_cols]
    pg_cur = pg.cursor(); batch = []; done = 0; t0 = time.time()
    for row in sq_cur:
        r = dict(row)
        batch.append(tuple(bool_v(r[c]) if c in bool_cols else r[c] for c in ins_cols))
        if len(batch) >= BATCH:
            psycopg2.extras.execute_values(pg_cur, f"INSERT INTO {table} ({','.join(ins_cols)}) VALUES %s ON CONFLICT DO NOTHING", batch, page_size=BATCH)
            pg.commit(); done += len(batch); batch = []
            if table == "ball_by_ball" and done % 100000 == 0:
                log.info(f"  ball_by_ball: {done:,}/{total:,} ({done*100//total}%) {time.time()-t0:.0f}s")
    if batch:
        psycopg2.extras.execute_values(pg_cur, f"INSERT INTO {table} ({','.join(ins_cols)}) VALUES %s ON CONFLICT DO NOTHING", batch, page_size=BATCH)
        pg.commit(); done += len(batch)
    if pk: reset_seq(pg_cur, table, pk); pg.commit()
    log.info(f"  done {table}: {done:,}  ({time.time()-t0:.1f}s)")

def mig_users():
    sq_cur = sq.cursor(); sq_cur.execute("SELECT * FROM users")
    cols = [d[0] for d in sq_cur.description]
    pg_cols = cols + (["phone"] if "phone" not in cols else [])
    pg_cur = pg.cursor(); batch = []
    for row in sq_cur:
        r = dict(row)
        vals = tuple(bool_v(r[c]) if c == "is_active" else r[c] for c in cols)
        if "phone" not in cols: vals = vals + (None,)
        batch.append(vals)
    if batch:
        psycopg2.extras.execute_values(pg_cur, f"INSERT INTO users ({','.join(pg_cols)}) VALUES %s ON CONFLICT DO NOTHING", batch, page_size=BATCH)
        reset_seq(pg_cur, "users"); pg.commit()
    log.info(f"  done users: {len(batch)}")

log.info("Migrating tables...")
mig("matches",            bool_cols={"is_playoff"},                              pk=None)
mig("players",            bool_cols={"is_active"})
mig("venues")
mig_users()
mig("subscriptions",      pk="id")
mig("payments",           pk="id")
mig("audit_log",          pk="id")
mig("api_cache",          pk=None)
mig("model_versions",     bool_cols={"is_active"})
mig("ball_by_ball",       bool_cols={"is_wide","is_noball","is_bye","is_legbye","is_boundary","is_six","is_wicket"})
mig("live_matches",       bool_cols={"squad_fetched","xi_confirmed","weather_fetched"})
mig("match_weather",      bool_cols={"dew_expected"})
mig("player_match_stats", bool_cols={"got_out","is_fifty","is_hundred","is_duck"})
mig("player_ownership")
mig("player_credits")
mig("playing_xi",         bool_cols={"is_captain","is_keeper","is_confirmed"})
mig("prediction_log",     skip_cols={"error_pts"}, pk="log_id")
mig("feature_store")

print("\n=== VERIFICATION ===")
sq_cur = sq.cursor(); pg_cur = pg.cursor()
for t in ["matches","players","ball_by_ball","player_match_stats","player_credits","playing_xi","users","subscriptions"]:
    sq_cur.execute(f"SELECT COUNT(*) FROM '{t}'"); s = sq_cur.fetchone()[0]
    pg_cur.execute(f"SELECT COUNT(*) FROM {t}"); p = pg_cur.fetchone()[0]
    print(f"  {'OK' if s==p else 'MISMATCH'}  {t:<30} SQLite={s:>9,}  PG={p:>9,}")

sq.close(); pg.close()
print("\nDone!")
