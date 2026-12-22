@echo off
chcp 65001 >nul
cd /d "%~dp0"
python "%~dp0client\start_qsim_cli.py" %*
if errorlevel 1 pause
