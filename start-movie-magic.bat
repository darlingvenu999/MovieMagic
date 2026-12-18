@echo off
title Movie Magic - Pan-Indian 3D Cinema & Cloud Booking
echo Starting Movie Magic Unified Flask App on http://localhost:5000 ...
if exist "venv\Scripts\python.exe" (
  "venv\Scripts\python.exe" app.py
) else (
  python app.py
)
pause
