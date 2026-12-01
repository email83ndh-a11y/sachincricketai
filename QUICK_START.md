# Quick Start

## 1. Install PostgreSQL

Install and start PostgreSQL 14 or newer using the official installer or your
operating system's package manager.

## 2. Create a database and user

Run these commands in `psql` as a PostgreSQL administrator. Replace the sample
password with a unique local password:

```sql
CREATE USER cricket_user WITH PASSWORD 'replace_with_a_local_password';
CREATE DATABASE cricket_ai OWNER cricket_user;
```

## 3. Configure and install

From the project root:

```bash
python3 -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
python -m pip install -r requirements.txt
cp .env.example .env       # Windows: copy .env.example .env
```

Edit `.env` and set `DB_USER=cricket_user` and `DB_PASSWORD` to the password
you chose. The template's `DATABASE_URL` is optional; when set, it takes
precedence over the individual database settings. Keep `.env` private and
untracked.

## 4. Initialize the database

```bash
python backend/database.py
```

## 5. Start the API and frontend

In the first terminal:

```bash
uvicorn backend.api:app --reload --port 8000
```

In a second terminal, from the project root:

```bash
python -m http.server 5500 --directory frontend
```

Open the frontend at <http://localhost:5500> and API documentation at
<http://localhost:8000/docs>. The frontend origin must be included in
`ALLOWED_ORIGINS` if it is not already configured.

## Troubleshooting

| Problem | Check |
|---|---|
| `psql: command not found` | Install PostgreSQL client tools and add them to `PATH`. |
| Password authentication failed | Confirm `DB_USER` and `DB_PASSWORD` in `.env`. |
| Database does not exist | Create `cricket_ai` and grant ownership to `cricket_user`. |
| Port 5432 is already in use | Set `DB_PORT` in `.env` to the PostgreSQL server's port. |
