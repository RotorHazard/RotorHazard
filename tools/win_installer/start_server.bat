@echo off
rem Runs the RotorHazard server using its Python environment
title RotorHazard Server
"%~dp0runtime\python\python.exe" "%~dp0runtime\server_task.py" check-app
if errorlevel 1 goto end
if exist "%~dp0existing_python.txt" goto existing
cd /d "%~dp0src\server"
"%~dp0.venv\Scripts\python.exe" server.py %*
goto end
:existing
"%~dp0runtime\python\python.exe" "%~dp0runtime\server_task.py" run-app %*
:end
if errorlevel 1 pause
