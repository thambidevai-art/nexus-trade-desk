@echo off
cd /d "C:\MT5_Sniper_V10_Receiver"
start "Sniper v10.0 Watcher [RECEIVER]" cmd /k python watcher.py
start "Sniper v10.0 Command Center [RECEIVER :8013]" cmd /k python server.py
