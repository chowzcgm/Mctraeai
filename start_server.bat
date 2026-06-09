@echo off
chcp 65001 >nul
cd /d "c:\xampp\htdocs\mctraeai"
echo ============================================================
echo   MCTraeAI - AI音乐过审系统
echo   访问地址: http://localhost:8088
echo ============================================================
echo.
start "" http://localhost:8088
C:\Users\Administrator\AppData\Local\Programs\Python\Python313\python.exe app.py
pause
