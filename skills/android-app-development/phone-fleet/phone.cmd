@echo off
rem -I: Python does not load files from the folder this is called in. %%~$PATH: looks on the PATH only, not in that folder either.
setlocal
set "PY="
set "MORE="
for %%P in (python.exe) do set "PY=%%~$PATH:P"
rem The Microsoft Store puts a python.exe there that only opens the Store.
if defined PY if not "%PY:\WindowsApps\=%"=="%PY%" set "PY="
if not defined PY for %%P in (py.exe) do set "PY=%%~$PATH:P" & set "MORE=-3"
if not defined PY (echo Python 3.12 is not on PATH, so `phone` cannot run. Install it with: winget install Python.Python.3.12 1>&2 & exit /b 2)
"%PY%" %MORE% -I "%~dp0phonefleet\__main__.py" %*
exit /b %errorlevel%
