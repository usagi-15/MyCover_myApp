@echo off
rem ==========================================================================
rem  My Cover - cards
rem  1. Issue card tokens (No.1-100) and register them to Supabase (tools\make_cards.py)
rem     Tokens of cards already issued are never changed.
rem  2. Make QR codes for the card design: white QR, transparent background
rem     (tools\make_card_design.py -> data\cards\design\png, svg, merge.csv)
rem  To change the QR color, edit QR_COLOR below (white / black / "#3a0b12").
rem ==========================================================================
set QR_COLOR=white

cd /d "%~dp0"
chcp 65001 >nul
py -m pip install -q -r requirements.txt

py tools\make_cards.py
if errorlevel 1 (
  echo.
  echo [STOP] Card issue failed. Read the message above.
  pause
  exit /b 1
)

echo.
py tools\make_card_design.py --color %QR_COLOR%
if errorlevel 1 (
  echo.
  echo [STOP] Making the design QR codes failed. Read the message above.
  pause
  exit /b 1
)

if exist data\cards\design start "" explorer data\cards\design
echo.
pause
