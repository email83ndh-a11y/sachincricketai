# 
> **Cloud DB paid? Use these free options instead!**

---

## 
### Why?
 **Completely  Open-source software  FREE** 
 **Already in your  No changes needed  code** 
 **Full- Same as managed cloud features  featured** 
 **Perfect for  No monthly bill!  development** 
 ** No network latency  Fast** 

### Installation (Pick Your OS)

**macOS (Homebrew)**
```bash
brew install postgresql@14
brew services start postgresql@14
```

**Windows**
- Download: https://www.postgresql.org/download/windows/
- Run installer
- Remember the password!

**Linux (Ubuntu/Debian)**
```bash
sudo apt-get install postgresql postgresql-contrib
sudo service postgresql start
```

### Setup (One-time, 5 minutes)
```bash
# 1. Create database user
psql -U postgres
CREATE USER cricket_user WITH PASSWORD 'YourPassword123';
CREATE DATABASE cricket_ai OWNER cricket_user;
\q

# 2. Update .env
nano .env
# Set: DATABASE_URL=postgresql://cricket_user:YourPassword123@localhost:5432/cricket_ai

# 3. Initialize
python backend/database.py

```# Done! 

---

## 
| Database | Cost | Setup | Performance | Best For |
|----------|------|-------|-------------|----------|
| MySQL | Free options available | Moderate | Good | Existing MySQL users |
| Render (Cloud) | Free tier available | Easy | Good | Small web apps |
| Railway (Cloud) | Free tier available | Easy | Good | Quick deployment |
| SQLite | Free | Easiest | Limited | Local development |
| Local PostgreSQL | Free | Moderate | Best | Production-like local dev |
---

## 
### 1. SQLite (Easiest, But Limited)

**Pros:**
- Zero setup
- Single file database
- Perfect for learning
- Good for small projects

**Cons:**
- Not suitable for production
- Limited concurrent users
- No cloud backup

**Setup:**
```bash
# Just set this in .env:
# DATABASE_URL=sqlite:///cricket_ai.db
```

---

### 2. Railway (FREE Cloud)

**Pros:**
- FREE cloud PostgreSQL
- $5 credit/month
- 5GB storage
- No credit card for free tier

**Cons:**
- Limited free resources
- Credit expires monthly
- Better for testing

**Setup:**
1. Go to https://railway.app/
2. Sign up (GitHub login)
3. Create new project
4. Add PostgreSQL plugin
5. Copy connection string to .env

---

### 3. Render (FREE Cloud)

**Pros:**
- FREE PostgreSQL instance
- 100MB storage
- No credit card needed
- Easy to use

**Cons:**
- Limited resources
- Sleeps after 15 min inactivity
- Small data limit

**Setup:**
1. Go to https://render.com/
2. Sign up
3. Create new PostgreSQL database
4. Copy connection string to .env

---

### 4. MySQL (Alternative SQL DB)

**Pros:**
- FREE, open-source
- Similar to PostgreSQL
- Large community
- Easy to learn

**Cons:**
- Code needs to be adapted
- Not as feature-rich
- Requires driver change

**Setup:**
```bash
brew install mysql          # macOS
mysql -u root
CREATE DATABASE cricket_ai;
CREATE USER 'cricket_user'@'localhost' IDENTIFIED BY 'password';
GRANT ALL ON cricket_ai.* TO 'cricket_user'@'localhost';
```

---

### 5. Firebase (NoSQL Alternative)

**Pros:**
- FREE tier
- Real-time database
- Built-in authentication
- Google-backed

**Cons:**
- NoSQL (different structure)
- Would require major code changes
- Learning curve
- Not ideal for cricket stats

---

## 
### For Learning/Development (Best)
 **Local PostgreSQL**
- Free, fast, no internet needed
- Same as production setup
- Can run 24/7 without cost

### For Cloud With Backup
 **Railway or Render Free Tier**
- Hosted in cloud
- Automatic backups
- Can access from anywhere
- Limited but free

### For Simple Projects
 **SQLite**
- Absolutely minimal setup
- Single file database
- Good for prototyping

---

## 
### Local PostgreSQL (RECOMMENDED)
```bash
# 1. Install
brew install postgresql@14

# 2. Start
brew services start postgresql@14

# 3. Create database
psql -U postgres
CREATE USER cricket_user WITH PASSWORD 'pass123';
CREATE DATABASE cricket_ai OWNER cricket_user;
\q

# 4. Update .env
nano .env
# DATABASE_URL=postgresql://cricket_user:pass123@localhost:5432/cricket_ai

# 5. Initialize
python backend/database.py

# 6. Run!
uvicorn backend.api:app --reload
```

---

## 
### Local PostgreSQL
```bash
# Backup
pg_dump -U cricket_user cricket_ai > backup.sql

# Restore
psql -U cricket_user cricket_ai < backup.sql
```

### SQLite
```bash
# Just copy the file!
cp cricket_ai.db cricket_ai_backup.db
```

### Cloud (Railway/Render)
- Automatic backups included
- Can export via CLI

---

 IMPORTANT NOTES## 

### Don't Use managed cloud hosting if:
 You have no budget- 
 You're just learning- 
 You're doing local development- 
 You need to run 24/7 offline- 

### Use managed cloud hosting if:
-  You need managed hosting
-  You have production traffic
-  You need professional support
-  You can pay the subscription

---

 FAQ## 

### Q: Can I switch databases later?
**A:** Yes! Code uses abstraction layer. Just change .env and reinitialize.

### Q: Will data transfer work?
**A:** Yes! Use `pg_dump` and `psql` for exports/imports.

### Q: Can I use multiple databases?
**A:** Yes! Create different .env files or use different ports.

### Q: What if local database crashes?
**A:** Just restart PostgreSQL:
```bash
brew services restart postgresql@14
```

### Q: Is local database secure?
**A:** Yes for local use. For production, use Railway/Render with SSL.

---

## 
- PostgreSQL Docs: https://www.postgresql.org/docs/
- Railway Docs: https://docs.railway.app/
- Render Docs: https://render.com/docs/
- SQLite Docs: https://www.sqlite.org/docs.html

---

##  NEXT STEPS

1. **Pick one option** (recommended: Local PostgreSQL)
2. **Follow setup above**
3. **Update .env**
4. **Run `python backend/database.py`**
5. **Start building!**

---

**
Questions? See QUICK_START.md or DATABASE_SETUP.md
