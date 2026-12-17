@echo off
setlocal EnableExtensions

set "SCRIPT_DIR=%~dp0"
set "REPO_ROOT=%SCRIPT_DIR%.."

where agentfrontier >nul 2>&1
if %ERRORLEVEL%==0 (
    agentfrontier %*
    exit /b %ERRORLEVEL%
)

python -c "import agentfrontier" >nul 2>&1
if %ERRORLEVEL%==0 (
    python -m agentfrontier.cli %*
    exit /b %ERRORLEVEL%
)

if exist "%REPO_ROOT%\src\agentfrontier\cli.py" (
    python "%REPO_ROOT%\src\agentfrontier\cli.py" %*
    exit /b %ERRORLEVEL%
)

echo ERROR: AgentFrontier is not installed. Run: pip install agentfrontier
exit /b 1
