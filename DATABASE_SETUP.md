# 🗄️ LOCAL DATABASE SETUP — Free Options

## 🏆 RECOMMENDED: Local PostgreSQL (FREE)

### Why Local PostgreSQL?
✅ **Completely FREE** — Open-source  
✅ **Already configured** — Code pehle se ready hai  
✅ **Full-featured** — Indices, JSONB, transactions  
✅ **Fast** — No network latency  
✅ **Perfect for development** — No costs for learning/testing  

---

## 📥 INSTALLATION

### macOS (Using Homebrew)
```bash
# Install PostgreSQL
brew install postgresql@14

# Start PostgreSQL service
brew services start postgresql@14

# Verify installation
psql --version
psql postgres
```

### Windows
1. Download: https://www.postgresql.org/download/windows/
2. Run installer (choose password, remember it!)
3. Accept default port 5432
4. Done!

### Linux (Ubuntu/Debian)
```bash
sudo apt-get update
sudo apt-get install postgresql postgresql-contrib

# Start service
sudo service postgresql start

# Verify
psql --version
```

---

## 🔧 CONFIGURATION

### Step 1: Create Database & User

```bash
# Login to PostgreSQL
psql -U postgres

# Inside psql console:
CREATE USER cricket_user WITH PASSWORD 'your_secure_password_here';
CREATE DATABASE cricket_ai OWNER cricket_user;

# Verify
\l
\du

# Exit
\q
```

### Step 2: Update `.env` File

```bash
# Edit .env (vi, nano, or VS Code)
nano .env
```

Set these values:
```env
# Option A: Full URL (recommended)
DATABASE_URL=postgresql://cricket_user:your_secure_password_here@localhost:5432/cricket_ai

# OR Option B: Individual variables
DB_HOST=localhost
DB_PORT=5432
DB_NAME=cricket_ai
DB_USER=cricket_user
DB_PASSWORD=your_secure_password_here
```

### Step 3: Verify Connection

```bash
# Test connection from terminal
psql -U cricket_user -d cricket_ai -h localhost

# Should show: cricket_ai=>
# Type: \q to exit
```

---

## 🚀 SETUP PROJECT

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Initialize database (creates all 10 tables)
python backend/database.py

# 3. Verify tables created
psql -U cricket_user -d cricket_ai -c "\dt"
```

Expected output:
```
                List of relations
Schema |             Name              | Type  |   Owner
--------+-------------------------------+-------+-----------
 public | api_cache                    | table | cricket_user
 public | ball_by_ball                 | table | cricket_user
 public | feature_store                | table | cricket_user
 public | matches                      | table | cricket_user
 public | model_versions               | table | cricket_user
 public | player_match_stats           | table | cricket_user
 public | players                      | table | cricket_user
 public | prediction_log               | table | cricket_user
 public | subscriptions                | table | cricket_user
 public | venues                       | table | cricket_user
```

---

## 💾 BACKUP & RESTORE (Local)

### Backup
```bash
# Create backup
pg_dump -U cricket_user cricket_ai > database/backups/cricket_ai_backup.sql

# Verify backup
ls -lh database/backups/
```

### Restore
```bash
# Restore from backup
psql -U cricket_user cricket_ai < database/backups/cricket_ai_backup.sql
```

---

## 🧪 TEST SETUP

```bash
# Start API server
uvicorn backend.api:app --reload --port 8000

# In new terminal, test health endpoint
curl http://localhost:8000/health
```

Expected response:
```json
{
  "status": "ok",
  "database": "connected",
  "timestamp": "2026-06-08T22:30:00"
}
```

---

## 🛠️ TROUBLESHOOTING

### Problem: "psql: command not found"
```bash
# macOS — Add to PATH
export PATH="/usr/local/opt/postgresql@14/bin:$PATH"
echo 'export PATH="/usr/local/opt/postgresql@14/bin:$PATH"' >> ~/.zshrc
```

### Problem: "FATAL: Ident authentication failed"
```bash
# Solution: Update pg_hba.conf to use md5/password authentication
# File location:
# macOS: /usr/local/var/postgres/pg_hba.conf
# Linux: /etc/postgresql/14/main/pg_hba.conf
# Windows: C:\Program Files\PostgreSQL\14\data\pg_hba.conf

# Change this line:
# local   all             all                                     ident
# To:
# local   all             all                                     md5
```

### Problem: "port 5432 already in use"
```bash
# Find and stop process
lsof -i :5432
kill -9 <PID>

# Or change port in .env:
DB_PORT=5433
```

### Problem: "database does not exist"
```bash
# Create it manually
psql -U postgres -c "CREATE DATABASE cricket_ai;"
```

---

## 📊 ALTERNATIVE: SQLite (Easiest - No Setup)

If you want **zero setup**, use SQLite:

### Install
```bash
# SQLite is pre-installed on macOS/Linux
# Windows: Download from https://www.sqlite.org/download.html
```

### Update `.env`
```env
DATABASE_URL=sqlite:///cricket_ai.db
# Or
DB_FILE=cricket_ai.db
```

### Update `backend/database.py`
```python
# Change PostgreSQL imports to SQLite
import sqlite3

connection = sqlite3.connect('cricket_ai.db')
```

### Pros & Cons
✅ **Pros:**
- Zero setup
- Single file database
- Perfect for learning
- No server needed

❌ **Cons:**
- Not suitable for production
- No concurrent user support
- Limited performance
- No built-in backup

---

## ☁️ ALTERNATIVE: Cloud (FREE TIER)

If you want cloud hosting instead of local:

### 1. **Railway** (Recommended)
- Free tier: 5GB storage, $5 credit/month
- https://railway.app/
- Step: Create account → PostgreSQL add-on → Get connection string

### 2. **Render**
- Free tier: 100MB storage, limited compute
- https://render.com/
- Step: Create PostgreSQL instance → Copy connection string

### 3. **Heroku** (Now paid only)
- Previously free, now requires credit card

### 4. **AWS RDS Free Tier**
- 750 hours/month free for 12 months (new users)
- https://aws.amazon.com/rds/

---

## 🎯 RECOMMENDATION SUMMARY

| Option | Cost | Setup | Performance | Best For |
|--------|------|-------|-------------|----------|
| **Local PostgreSQL** | FREE | 10 min | Excellent | 🏆 Development & Learning |
| SQLite | FREE | 1 min | Good | Simple projects |
| Railway Free | FREE | 5 min | Good | Cloud testing |
| Render Free | FREE | 5 min | Fair | Small projects |

---

## ✅ NEXT STEPS

### To use Local PostgreSQL:

```bash
# 1. Install PostgreSQL
brew install postgresql@14        # macOS
# or download from postgresql.org # Windows/Linux

# 2. Start service
brew services start postgresql@14

# 3. Create user & database
psql -U postgres
CREATE USER cricket_user WITH PASSWORD 'secure_password';
CREATE DATABASE cricket_ai OWNER cricket_user;
\q

# 4. Update .env
nano .env
# Set: DATABASE_URL=postgresql://cricket_user:secure_password@localhost:5432/cricket_ai

# 5. Initialize database
python backend/database.py

# 6. Start API
uvicorn backend.api:app --reload

# 7. In a new terminal, serve the static frontend
python -m http.server 5500 --directory frontend
```

Open `http://localhost:5500` in your browser.

---

**Ready? Start with Local PostgreSQL! 🚀**

Questions? Read README.md or SECURITY.md
