@echo off
chcp 65001 > nul
rem Tusk_ToxicLove: API キー。アプリの設定を開く（無ければこの窓で聞く。ダブルクリックで動く）
where ttl > nul 2>&1
if %errorlevel%==0 (
  ttl setup
) else (
  set "PYTHONPATH=%~dp0backend;%PYTHONPATH%"
  python -m ttl setup
)
if errorlevel 1 pause
