@echo off
rem The freefall command on PATH: the installer puts only bin\ on PATH, and the
rem bundled Python sits in brain\, one folder up. "freefall start", "freefall
rem doctor" and "freefall run" then work by name in any new terminal.
"%~dp0..\brain\python\python.exe" -I -B -m freefall.cli %*
