@echo off
setlocal enabledelayedexpansion
title langchat launcher
cd /d "%~dp0"

set "MODE=%~1"
set "PY=%~dp0..\.venv\python.exe"
set "MODEL=D:\HuggingFace\bge-large-zh-v1.5"
set "DD=C:\Program Files\Docker\Docker\Docker Desktop.exe"
set "PG=pg"

echo ==========================================
echo    langchat launcher
echo ==========================================
echo.

echo [0/4] environment
if not exist "%PY%" (
  echo   X python not found: %PY%
  goto :fail
)
if not exist "%MODEL%" (
  echo   X model not found: %MODEL%
  goto :fail
)
if not exist "%~dp0web\node_modules" (
  echo   X web dependencies missing, run npm install in web\ first
  goto :fail
)
echo   OK  venv, model, node_modules
echo.

echo [1/4] docker + postgresql
docker info >nul 2>&1
if not errorlevel 1 goto :docker_ok
echo   docker not running, starting Docker Desktop (wait up to 90s)
if not exist "%DD%" goto :no_dd
start "" "%DD%"
call :wait_docker 90
if errorlevel 1 goto :no_dd

:docker_ok
docker inspect %PG% >nul 2>&1
if errorlevel 1 goto :create_pg
docker start %PG% >nul 2>&1
goto :pg_ready

:create_pg
if "%PG_PASSWORD%"=="" (
  echo   X PG_PASSWORD 环境变量未设置
  echo     启动前请先设置数据库密码：set PG_PASSWORD=你的密码
  echo     再重新运行本脚本。密码不会被回显或写入日志。
  goto :fail
)
echo   container %PG% missing, creating a new one (empty db, run scripts\init_db.py after)
docker run -d --name %PG% -e POSTGRES_PASSWORD="%PG_PASSWORD%" -e POSTGRES_DB=langchat -p 127.0.0.1:5432:5432 pgvector/pgvector:pg17 >nul
if errorlevel 1 (
  echo   X failed to create container
  goto :fail
)

:pg_ready
call :wait_pg 30
if errorlevel 1 (
  echo   X postgresql not ready in 30s
  goto :fail
)
echo   OK  postgresql ready (container %PG%, 127.0.0.1:5432)
echo.

if /i "%MODE%"=="check" goto :check_only

echo [2/4] backend :8000
call :port_busy 8000
if not errorlevel 1 goto :backend_running
start "langchat backend :8000" /d "%~dp0" cmd /k ""%PY%" server.py --host 127.0.0.1 --port 8000"
echo   started in a new window
goto :backend_started
:backend_running
echo   port 8000 already in use, skipped
:backend_started
echo.

echo [3/4] frontend :5173
call :port_busy 5173
if not errorlevel 1 goto :web_running
start "langchat frontend :5173" /d "%~dp0web" cmd /k "npm run dev"
echo   started in a new window
goto :web_started
:web_running
echo   port 5173 already in use, skipped
:web_started
echo.

echo [4/4] waiting for backend, first run loads bge model (20-60s)
call :wait_backend 60
if errorlevel 1 (
  echo   WARN backend not responding yet, check the backend window
  goto :open_browser
)
echo   OK  backend is up
:open_browser
start "" "http://localhost:5173"
echo.
echo   web    http://localhost:5173
echo   api    http://127.0.0.1:8000/docs
echo.
echo close the two console windows to stop everything.
echo.
pause
exit /b 0

:check_only
echo [2/4] ports
call :port_busy 8000
if errorlevel 1 (echo   8000 free) else (echo   8000 in use)
call :port_busy 5173
if errorlevel 1 (echo   5173 free) else (echo   5173 in use)
echo.
echo check passed, ready to launch.
echo.
pause
exit /b 0

:no_dd
echo   X docker desktop not available, start it manually then rerun
goto :fail

:fail
echo.
echo aborted.
pause
exit /b 1

:wait_docker
set /a _n=0
:wd_loop
timeout /t 2 /nobreak >nul
docker info >nul 2>&1
if not errorlevel 1 exit /b 0
set /a _n+=1
if !_n! lss %~1 goto :wd_loop
exit /b 1

:wait_pg
set /a _m=0
:wp_loop
docker exec %PG% pg_isready -U postgres -d langchat >nul 2>&1
if not errorlevel 1 exit /b 0
timeout /t 2 /nobreak >nul
set /a _m+=1
if !_m! lss %~1 goto :wp_loop
exit /b 1

:wait_backend
set /a _k=0
:wb_loop
curl -s -o nul --max-time 3 http://127.0.0.1:8000/api/v1/users/ >nul 2>&1
if not errorlevel 1 exit /b 0
timeout /t 2 /nobreak >nul
set /a _k+=1
if !_k! lss %~1 goto :wb_loop
exit /b 1

:port_busy
netstat -ano | findstr /C:":%~1 " | findstr /C:"LISTENING" >nul
if errorlevel 1 exit /b 1
exit /b 0
