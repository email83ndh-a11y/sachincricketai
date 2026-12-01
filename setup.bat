@echo off
REM ============================================================
REM Cricket AI — Setup Script (Windows)
REM Run: setup.bat
REM ============================================================

setlocal enabledelayedexpansion

echo 🏏 Cricket AI - Project Setup
echo ==============================
echo.

REM Check Python
python --version >nul 2>&1
if errorlevel 1 (
    echo ❌ Python 3 is required but not installed
    pause
    exit /b 1
)
for /f "tokens=*" %%i in ('python --version') do set PYTHON_VERSION=%%i
echo ✅ %PYTHON_VERSION%

REM Check pip
pip --version >nul 2>&1
if errorlevel 1 (
    echo ❌ pip is required but not installed
    pause
    exit /b 1
)
echo ✅ pip installed

REM Create virtual environment
if not exist ".venv" (
    echo 📦 Creating virtual environment...
    python -m venv .venv
    echo ✅ Virtual environment created
) else (
    echo ✅ Virtual environment already exists
)

REM Activate virtual environment
call .venv\Scripts\activate.bat
echo ✅ Virtual environment activated

REM Upgrade pip
echo 📦 Upgrading pip...
python -m pip install --upgrade pip setuptools wheel >nul 2>&1
echo ✅ pip upgraded

REM Install dependencies
echo 📦 Installing dependencies...
pip install -r requirements.txt >nul 2>&1
echo ✅ Dependencies installed

REM Create .env if not exists
if not exist ".env" (
    echo 📝 Creating .env file...
    copy .env.example .env >nul
    echo ⚠️  IMPORTANT: Edit .env with your database credentials!
) else (
    echo ✅ .env file already exists
)

REM Create missing directories
echo 📁 Creating directories...
if not exist "database\backups" mkdir database\backups
if not exist "ml\saved_models" mkdir ml\saved_models
if not exist "data\raw_matches" mkdir data\raw_matches
(for /f %%A in ('echo prompt $H ^| cmd') do set "BS=%%A") >nul
echo. > database\backups\.gitkeep
echo. > ml\saved_models\.gitkeep
echo ✅ Directories created

REM Verify .gitignore
if not exist ".gitignore" (
    echo ❌ .gitignore missing! Security risk!
    pause
    exit /b 1
)
echo ✅ .gitignore verified

echo.
echo ==============================
echo ✅ Setup Complete!
echo ==============================
echo.
echo 📋 Next Steps:
echo 1. Edit .env with your database credentials
echo 2. Run: python backend/database.py (to initialize database)
echo 3. Run: uvicorn backend.api:app --reload (to start API)
echo 4. Serve frontend: python -m http.server 5500 --directory frontend
echo.
echo 📖 Read SECURITY.md for important security guidelines!
echo.
pause
