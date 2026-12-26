@echo off
cd /d "C:\MT5_Sniper_V10_Master"
start "Sniper v10.0 Watcher [MASTER]" cmd /k python watcher.py
start "Sniper v10.0 Command Center [MASTER :8022]" cmd /k python server.py
start "Sniper v10.0 Telegram Bridge [MASTER]" cmd /k python telegram_bridge.py
start "Sniper v10.0 Autonomous Swarm [MASTER]" cmd /k python autonomous_engine.py
