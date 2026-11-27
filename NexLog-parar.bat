@echo off
cd /d "%~dp0"
if not exist nexlog.pid (echo NexLog nao parece estar em execucao. & pause & exit /b)
set /p PID=<nexlog.pid
taskkill /PID %PID% /F >nul 2>&1 && (echo NexLog encerrado.) || (echo Nao estava em execucao.)
del nexlog.pid >nul 2>&1
pause
