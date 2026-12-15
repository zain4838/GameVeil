@echo off
rem Same as run.bat, but prints timing and CPU use every 5 seconds.
call "%~dp0run.bat" --stats %*
