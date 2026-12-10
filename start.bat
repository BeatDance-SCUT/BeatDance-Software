@echo off
setlocal
pushd "%~dp0" || exit /b 1
".venv\Scripts\python.exe" -m streamlit run infra_app.py %*
set "BEATDANCE_EXIT_CODE=%ERRORLEVEL%"
popd
exit /b %BEATDANCE_EXIT_CODE%
