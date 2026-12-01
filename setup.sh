#!/bin/bash
# ============================================================
# Cricket AI — Setup Script
# Run: bash setup.sh
# ============================================================

set -e  # Exit on error

echo "🏏 Cricket AI — Project Setup"
echo "=============================="
echo ""

# Check Python
if ! command -v python3 &> /dev/null; then
    echo "❌ Python 3 is required but not installed"
    exit 1
fi
echo "✅ Python: $(python3 --version)"

# Check pip
if ! command -v pip3 &> /dev/null; then
    echo "❌ pip3 is required but not installed"
    exit 1
fi
echo "✅ pip3: $(pip3 --version)"

# Create virtual environment
if [ ! -d ".venv" ]; then
    echo "📦 Creating virtual environment..."
    python3 -m venv .venv
    echo "✅ Virtual environment created"
else
    echo "✅ Virtual environment already exists"
fi

# Activate virtual environment
source .venv/bin/activate
echo "✅ Virtual environment activated"

# Upgrade pip
echo "📦 Upgrading pip..."
pip install --upgrade pip setuptools wheel > /dev/null 2>&1
echo "✅ pip upgraded"

# Install dependencies
echo "📦 Installing dependencies..."
pip install -r requirements.txt > /dev/null 2>&1
echo "✅ Dependencies installed"

# Create .env if not exists
if [ ! -f ".env" ]; then
    echo "📝 Creating .env file..."
    cp .env.example .env
    echo "⚠️  IMPORTANT: Edit .env with your database credentials!"
else
    echo "✅ .env file already exists"
fi

# Create missing directories
echo "📁 Creating directories..."
mkdir -p database/backups ml/saved_models data/raw_matches
touch database/backups/.gitkeep ml/saved_models/.gitkeep
echo "✅ Directories created"

# Verify .gitignore
if [ ! -f ".gitignore" ]; then
    echo "❌ .gitignore missing! Security risk!"
    exit 1
fi
echo "✅ .gitignore verified"

echo ""
echo "=============================="
echo "✅ Setup Complete!"
echo "=============================="
echo ""
echo "📋 Next Steps:"
echo "1. Edit .env with your database credentials"
echo "2. Run: python backend/database.py (to initialize database)"
echo "3. Run: uvicorn backend.api:app --reload (to start API)"
echo "4. Serve frontend: python3 -m http.server 5500 --directory frontend"
echo ""
echo "📖 Read SECURITY.md for important security guidelines!"
echo ""
