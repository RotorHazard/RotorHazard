@echo off
rem Runs the RotorHazard server using the Python environment installed with it
title RotorHazard Server
"%~dp0runtime\python\python.exe" "%~dp0runtime\server_task.py" check-app
if errorlevel 1 goto end
cd /d "%~dp0src\server"
"%~dp0.venv\Scripts\python.exe" server.py %*
:end
if errorlevel 1 pause
