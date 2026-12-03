@echo off
chcp 65001 > nul
rem Tusk_ToxicLove: API キー。アプリの設定を開く（無ければこの窓で聞く。ダブルクリックで動く）
rem ttl が無ければ python、python が無い（ストアの空の python だけの時も）なら py -3 で動かす
set "TTL_PY="
where ttl > nul 2>&1
if %errorlevel%==0 (
  ttl setup
) else (
  set "PYTHONPATH=%~dp0backend;%PYTHONPATH%"
  python -c "import sys" > nul 2>&1 && set "TTL_PY=python"
  if not defined TTL_PY py -3 -c "import sys" > nul 2>&1 && set "TTL_PY=py -3"
  call :run_py
)
if errorlevel 1 pause
exit /b

:run_py
if not defined TTL_PY (
  echo Python が見つからない（python も py -3 も無い）。Python 3.12 以上を入れてからもう一度。
  exit /b 1
)
%TTL_PY% -m ttl setup
exit /b
