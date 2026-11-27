@echo off
rem Cria um atalho na pasta Inicializar para o NexLog abrir sozinho (oculto) quando o Windows ligar.
cd /d "%~dp0"
powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Startup')+'\NexLog.lnk'); $s.TargetPath='%~dp0NexLog-iniciar.vbs'; $s.WorkingDirectory='%~dp0'; $s.Save()"
echo Pronto: o NexLog vai iniciar em segundo plano junto com o Windows.
pause
