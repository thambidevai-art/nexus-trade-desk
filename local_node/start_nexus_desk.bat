@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul

set "NEXUS_LIVE_DIR=C:\01-Nexus\02-Live"
set "NEXUS_VENV_PY=C:\01-Nexus\02-Live\.venv\Scripts\python.exe"
set "NEXUS_LOG_DIR=C:\01-Nexus\08-Logs\runtime"
set "LAUNCHER_LOG=%NEXUS_LOG_DIR%\launcher_startup.log"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

if not exist "%NEXUS_LOG_DIR%" mkdir "%NEXUS_LOG_DIR%"
if errorlevel 1 (
    echo [NEXUS] [ERROR] Failed to create runtime log directory: %NEXUS_LOG_DIR%
    endlocal
    exit /b 1
)

call :rotate_if_large "%LAUNCHER_LOG%"
call :rotate_if_large "%NEXUS_LOG_DIR%\watcher_stderr.log"
call :rotate_if_large "%NEXUS_LOG_DIR%\server_stderr.log"
call :rotate_if_large "%NEXUS_LOG_DIR%\telegram_bridge_stderr.log"
call :rotate_if_large "%NEXUS_LOG_DIR%\autonomous_engine_stderr.log"

if not exist "%NEXUS_LIVE_DIR%" (
    echo [NEXUS] [ERROR] Missing live runtime directory: %NEXUS_LIVE_DIR%
    echo [NEXUS] [ERROR] Missing live runtime directory: %NEXUS_LIVE_DIR%>>"%LAUNCHER_LOG%"
    endlocal
    exit /b 1
)

cd /d "%NEXUS_LIVE_DIR%"
if errorlevel 1 (
    echo [NEXUS] [ERROR] Failed to change directory to: %NEXUS_LIVE_DIR%
    echo [NEXUS] [ERROR] Failed to change directory to: %NEXUS_LIVE_DIR%>>"%LAUNCHER_LOG%"
    endlocal
    exit /b 1
)

if not exist "%NEXUS_VENV_PY%" (
    echo [NEXUS] [ERROR] Missing production venv: %NEXUS_VENV_PY%
    echo [NEXUS] [ERROR] Missing production venv: %NEXUS_VENV_PY%>>"%LAUNCHER_LOG%"
    echo [NEXUS] [ERROR] Refusing to fall back to global python.
    echo [NEXUS] [ERROR] Refusing to fall back to global python.>>"%LAUNCHER_LOG%"
    endlocal
    exit /b 1
)

for %%S in (watcher.py server.py telegram_bridge.py autonomous_engine.py) do (
    if not exist "%NEXUS_LIVE_DIR%\%%S" (
        echo [NEXUS] [ERROR] Missing required daemon script: %NEXUS_LIVE_DIR%\%%S
        echo [NEXUS] [ERROR] Missing required daemon script: %NEXUS_LIVE_DIR%\%%S>>"%LAUNCHER_LOG%"
        endlocal
        exit /b 1
    )
)

"%NEXUS_VENV_PY%" -c "import datetime, os, pathlib, sys; log_p = pathlib.Path(os.environ['LAUNCHER_LOG']); req = ('TELEGRAM_BOT_TOKEN','TELEGRAM_CHAT_ID','WEBHOOK_SECRET_TOKEN','GEMINI_API_KEY','DASHBOARD_PASSPHRASE','MT5_PATH'); ts = datetime.datetime.now(datetime.timezone.utc).strftime('%%Y-%%m-%%d %%H:%%M:%%S UTC'); lines = [f'[{ts}] [NEXUS] [INFO] Launcher pre-flight started (single-node :8022)']; missing = []; [lines.append(f'[{ts}] [NEXUS] [INFO] env {k}: OK') if os.environ.get(k, '').strip() else (missing.append(k), lines.append(f'[{ts}] [NEXUS] [ERROR] env {k}: MISSING')) for k in req]; cb = os.environ.get('CLOUD_BRAIN_URL', '').strip(); lines.append(f'[{ts}] [NEXUS] [INFO] env CLOUD_BRAIN_URL: OK' if cb else f'[{ts}] [NEXUS] [WARN] env CLOUD_BRAIN_URL: UNSET (non-fatal: Mode 1, Dashboard :8022, and Telegram will still boot; Cloud Brain calls remain fail-closed)'); log_p.parent.mkdir(parents=True, exist_ok=True); out = chr(10).join(lines) + chr(10); f = log_p.open('a', encoding='utf-8', newline=chr(10)); f.write(out); f.close(); sys.stdout.write(out); sys.exit(1 if missing else 0)"
if errorlevel 1 (
    echo [NEXUS] [ERROR] Pre-flight environment check failed. Aborting launch.
    echo [NEXUS] [ERROR] Pre-flight environment check failed. Aborting launch.>>"%LAUNCHER_LOG%"
    endlocal
    exit /b 1
)

set "NEXUS_LOG_NAME=watcher"
start "[NEXUS] Watcher" /D "%NEXUS_LIVE_DIR%" cmd /k "chcp 65001 >nul && "%NEXUS_VENV_PY%" -u watcher.py 2>> "%NEXUS_LOG_DIR%\watcher_stderr.log""
timeout /t 2 /nobreak >nul

set "NEXUS_LOG_NAME=server"
start "[NEXUS] Command Center (:8022)" /D "%NEXUS_LIVE_DIR%" cmd /k "chcp 65001 >nul && "%NEXUS_VENV_PY%" -u server.py 2>> "%NEXUS_LOG_DIR%\server_stderr.log""
timeout /t 2 /nobreak >nul

set "NEXUS_LOG_NAME=telegram_bridge"
start "[NEXUS] Telegram Bridge" /D "%NEXUS_LIVE_DIR%" cmd /k "chcp 65001 >nul && "%NEXUS_VENV_PY%" -u telegram_bridge.py 2>> "%NEXUS_LOG_DIR%\telegram_bridge_stderr.log""
timeout /t 2 /nobreak >nul

set "NEXUS_LOG_NAME=autonomous_engine"
start "[NEXUS] Autonomous Swarm" /D "%NEXUS_LIVE_DIR%" cmd /k "chcp 65001 >nul && "%NEXUS_VENV_PY%" -u autonomous_engine.py 2>> "%NEXUS_LOG_DIR%\autonomous_engine_stderr.log""

set "NEXUS_LOG_NAME="
"%NEXUS_VENV_PY%" -c "import datetime, os, pathlib, sys; log_p = pathlib.Path(os.environ['LAUNCHER_LOG']); ts = datetime.datetime.now(datetime.timezone.utc).strftime('%%Y-%%m-%%d %%H:%%M:%%S UTC'); line = f'[{ts}] [NEXUS] [INFO] Launched 4 single-node daemons (Watcher, Server :8022, Telegram Bridge, Autonomous Swarm)' + chr(10); f = log_p.open('a', encoding='utf-8', newline=chr(10)); f.write(line); f.close(); sys.stdout.write(line)"

endlocal
exit /b 0

:rotate_if_large
if not exist "%~1" exit /b 0
for %%F in ("%~1") do (
    if %%~zF GTR 2097152 move /y "%~1" "%~1.1" >nul 2>&1
)
exit /b 0
