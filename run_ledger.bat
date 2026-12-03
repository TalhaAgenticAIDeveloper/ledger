@echo off
title Ledger Bookkeeping App
cd /d "D:\ledger"
echo ========================================================
echo        Starting Ledger Bookkeeping Application
echo ========================================================
echo.
echo Starting local application server...
echo.

start "" "http://localhost:8050"

python -m uvicorn app:app --host 127.0.0.1 --port 8050 --reload
pause
