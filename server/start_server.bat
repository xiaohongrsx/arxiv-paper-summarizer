@echo off
cd /d "%~dp0"
echo Starting Arxiv Paper Summarizer server...
python server.py
pause
