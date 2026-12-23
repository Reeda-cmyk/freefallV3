@echo off
rem Freefall (the Start menu entry): the guided start of the bundled Python
rem (src/freefall/start.py). It asks for a model, says who receives the screen,
rem then runs tasks: practice (nothing is clicked or typed) unless the user
rem picks Act and types the word live. No program of its own: cmd.exe runs this.
rem -I: isolated, so user site-packages, PYTHONPATH and PYTHONUSERBASE cannot
rem load code into it. Arguments go through, e.g. --max-turns 20.
setlocal EnableExtensions DisableDelayedExpansion
title Freefall
set "PYTHON=%~dp0brain\python\python.exe"
if not exist "%PYTHON%" goto missing
rem An ERRORLEVEL variable in the environment would hide the real code.
set "ERRORLEVEL="
"%PYTHON%" -I -B -m freefall.cli start %*
set "CODE=%errorlevel%"
rem Keep the window open on a failure, so its message can be read.
if not "%CODE%"=="0" pause
exit /b %CODE%

:missing
echo Freefall cannot start: this file is missing:
echo   "%PYTHON%"
echo Reinstall Freefall to put it back.
pause
exit /b 1
