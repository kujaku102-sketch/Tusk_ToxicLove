@echo off
chcp 65001 > nul
rem Tusk_ToxicLove: API キーを入れる窓を開く（ダブルクリックで動く）
where ttl > nul 2>&1
if %errorlevel%==0 (
  ttl setup
) else (
  set "PYTHONPATH=%~dp0backend;%PYTHONPATH%"
  python -m ttl setup
)
if errorlevel 1 pause
