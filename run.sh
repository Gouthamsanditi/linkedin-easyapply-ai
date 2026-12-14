#!/bin/bash
# LinkedIn Job Bot Launcher Script for Mac/Linux

echo "================================"
echo "LinkedIn Job Bot Launcher"
echo "================================"
echo ""

# Check if Python is installed
if ! command -v python3 &> /dev/null
then
    echo "❌ Python 3 is not installed!"
    echo "Please install Python 3 from https://www.python.org/"
    exit 1
fi

# Check if virtual environment exists
if [ -d ".venv" ]; then
    echo "🔄 Activating virtual environment..."
    source .venv/bin/activate
else
    echo "ℹ️  No virtual environment found. Install dependencies with:"
    echo "   pip3 install -r requirements.txt"
    echo ""
fi

# Run the launcher
python3 launcher.py

# Deactivate virtual environment if it was activated
if [ -n "$VIRTUAL_ENV" ]; then
    deactivate
fi

