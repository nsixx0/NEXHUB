@echo off
setlocal
cd /d "%~dp0"

set "PID="
if exist nexlog.pid set /p PID=<nexlog.pid
if not defined PID goto aguardar_saida

rem Confere que o PID ainda é do NexLog (python) antes de encerrar
tasklist /FI "PID eq %PID%" /NH 2>nul | findstr /I "python" >nul && taskkill /PID %PID% /F >nul 2>&1

:aguardar_saida
set /a t=0
:loop_saida
if not defined PID goto saiu
tasklist /FI "PID eq %PID%" /NH 2>nul | findstr /I "python" >nul
if errorlevel 1 goto saiu
set /a t+=1
if %t% geq 10 goto saiu
timeout /t 1 /nobreak >nul
goto loop_saida

:saiu
del nexlog.pid >nul 2>&1
wscript //nologo "%~dp0NexLog-iniciar.vbs"

set /a t=0
:loop_novo
if exist nexlog.pid goto ok
set /a t+=1
if %t% geq 10 goto falha
timeout /t 1 /nobreak >nul
goto loop_novo

:ok
echo NexLog reiniciado.
timeout /t 2 /nobreak >nul
exit /b 0

:falha
echo Falha ao reiniciar. Veja nexlog.log
timeout /t 5 /nobreak >nul
exit /b 1
