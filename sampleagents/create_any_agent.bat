@echo off
setlocal EnableExtensions EnableDelayedExpansion

echo ======================================================================
echo   AgentFrontier: Generalized Multi-Domain Agent Builder ^(Windows^)
echo ======================================================================
echo.

set "AF_CMD="
where agentfrontier >nul 2>&1
if %ERRORLEVEL%==0 (
    set "AF_CMD=agentfrontier"
) else (
    python -c "import agentfrontier" >nul 2>&1
    if !ERRORLEVEL!==0 (
        set "AF_CMD=python -m agentfrontier.cli"
    )
)

if "%AF_CMD%"=="" (
    echo ERROR: AgentFrontier is not installed in your current Python environment.
    echo.
    echo Install AgentFrontier using one of the following commands and re-run this script:
    echo   pip install -e . --no-build-isolation
    echo   pip install -e ".[postgres]"
    exit /b 1
)

%AF_CMD% wizard
exit /b %ERRORLEVEL%
