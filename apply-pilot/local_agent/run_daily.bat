@echo off
rem Runs one day of the local job search. Task Scheduler points here.
cd /d "%~dp0.."
python tools\local_daily.py %*
