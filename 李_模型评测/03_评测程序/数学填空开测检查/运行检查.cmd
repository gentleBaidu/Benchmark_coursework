@echo off
setlocal
chcp 65001 >nul
python -V >nul 2>nul
if errorlevel 1 goto usepy
python -X utf8 -B "%~dp0检查.py" %*
goto done
:usepy
py -3 -X utf8 -B "%~dp0检查.py" %*
:done
pause
