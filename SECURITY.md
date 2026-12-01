# 🔐 SECURITY & SETUP GUIDE

## ⚠️ CRITICAL SECURITY NOTES

### 1. **Environment Variables**
- **NEVER commit `.env` file with real credentials to GitHub**
- `.env` is now in `.gitignore` for protection
- Use `.env.example` as template for new developers
- Each developer should have their own `.env` with local/test credentials

### 2. **Database Credentials**
If credentials were ever exposed in `.env`:
```bash
# Immediately rotate every exposed credential at its provider, then update
# your local .env only. This includes database, JWT, admin, payment, SMTP,
# OAuth, and webhook secrets as applicable. Verify old credentials are invalid.
```

### 3. **If Already Pushed to GitHub**
Rotate every exposed credential first, including database, JWT, admin, payment,
and email secrets. Removing a file from Git history does not invalidate a secret.
If cleanup is needed, coordinate a history rewrite with repository collaborators
and follow GitHub's documented sensitive-data removal process.

---

## 📋 SETUP CHECKLIST

### Prerequisites
- Python 3.10+
- PostgreSQL 14+
- Git

### 1. Clone & Navigate
```bash
git clone <your-repo>
cd cricket-ai
```

### 2. Create Virtual Environment
```bash
python3 -m venv .venv
source .venv/bin/activate          # macOS/Linux
# OR
.venv\Scripts\activate             # Windows
```

### 3. Create `.env` File
```bash
# Copy template and update with YOUR credentials
cp .env.example .env

# Edit .env with your database credentials
# DO NOT copy values from .env.example - use real values for your setup
nano .env
```

### 4. Install Dependencies
```bash
pip install -r requirements.txt
```

### 5. Initialize Database
```bash
# Create all tables and seed data
python backend/database.py

# Verify connection
python -c "from backend.database import get_connection; print(get_connection())"
```

### 6. Import Match Data (Optional)
```bash
# Download from https://cricsheet.org/downloads/ipl_male_json.zip
# Extract to data/raw_matches/

python backend/import_data.py
```

### 7. Train ML Models (Optional)
```bash
python ml/model.py --train
```

### 8. Run API Server
```bash
uvicorn backend.api:app --reload --port 8000
# API docs: http://localhost:8000/docs
```

### 9. Serve the static frontend
```bash
# In another terminal, from the project root:
python -m http.server 5500 --directory frontend
```
Open `http://localhost:5500`. The frontend is static HTML/CSS/JavaScript; this
repository does not include a Streamlit app.

---

## 🛡️ SECURITY BEST PRACTICES

### Development
- ✅ Use local PostgreSQL or test database
- ✅ Keep credentials in `.env` (which is in `.gitignore`)
- ✅ Use `.env.example` for sharing template
- ✅ Rotate passwords regularly

### Deployment
- ✅ Use environment secrets in CI/CD (GitHub Secrets, etc.)
- ✅ Never hardcode credentials in code
- ✅ Use managed database services with IAM roles
- ✅ Enable database audit logs

### Git Workflow
```bash
# Before each commit, verify .env is NOT staged:
git status  # .env should not appear
git diff --cached  # should not show credentials

# Add pre-commit hook (optional but recommended):
cat > .git/hooks/pre-commit << 'EOF'
#!/bin/bash
if git diff --cached | grep -q "DATABASE_URL\|DB_PASSWORD"; then
    echo "ERROR: Credentials detected in staged changes!"
    exit 1
fi
EOF
chmod +x .git/hooks/pre-commit
```

---

## 📁 Directory Structure

```
cricket-ai/
├── backend/              # Core business logic
│   ├── api.py           # FastAPI REST endpoints
│   ├── database.py      # PostgreSQL layer
│   ├── prediction_engine.py
│   ├── fantasy_team.py
│   └── ...
├── ml/                  # Machine learning
│   ├── model.py         # XGBoost training
│   ├── features.py      # Feature engineering
│   ├── saved_models/    # Generated .pkl files (in .gitignore)
│   └── data/
├── frontend/            # Static HTML/CSS/JavaScript dashboard
│   ├── index.html
│   ├── script.js
│   └── style.css
├── data/                # Raw data
│   └── raw_matches/     # Cricsheet JSONs
├── database/            # Database utilities
│   └── backups/         # pg_dump backups (in .gitignore)
├── .env                 # Local config (DO NOT COMMIT)
├── .env.example         # Template for new setup
├── .gitignore           # Git exclusion rules
├── requirements.txt     # Python dependencies
└── README.md            # Main documentation
```

---

## 🔄 Common Commands

```bash
# Update dependencies
pip install -r requirements.txt --upgrade

# Check syntax errors
python -m py_compile backend/*.py ml/*.py frontend/*.py

# Database backup
pg_dump -U postgres cricket_ai > database/backups/backup_$(date +%Y%m%d).sql

# Database restore
psql -U postgres cricket_ai < database/backups/backup_20240608.sql

# API health check
curl http://localhost:8000/health

# Clear Python cache
find . -type d -name __pycache__ -exec rm -r {} +
rm -rf .pytest_cache/ .streamlit/
```

---

## ⚠️ WHAT NOT TO DO

- ❌ Never run `pip install` without `-r requirements.txt`
- ❌ Never commit `.env`, `*.pkl`, or `database/backups/*.sql` files
- ❌ Never hardcode credentials in Python files
- ❌ Never push to main branch without review
- ❌ Never delete `ml/saved_models/.gitkeep` or `database/backups/.gitkeep`

---

## 🆘 TROUBLESHOOTING

### "psycopg2: connection refused"
```bash
# Verify PostgreSQL is running and credentials are correct
psql -U postgres -h localhost -d cricket_ai
```

### "ModuleNotFoundError: No module named 'fastapi'"
```bash
# Activate virtual environment
source .venv/bin/activate
pip install -r requirements.txt
```

### "ml/saved_models not found"
```bash
# Directory was deleted - recreate it
mkdir -p ml/saved_models
touch ml/saved_models/.gitkeep
```

---

**Questions?** Check `README.md` for full documentation.
