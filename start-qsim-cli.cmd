@echo off
chcp 65001 >nul
python "%~dp0client\start_qsim_cli.py" %*
if errorlevel 1 pause
