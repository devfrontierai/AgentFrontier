@echo off
setlocal EnableExtensions EnableDelayedExpansion

echo ============================================================
echo  AgentFrontier: Banking ^& Credit Card Analyst Agent Setup
echo ============================================================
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

echo === Group 1: Agent Creation Parameters ^(press Enter to accept defaults^) ===
set "AGENT_DIR=tmp\agentfrontier\banking-creditcard-analyst"
set /p "AGENT_DIR=Target agent directory [%AGENT_DIR%]: "

set "AGENT_NAME=banking-creditcard-analyst"
set "AGENT_TYPE=conversational"
set "PLATFORM=microsoft_foundry"
set "FOUNDRY_ENDPOINT=https://devfrontierai-eastus2.services.ai.azure.com/api/projects/hospital-reconciliation-proj"
set "KEYVAULT_URL=https://devfrontier-kv-8954.vault.azure.net/"
set "CREATE_SAMPLE_DB=n"
set "PG_HOST=devfrontier-pg-recon-8954.postgres.database.azure.com"
set "PG_PORT=5432"
set "PG_DB=banking_credit_card"
set "PG_USER=pgadmin"
set "PG_PASSWORD_SECRET=pg-password"

if not exist "%AGENT_DIR%\agent.spec.json" if not exist "%AGENT_DIR%" goto :configure_new_agent

echo.
echo Existing agent folder detected at '%AGENT_DIR%'.
set "EXISTING_CHOICE=r"
set /p "EXISTING_CHOICE=Choose action: [o]verwrite, [r]edeploy existing agent + MCP, [u]ninstall from Foundry/Azure, or [c]ancel? (o/r/u/c) [%EXISTING_CHOICE%]: "
if /I "%EXISTING_CHOICE%"=="c" (
    echo Cancelled.
    exit /b 0
)
if /I "%EXISTING_CHOICE%"=="r" (
    python -c "import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if d.get('data_sources') else 1)" "%AGENT_DIR%\agent.spec.json" >nul 2>&1
    if errorlevel 1 (
        echo WARNING: Existing agent has no configured data_sources ^(likely from an incomplete run^). Running full setup...
        goto :configure_new_agent
    )
    goto :deploy_section
)
if /I "%EXISTING_CHOICE%"=="d" goto :deploy_section
if /I "%EXISTING_CHOICE%"=="u" goto :uninstall_section

:configure_new_agent
set /p "AGENT_NAME=Agent name [%AGENT_NAME%]: "
set /p "AGENT_TYPE=Agent type (conversational|autonomous) [%AGENT_TYPE%]: "

set "AUTH_MODE=entra"
set /p "AUTH_MODE=Agent auth mode (entra|api_key|oauth2|none) [%AUTH_MODE%]: "

set "LLM_PROVIDER=foundry"
set /p "LLM_PROVIDER=LLM provider (foundry|openai|claude|gemini|mock) [%LLM_PROVIDER%]: "

set "LLM_MODEL=gpt-4.1-mini"
set /p "LLM_MODEL=LLM model name [%LLM_MODEL%]: "

echo.
echo --- Datasource Parameters ^(PostgreSQL + Key Vault^) ---
set "CREATE_SAMPLE_DB=n"
set /p "CREATE_SAMPLE_DB=Create and seed 'banking-credit-card' PostgreSQL sample DB now? (y/n) [%CREATE_SAMPLE_DB%]: "

set "PG_HOST=devfrontier-pg-recon-8954.postgres.database.azure.com"
set /p "PG_HOST=PostgreSQL Host [%PG_HOST%]: "

set "PG_PORT=5432"
set /p "PG_PORT=PostgreSQL Port [%PG_PORT%]: "

set "PG_DB=banking_credit_card"
set /p "PG_DB=PostgreSQL Database name [%PG_DB%]: "

set "PG_USER=pgadmin"
set /p "PG_USER=PostgreSQL Username [%PG_USER%]: "

set /p "KEYVAULT_URL=Azure Key Vault URL [%KEYVAULT_URL%]: "

set "PG_PASSWORD_SECRET=pg-password"
set /p "PG_PASSWORD_SECRET=Key Vault secret name for PostgreSQL password [%PG_PASSWORD_SECRET%]: "

set "DESCRIPTION=Conversational banking and credit card analyst agent recommending card usage/offers and identifying customers at risk of payment default."

echo.
echo [1/6] Creating conversational agent in '%AGENT_DIR%'...
%AF_CMD% create agent "%AGENT_NAME%" "%DESCRIPTION%" -t single-analyst -auth "%AUTH_MODE%" --agent-type "%AGENT_TYPE%" -d "%AGENT_DIR%" --platform "%PLATFORM%" --llm-provider "%LLM_PROVIDER%" --model "%LLM_MODEL%" --yes
if errorlevel 1 exit /b %ERRORLEVEL%

if /I not "%CREATE_SAMPLE_DB%"=="y" goto :skip_sample_db
echo.
echo [2/6] Provisioning ^& seeding 'banking-credit-card' PostgreSQL sample database...
if not "%KEYVAULT_URL%"=="" if not "%PG_PASSWORD_SECRET%"=="" (
    echo Retrieving PostgreSQL password from Key Vault '%KEYVAULT_URL%' ^(%PG_PASSWORD_SECRET%^)...
    %AF_CMD% create sample-db --domain banking-credit-card --host "%PG_HOST%" --port "%PG_PORT%" --database "%PG_DB%" --user "%PG_USER%" --keyvault-url "%KEYVAULT_URL%" --password-secret "%PG_PASSWORD_SECRET%"
    if errorlevel 1 exit /b !ERRORLEVEL!
    goto :add_datasource_step
)
set "PG_RAW_PASSWORD=%PG_PASSWORD%"
set /p "PG_RAW_PASSWORD=PostgreSQL password for seeding '%PG_DB%': "
%AF_CMD% create sample-db --domain banking-credit-card --host "%PG_HOST%" --port "%PG_PORT%" --database "%PG_DB%" --user "%PG_USER%" --password "%PG_RAW_PASSWORD%"
if errorlevel 1 exit /b %ERRORLEVEL%
goto :add_datasource_step

:skip_sample_db
echo.
echo [2/6] Skipping sample-db creation ^(using existing PostgreSQL '%PG_DB%' on '%PG_HOST%'^).

:add_datasource_step
echo.
echo [3/6] Registering PostgreSQL datasource with Key Vault secret reference...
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
echo     "sslmode": "require"
echo   }
echo }
) > "%PG_CONN_FILE%"

%AF_CMD% add datasource "%AGENT_DIR%" --type postgresql --connection-config "%PG_CONN_FILE%" --keyvault-url "%KEYVAULT_URL%" --password-secret "%PG_PASSWORD_SECRET%"
if errorlevel 1 exit /b %ERRORLEVEL%

echo.
echo [4/6] Analyzing task specification ^& planning agent orchestration...
set "TASK_SPEC=Conversational banking and credit card analyst assistant for bank analysts: (1) recommend optimal credit card usage, rewards categories, and card offers for each customer based on spend patterns and utilization; (2) analyze cardholders at risk of credit card payment default using utilization, missed/minimum payments, and delinquency signals; and (3) answer analyst follow-up questions conversationally using governed AgentFrontier NL2SQL."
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
echo === Group 3: 3-Part Deployment ^(default: Microsoft Foundry^) ===
set "DEPLOY_PLATFORM=microsoft_foundry"
set "DEPLOY_ENV=prod"
set /p "DEPLOY_ENV=Deployment environment (dev|staging|prod) [%DEPLOY_ENV%]: "

set "DEPLOY_ENDPOINT=%FOUNDRY_ENDPOINT%"
set /p "DEPLOY_ENDPOINT=Microsoft Foundry Project Endpoint [%DEPLOY_ENDPOINT%]: "

set "DRY_RUN_CHOICE=n"
set /p "DRY_RUN_CHOICE=Run as dry-run (local manifest only, no remote Azure/Foundry call)? (y/n) [%DRY_RUN_CHOICE%]: "

echo.
echo --- Deploy Part 1/3: Sample PostgreSQL Datasource ---
if /I "%CREATE_SAMPLE_DB%"=="y" (
    echo Sample PostgreSQL datasource '%PG_DB%' already deployed in Step 2 and attached to AgentFrontier.
) else (
    set "DEPLOY_SAMPLE_NOW=n"
    set /p "DEPLOY_SAMPLE_NOW=Deploy/seed sample 'banking-credit-card' datasource in PostgreSQL now? (y/n) [%DEPLOY_SAMPLE_NOW%]: "
    if /I "!DEPLOY_SAMPLE_NOW!"=="y" (
        if not "%KEYVAULT_URL%"=="" if not "%PG_PASSWORD_SECRET%"=="" (
            echo Retrieving PostgreSQL password from Key Vault '%KEYVAULT_URL%' ^(%PG_PASSWORD_SECRET%^)...
            %AF_CMD% create sample-db --domain banking-credit-card --host "%PG_HOST%" --port "%PG_PORT%" --database "%PG_DB%" --user "%PG_USER%" --keyvault-url "%KEYVAULT_URL%" --password-secret "%PG_PASSWORD_SECRET%"
            if errorlevel 1 exit /b !ERRORLEVEL!
        ) else (
            set "PG_RAW_PASSWORD=%PG_PASSWORD%"
            set /p "PG_RAW_PASSWORD=PostgreSQL password for seeding '%PG_DB%': "
            %AF_CMD% create sample-db --domain banking-credit-card --host "%PG_HOST%" --port "%PG_PORT%" --database "%PG_DB%" --user "%PG_USER%" --password "!PG_RAW_PASSWORD!"
            if errorlevel 1 exit /b !ERRORLEVEL!
        )
    ) else (
        echo Using existing PostgreSQL datasource '%PG_DB%' on '%PG_HOST%'.
    )
)

echo.
echo --- Deploy Part 2/3: Dedicated 1-to-1 AgentFrontier MCP Container App ---
set "DEPLOY_MCP_NOW=y"
set /p "DEPLOY_MCP_NOW=Deploy dedicated AgentFrontier MCP Server as Azure Container App? (y/n) [%DEPLOY_MCP_NOW%]: "
set "MCP_URL=%AGENTFRONTIER_MCP_URL%"
set "AZURE_RG=devfrontierai"
if /I not "%DEPLOY_MCP_NOW%"=="y" goto :ask_existing_mcp

set /p "AZURE_RG=Azure Resource Group for dedicated 1-to-1 MCP Container App [%AZURE_RG%]: "
set "MCP_DRY_FLAG="
if /I "%DRY_RUN_CHOICE%"=="y" set "MCP_DRY_FLAG=--dry-run"
%AF_CMD% deploy-mcp "%AGENT_DIR%" --resource-group "%AZURE_RG%" --env "%DEPLOY_ENV%" --endpoint "%DEPLOY_ENDPOINT%" --keyvault-url "%KEYVAULT_URL%" %MCP_DRY_FLAG%
if errorlevel 1 exit /b %ERRORLEVEL%
goto :deploy_part_3

:ask_existing_mcp
set /p "MCP_URL=Existing AgentFrontier MCP Server URL (optional) [%MCP_URL%]: "

:deploy_part_3
echo.
echo --- Deploy Part 3/3: Deploy Agent in Microsoft Foundry ^(attached to AgentFrontier MCP^) ---
set "TRIGGER_DEPLOY=y"
set /p "TRIGGER_DEPLOY=Deploy agent to Microsoft Foundry attached to the deployed AgentFrontier MCP? (y/n) [%TRIGGER_DEPLOY%]: "
if /I not "%TRIGGER_DEPLOY%"=="y" goto :skip_deploy

set "FOUNDRY_API_KEY=%AZURE_FOUNDRY_API_KEY%"
if "%FOUNDRY_API_KEY%"=="" set "FOUNDRY_API_KEY=%FOUNDRY_API_KEY%"

if /I "%DRY_RUN_CHOICE%"=="y" goto :optional_mcp
if not "%FOUNDRY_API_KEY%"=="" (
    set /p "FOUNDRY_API_KEY=Foundry API Key [press Enter to use AZURE_FOUNDRY_API_KEY]: "
    goto :optional_mcp
)
set /p "FOUNDRY_API_KEY=Foundry API Key (leave blank to use 'az login' Entra ID token): "

:optional_mcp
set "MCP_CONN_ID=%AGENTFRONTIER_MCP_CONN_ID%"
set /p "MCP_CONN_ID=Foundry MCP Project Connection ID (optional) [%MCP_CONN_ID%]: "

echo.
echo Deploying agent to '%DEPLOY_PLATFORM%' ^(%DEPLOY_ENV%^)...
set "DEPLOY_EXTRA="
if not "%FOUNDRY_API_KEY%"=="" set "AZURE_FOUNDRY_API_KEY=%FOUNDRY_API_KEY%"
if not "%MCP_URL%"=="" set DEPLOY_EXTRA=%DEPLOY_EXTRA% --mcp-url "%MCP_URL%"
if not "%MCP_CONN_ID%"=="" set DEPLOY_EXTRA=%DEPLOY_EXTRA% --mcp-connection-id "%MCP_CONN_ID%"
if /I "%DRY_RUN_CHOICE%"=="y" set DEPLOY_EXTRA=%DEPLOY_EXTRA% --dry-run

%AF_CMD% deploy "%AGENT_DIR%" --platform "%DEPLOY_PLATFORM%" --env "%DEPLOY_ENV%" --endpoint "%DEPLOY_ENDPOINT%" --keyvault-url "%KEYVAULT_URL%" --no-auto-mcp %DEPLOY_EXTRA%
if errorlevel 1 exit /b %ERRORLEVEL%

echo.
echo ============================================================
echo  Banking ^& Credit Card Analyst Agent Deployment Complete!
echo  Project directory : %AGENT_DIR%
echo  Agent type        : %AGENT_TYPE%
echo ============================================================
exit /b 0

:skip_deploy
echo.
echo [6/6] Skipping deployment. Run later with:
echo   %AF_CMD% deploy "%AGENT_DIR%" --platform microsoft_foundry --env prod --endpoint "%FOUNDRY_ENDPOINT%" --api-key ^<AZURE_FOUNDRY_API_KEY^>
echo.
echo ============================================================
echo  Banking ^& Credit Card Analyst Agent Ready ^(Not Deployed^)
echo  Project directory : %AGENT_DIR%
echo  Agent type        : %AGENT_TYPE%
echo ============================================================
exit /b 0

:uninstall_section
echo.
echo === Uninstall Agent from Microsoft Foundry ^& Azure Container Apps ===
set "UNINSTALL_ENDPOINT=%FOUNDRY_ENDPOINT%"
set /p "UNINSTALL_ENDPOINT=Microsoft Foundry Project Endpoint [%UNINSTALL_ENDPOINT%]: "

set "UNINSTALL_RG=devfrontierai"
set /p "UNINSTALL_RG=Azure Resource Group for dedicated MCP Container App [%UNINSTALL_RG%]: "

set "DELETE_LOCAL=n"
set /p "DELETE_LOCAL=Also delete local agent directory '%AGENT_DIR%'? (y/n) [%DELETE_LOCAL%]: "

set "UNINSTALL_EXTRA="
if /I "%DELETE_LOCAL%"=="y" set UNINSTALL_EXTRA=--delete-local

%AF_CMD% uninstall "%AGENT_DIR%" --endpoint "%UNINSTALL_ENDPOINT%" --resource-group "%UNINSTALL_RG%" %UNINSTALL_EXTRA%
if errorlevel 1 exit /b %ERRORLEVEL%
echo.
echo Uninstall complete.
endlocal
