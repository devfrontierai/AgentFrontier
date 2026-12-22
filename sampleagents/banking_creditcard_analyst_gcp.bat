@echo off
setlocal EnableExtensions EnableDelayedExpansion

echo ======================================================================
echo  AgentFrontier: Banking ^& Credit Card Analyst ^(Google Cloud / Vertex^)
echo ======================================================================
echo.

REM 1. Check if agentfrontier is installed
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

echo Using AgentFrontier CLI: %AF_CMD%
echo.

set "SCRIPT_DIR=%~dp0"
set "DEFAULT_POLICY_FILE=%SCRIPT_DIR%default_banking_policy.json"

echo === Group 1: Agent Creation Parameters ^(Google Cloud / Gemini^) ===
set "AGENT_DIR=tmp\agentfrontier\banking-creditcard-analyst-gcp"
set /p "AGENT_DIR=Target agent directory [%AGENT_DIR%]: "

set "AGENT_NAME=banking-creditcard-analyst-gcp"
set "AGENT_TYPE=conversational"
set "PLATFORM=google_cloud"
set "GCP_PROJECT=devfrontier-gcp-proj"
set "GCP_LOCATION=us-central1"
set "VERTEX_ENDPOINT=https://us-central1-aiplatform.googleapis.com"
set "CREATE_SAMPLE_DB=n"
set "PG_HOST=localhost"
set "PG_PORT=5432"
set "PG_DB=banking_credit_card"
set "PG_USER=postgres"
set "SECRET_RESOURCE="

if not exist "%AGENT_DIR%\agent.spec.json" if not exist "%AGENT_DIR%" goto :configure_new_agent

echo.
echo Existing agent folder detected at '%AGENT_DIR%'.
set "EXISTING_CHOICE=r"
set /p "EXISTING_CHOICE=Choose action: [o]verwrite, [r]edeploy to Google Cloud, or [c]ancel? (o/r/c) [%EXISTING_CHOICE%]: "
if /I "%EXISTING_CHOICE%"=="c" (
    echo Cancelled.
    exit /b 0
)
if /I "%EXISTING_CHOICE%"=="r" goto :deploy_section

:configure_new_agent
set /p "AGENT_NAME=Agent name [%AGENT_NAME%]: "
set /p "AGENT_TYPE=Agent type (conversational|autonomous) [%AGENT_TYPE%]: "

set "AUTH_MODE=oauth2"
set /p "AUTH_MODE=Agent auth mode (oauth2|api_key|none) [%AUTH_MODE%]: "

set "LLM_PROVIDER=gemini"
set /p "LLM_PROVIDER=LLM provider (gemini|openai|claude|mock) [%LLM_PROVIDER%]: "

set "LLM_MODEL=gemini-2.5-flash"
set /p "LLM_MODEL=LLM model name [%LLM_MODEL%]: "

echo.
echo --- Datasource Parameters ^(Cloud SQL PostgreSQL^) ---
set /p "CREATE_SAMPLE_DB=Create and seed 'banking-credit-card' PostgreSQL sample DB now? (y/n) [%CREATE_SAMPLE_DB%]: "
set /p "PG_HOST=PostgreSQL / Cloud SQL Host [%PG_HOST%]: "
set /p "PG_PORT=PostgreSQL Port [%PG_PORT%]: "
set /p "PG_DB=PostgreSQL Database name [%PG_DB%]: "
set /p "PG_USER=PostgreSQL Username [%PG_USER%]: "
set /p "SECRET_RESOURCE=GCP Secret Manager / Key Vault URI (optional) [%SECRET_RESOURCE%]: "

set "DESCRIPTION=Conversational banking and credit card analyst agent on Google Cloud Vertex AI recommending card offers and detecting payment default risk."

echo.
echo [1/6] Creating conversational Google Cloud agent in '%AGENT_DIR%'...
%AF_CMD% create agent "%AGENT_NAME%" "%DESCRIPTION%" -t single-analyst -auth "%AUTH_MODE%" --agent-type "%AGENT_TYPE%" -d "%AGENT_DIR%" --platform "%PLATFORM%" --llm-provider "%LLM_PROVIDER%" --model "%LLM_MODEL%" --yes
if errorlevel 1 exit /b %ERRORLEVEL%

if /I not "%CREATE_SAMPLE_DB%"=="y" goto :skip_sample_db
echo.
echo [2/6] Provisioning ^& seeding 'banking-credit-card' PostgreSQL sample database...
set "PG_RAW_PASSWORD=%PG_PASSWORD%"
if "%PG_RAW_PASSWORD%"=="" set /p "PG_RAW_PASSWORD=PostgreSQL password for seeding '%PG_DB%': "
%AF_CMD% create sample-db --domain banking-credit-card --host "%PG_HOST%" --port "%PG_PORT%" --database "%PG_DB%" --user "%PG_USER%" --password "%PG_RAW_PASSWORD%"
if errorlevel 1 exit /b %ERRORLEVEL%
goto :add_datasource_step

:skip_sample_db
echo.
echo [2/6] Skipping sample-db creation ^(using existing PostgreSQL '%PG_DB%' on '%PG_HOST%'^).

:add_datasource_step
echo.
echo [3/6] Registering PostgreSQL datasource...
set "PG_CONN_FILE=%AGENT_DIR%\pg_connection.json"
(
echo {
echo   "id": "banking_creditcard_pg",
echo   "type": "postgresql",
echo   "properties": {
echo     "host": "%PG_HOST%",
echo     "port": %PG_PORT%,
echo     "database": "%PG_DB%",
echo     "user": "%PG_USER%",
echo     "sslmode": "prefer"
echo   }
echo }
) > "%PG_CONN_FILE%"

if not "%SECRET_RESOURCE%"=="" (
    %AF_CMD% add datasource "%AGENT_DIR%" --type postgresql --connection-config "%PG_CONN_FILE%" --keyvault-url "%SECRET_RESOURCE%" --password-secret "pg-password"
) else (
    %AF_CMD% add datasource "%AGENT_DIR%" --type postgresql --connection-config "%PG_CONN_FILE%"
)
if errorlevel 1 exit /b %ERRORLEVEL%

echo.
echo [4/6] Analyzing task specification ^& planning agent orchestration...
set "TASK_SPEC=Conversational banking and credit card analyst assistant for bank analysts: recommend optimal credit card usage/offers and identify cardholders at risk of payment default using governed AgentFrontier NL2SQL."
%AF_CMD% add task "%AGENT_DIR%" "%TASK_SPEC%"
if errorlevel 1 exit /b %ERRORLEVEL%

echo.
echo === Group 2: Governance Parameters ===
set "GOVERNANCE_SOURCE=%DEFAULT_POLICY_FILE%"
set /p "GOVERNANCE_SOURCE=Governance policy JSON file or endpoint URL [%GOVERNANCE_SOURCE%]: "
echo [5/6] Attaching governance policy from '%GOVERNANCE_SOURCE%'...
if /I "%GOVERNANCE_SOURCE:~0,4%"=="http" (
    %AF_CMD% add governance "%AGENT_DIR%" --policy-endpoint "%GOVERNANCE_SOURCE%"
) else (
    %AF_CMD% add governance "%AGENT_DIR%" --policy "%GOVERNANCE_SOURCE%"
)
if errorlevel 1 exit /b %ERRORLEVEL%

:deploy_section
echo.
echo === Group 3: Google Cloud Vertex AI / Cloud Run MCP Deployment ===
set "DEPLOY_ENV=prod"
set /p "DEPLOY_ENV=Deployment environment (dev|staging|prod) [%DEPLOY_ENV%]: "
set /p "GCP_PROJECT=Google Cloud Project ID [%GCP_PROJECT%]: "
set /p "GCP_LOCATION=Google Cloud Region / Location [%GCP_LOCATION%]: "
set "VERTEX_ENDPOINT=https://%GCP_LOCATION%-aiplatform.googleapis.com"
set /p "VERTEX_ENDPOINT=Google Cloud Vertex AI Endpoint [%VERTEX_ENDPOINT%]: "

set "DRY_RUN_CHOICE=y"
set /p "DRY_RUN_CHOICE=Run as dry-run (local manifest + Cloud Run MCP bundle, no remote GCP call)? (y/n) [%DRY_RUN_CHOICE%]: "

echo.
echo [6/6] Deploying Banking Analyst + 1-to-1 MCP bundle for Google Cloud...
python -c "import json,sys; from pathlib import Path; p=Path(sys.argv[1])/'deploy.json'; d=json.loads(p.read_text()) if p.exists() else {}; d['gcp_project']=sys.argv[2]; d['location']=sys.argv[3]; p.write_text(json.dumps(d,indent=2))" "%AGENT_DIR%" "%GCP_PROJECT%" "%GCP_LOCATION%"

if /I "%DRY_RUN_CHOICE%"=="y" (
    %AF_CMD% deploy "%AGENT_DIR%" --platform google_cloud --env "%DEPLOY_ENV%" --endpoint "%VERTEX_ENDPOINT%" --dry-run
) else (
    %AF_CMD% deploy "%AGENT_DIR%" --platform google_cloud --env "%DEPLOY_ENV%" --endpoint "%VERTEX_ENDPOINT%"
)
if errorlevel 1 exit /b %ERRORLEVEL%

echo.
echo ======================================================================
echo  Google Cloud Deployment Complete!
echo  Vertex AI Console: https://console.cloud.google.com/vertex-ai/agent-builder?project=%GCP_PROJECT%
echo ======================================================================
exit /b 0
