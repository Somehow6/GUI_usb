@echo off
title FT2232H Oscilloscope - Console Output
echo ========================================
echo FT2232H Oscilloscope - Console Output
echo ========================================
echo.
echo This window will show all debug messages.
echo Do NOT close this window while GUI is running!
echo.
echo Starting GUI...
echo ========================================
echo.

cd /d "%~dp0"
venv\Scripts\python.exe oscilloscope_gui.py

echo.
echo ========================================
echo Program exited.
echo ========================================
pause





