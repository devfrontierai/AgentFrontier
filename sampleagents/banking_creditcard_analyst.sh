#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# AgentFrontier Sample Agent Builder: Banking & Credit Card Analyst (Conversational)
# ==============================================================================

echo "============================================================"
echo " AgentFrontier: Banking & Credit Card Analyst Agent Setup"
echo "============================================================"

# 1. Check if agentfrontier is installed
AF_CMD=""
if command -v agentfrontier >/dev/null 2>&1; then
  AF_CMD="agentfrontier"
elif command -v python >/dev/null 2>&1 && python -c "import agentfrontier" >/dev/null 2>&1; then
  AF_CMD="python -m agentfrontier.cli"
elif command -v python3 >/dev/null 2>&1 && python3 -c "import agentfrontier" >/dev/null 2>&1; then
  AF_CMD="python3 -m agentfrontier.cli"
else
  echo "ERROR: AgentFrontier is not installed in your current Python environment."
  echo ""
  echo "Install AgentFrontier using one of the following commands and re-run this script:"
  echo "  pip install -e . --no-build-isolation"
  echo "  pip install -e \".[postgres]\""
  exit 1
fi

echo "Using AgentFrontier CLI: $AF_CMD"
echo ""

ask() {
  local prompt="$1"
  local default="$2"
  local reply=""
  if [[ -n "$default" ]]; then
    read -r -p "$prompt [$default]: " reply
    echo "${reply:-$default}"
  else
    read -r -p "$prompt: " reply
    echo "$reply"
  fi
}

ask_secret() {
  local prompt="$1"
  local default="$2"
  local reply=""
  if [[ -n "$default" ]]; then
    read -r -s -p "$prompt [press Enter to use configured default]: " reply
    echo "" >&2
    echo "${reply:-$default}"
  else
    read -r -s -p "$prompt: " reply
    echo "" >&2
    echo "$reply"
  fi
}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEFAULT_POLICY_FILE="$SCRIPT_DIR/default_banking_policy.json"

echo "=== Group 1: Agent Creation Parameters (press Enter to accept defaults) ==="
AGENT_DIR=$(ask "Target agent directory" "tmp/agentfrontier/banking-creditcard-analyst")
AGENT_NAME="banking-creditcard-analyst"
AGENT_TYPE="conversational"
PLATFORM="microsoft_foundry"
FOUNDRY_ENDPOINT="https://devfrontierai-eastus2.services.ai.azure.com/api/projects/hospital-reconciliation-proj"
KEYVAULT_URL="https://devfrontier-kv-8954.vault.azure.net/"
CREATE_SAMPLE_DB="n"
PG_HOST="devfrontier-pg-recon-8954.postgres.database.azure.com"
PG_PORT="5432"
PG_DB="banking_credit_card"
PG_USER="pgadmin"
PG_PASSWORD_SECRET="pg-password"

SKIP_CREATE="false"
DO_UNINSTALL="false"
if [[ -d "$AGENT_DIR" || -f "$AGENT_DIR/agent.spec.json" ]]; then
  echo ""
  echo "Existing agent folder detected at '$AGENT_DIR'."
  EXISTING_CHOICE=$(ask "Choose action: [o]verwrite, [r]edeploy existing agent + MCP, [u]ninstall from Foundry/Azure, or [c]ancel? (o/r/u/c)" "r")
  if [[ "$EXISTING_CHOICE" =~ ^[Cc]$ ]]; then
    echo "Cancelled."
    exit 0
  elif [[ "$EXISTING_CHOICE" =~ ^[RrDd]$ ]]; then
    if python -c "import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if d.get('data_sources') else 1)" "$AGENT_DIR/agent.spec.json" >/dev/null 2>&1; then
      SKIP_CREATE="true"
    else
      echo "WARNING: Existing agent has no configured data_sources (likely from an incomplete run). Running full setup..."
    fi
  elif [[ "$EXISTING_CHOICE" =~ ^[Uu]$ ]]; then
    DO_UNINSTALL="true"
  fi
fi

if [[ "$DO_UNINSTALL" == "true" ]]; then
  echo ""
  echo "=== Uninstall Agent from Microsoft Foundry & Azure Container Apps ==="
  UNINSTALL_ENDPOINT=$(ask "Microsoft Foundry Project Endpoint" "$FOUNDRY_ENDPOINT")
  UNINSTALL_RG=$(ask "Azure Resource Group for dedicated MCP Container App" "devfrontierai")
  DELETE_LOCAL=$(ask "Also delete local agent directory '$AGENT_DIR'? (y/n)" "n")
  UNINSTALL_ARGS=(uninstall "$AGENT_DIR" --endpoint "$UNINSTALL_ENDPOINT" --resource-group "$UNINSTALL_RG")
  if [[ "$DELETE_LOCAL" =~ ^[Yy]$ ]]; then
    UNINSTALL_ARGS+=(--delete-local)
  fi
  $AF_CMD "${UNINSTALL_ARGS[@]}"
  echo ""
  echo "Uninstall complete."
  exit 0
fi

if [[ "$SKIP_CREATE" == "false" ]]; then
  AGENT_NAME=$(ask "Agent name" "$AGENT_NAME")
  AGENT_TYPE=$(ask "Agent type (conversational|autonomous)" "$AGENT_TYPE")
  AUTH_MODE=$(ask "Agent auth mode (entra|api_key|oauth2|none)" "entra")
  LLM_PROVIDER=$(ask "LLM provider (foundry|openai|claude|gemini|mock)" "foundry")
  LLM_MODEL=$(ask "LLM model name" "gpt-4.1-mini")

  echo ""
  echo "--- Datasource Parameters (PostgreSQL + Key Vault) ---"
  CREATE_SAMPLE_DB=$(ask "Create and seed 'banking-credit-card' PostgreSQL sample DB now? (y/n)" "n")
  PG_HOST=$(ask "PostgreSQL Host" "devfrontier-pg-recon-8954.postgres.database.azure.com")
  PG_PORT=$(ask "PostgreSQL Port" "5432")
  PG_DB=$(ask "PostgreSQL Database name" "banking_credit_card")
  PG_USER=$(ask "PostgreSQL Username" "pgadmin")
  KEYVAULT_URL=$(ask "Azure Key Vault URL" "$KEYVAULT_URL")
  PG_PASSWORD_SECRET=$(ask "Key Vault secret name for PostgreSQL password" "pg-password")

  DESCRIPTION="Conversational banking and credit card analyst agent recommending card usage/offers and identifying customers at risk of payment default."

  echo ""
  echo "[1/6] Creating conversational agent in '$AGENT_DIR'..."
  $AF_CMD create agent "$AGENT_NAME" "$DESCRIPTION" \
    -t single-analyst \
    -auth "$AUTH_MODE" \
    --agent-type "$AGENT_TYPE" \
    -d "$AGENT_DIR" \
    --platform "$PLATFORM" \
    --llm-provider "$LLM_PROVIDER" \
    --model "$LLM_MODEL" \
    --yes

  if [[ "$CREATE_SAMPLE_DB" =~ ^[Yy]$ ]]; then
    echo ""
    echo "[2/6] Provisioning & seeding 'banking-credit-card' PostgreSQL sample database..."
    if [[ -n "$KEYVAULT_URL" && -n "$PG_PASSWORD_SECRET" ]]; then
      echo "Retrieving PostgreSQL password from Key Vault '$KEYVAULT_URL' ($PG_PASSWORD_SECRET)..."
      $AF_CMD create sample-db \
        --domain banking-credit-card \
        --host "$PG_HOST" \
        --port "$PG_PORT" \
        --database "$PG_DB" \
        --user "$PG_USER" \
        --keyvault-url "$KEYVAULT_URL" \
        --password-secret "$PG_PASSWORD_SECRET"
    else
      PG_RAW_PASSWORD=$(ask_secret "PostgreSQL password for seeding '$PG_DB'" "${PG_PASSWORD:-}")
      $AF_CMD create sample-db \
        --domain banking-credit-card \
        --host "$PG_HOST" \
        --port "$PG_PORT" \
        --database "$PG_DB" \
        --user "$PG_USER" \
        --password "$PG_RAW_PASSWORD"
    fi
  else
    echo ""
    echo "[2/6] Skipping sample-db creation (using existing PostgreSQL '$PG_DB' on '$PG_HOST')."
  fi

  echo ""
  echo "[3/6] Registering PostgreSQL datasource with Key Vault secret reference..."
  PG_CONN_FILE="$AGENT_DIR/pg_connection.json"
  cat > "$PG_CONN_FILE" <<EOF
{
  "id": "banking_creditcard_pg",
  "type": "postgresql",
  "properties": {
    "host": "$PG_HOST",
    "port": $PG_PORT,
    "database": "$PG_DB",
    "user": "$PG_USER",
    "sslmode": "require"
  }
}
EOF

  $AF_CMD add datasource "$AGENT_DIR" \
    --type postgresql \
    --connection-config "$PG_CONN_FILE" \
    --keyvault-url "$KEYVAULT_URL" \
    --password-secret "$PG_PASSWORD_SECRET"

  echo ""
  echo "[4/6] Analyzing task specification & planning agent orchestration..."
  TASK_SPEC="Conversational banking and credit card analyst assistant for bank analysts: (1) recommend optimal credit card usage, rewards categories, and card offers for each customer based on spend patterns and utilization; (2) analyze cardholders at risk of credit card payment default using utilization, missed/minimum payments, and delinquency signals; and (3) answer analyst follow-up questions conversationally using governed AgentFrontier NL2SQL."
  $AF_CMD add task "$AGENT_DIR" "$TASK_SPEC"

  echo ""
  echo "=== Group 2: Governance Parameters ==="
  GOVERNANCE_SOURCE=$(ask "Governance policy JSON file or endpoint URL" "$DEFAULT_POLICY_FILE")
  echo "[5/6] Attaching governance policy from '$GOVERNANCE_SOURCE'..."
  if [[ "$GOVERNANCE_SOURCE" =~ ^https?:// ]]; then
    $AF_CMD add governance "$AGENT_DIR" --policy-endpoint "$GOVERNANCE_SOURCE"
  else
    $AF_CMD add governance "$AGENT_DIR" --policy "$GOVERNANCE_SOURCE"
  fi
fi

echo ""
echo "=== Group 3: 3-Part Deployment (default: Microsoft Foundry) ==="
DEPLOY_PLATFORM="microsoft_foundry"
DEPLOY_ENV=$(ask "Deployment environment (dev|staging|prod)" "prod")
DEPLOY_ENDPOINT=$(ask "Microsoft Foundry Project Endpoint" "$FOUNDRY_ENDPOINT")
DRY_RUN_CHOICE=$(ask "Run as dry-run (local manifest only, no remote Azure/Foundry call)? (y/n)" "n")

echo ""
echo "--- Deploy Part 1/3: Sample PostgreSQL Datasource ---"
if [[ "${CREATE_SAMPLE_DB:-n}" =~ ^[Yy]$ ]]; then
  echo "Sample PostgreSQL datasource '${PG_DB:-banking_credit_card}' already deployed and attached to AgentFrontier."
else
  DEPLOY_SAMPLE_NOW=$(ask "Deploy/seed sample 'banking-credit-card' datasource in PostgreSQL now? (y/n)" "n")
  if [[ "$DEPLOY_SAMPLE_NOW" =~ ^[Yy]$ ]]; then
    if [[ -n "${KEYVAULT_URL:-}" && -n "${PG_PASSWORD_SECRET:-pg-password}" ]]; then
      echo "Retrieving PostgreSQL password from Key Vault '$KEYVAULT_URL' (${PG_PASSWORD_SECRET:-pg-password})..."
      $AF_CMD create sample-db \
        --domain banking-credit-card \
        --host "${PG_HOST:-devfrontier-pg-recon-8954.postgres.database.azure.com}" \
        --port "${PG_PORT:-5432}" \
        --database "${PG_DB:-banking_credit_card}" \
        --user "${PG_USER:-pgadmin}" \
        --keyvault-url "$KEYVAULT_URL" \
        --password-secret "${PG_PASSWORD_SECRET:-pg-password}"
    else
      PG_RAW_PASSWORD=$(ask_secret "PostgreSQL password for seeding '${PG_DB:-banking_credit_card}'" "${PG_PASSWORD:-}")
      $AF_CMD create sample-db \
        --domain banking-credit-card \
        --host "${PG_HOST:-devfrontier-pg-recon-8954.postgres.database.azure.com}" \
        --port "${PG_PORT:-5432}" \
        --database "${PG_DB:-banking_credit_card}" \
        --user "${PG_USER:-pgadmin}" \
        --password "$PG_RAW_PASSWORD"
    fi
  else
    echo "Using existing PostgreSQL datasource '${PG_DB:-banking_credit_card}'."
  fi
fi

echo ""
echo "--- Deploy Part 2/3: Dedicated 1-to-1 AgentFrontier MCP Container App ---"
DEPLOY_MCP_NOW=$(ask "Deploy dedicated AgentFrontier MCP Server as Azure Container App? (y/n)" "y")
MCP_URL="${AGENTFRONTIER_MCP_URL:-}"
if [[ "$DEPLOY_MCP_NOW" =~ ^[Yy]$ ]]; then
  AZURE_RG=$(ask "Azure Resource Group for dedicated 1-to-1 MCP Container App" "devfrontierai")
  MCP_ARGS=(deploy-mcp "$AGENT_DIR" --resource-group "$AZURE_RG" --env "$DEPLOY_ENV" --endpoint "$DEPLOY_ENDPOINT" --keyvault-url "$KEYVAULT_URL")
  if [[ "$DRY_RUN_CHOICE" =~ ^[Yy]$ ]]; then
    MCP_ARGS+=(--dry-run)
  fi
  $AF_CMD "${MCP_ARGS[@]}"
else
  MCP_URL=$(ask "Existing AgentFrontier MCP Server URL (optional)" "$MCP_URL")
fi

echo ""
echo "--- Deploy Part 3/3: Deploy Agent in Microsoft Foundry (attached to AgentFrontier MCP) ---"
TRIGGER_DEPLOY=$(ask "Deploy agent to Microsoft Foundry attached to the deployed AgentFrontier MCP? (y/n)" "y")
if [[ "$TRIGGER_DEPLOY" =~ ^[Yy]$ ]]; then
  FOUNDRY_API_KEY="${AZURE_FOUNDRY_API_KEY:-${FOUNDRY_API_KEY:-}}"
  if [[ ! "$DRY_RUN_CHOICE" =~ ^[Yy]$ && -z "$FOUNDRY_API_KEY" ]]; then
    FOUNDRY_API_KEY=$(ask_secret "Foundry API Key (leave blank to use 'az login' Entra ID token)" "")
  fi

  MCP_CONN_ID=$(ask "Foundry MCP Project Connection ID (optional)" "${AGENTFRONTIER_MCP_CONN_ID:-}")

  echo ""
  echo "Deploying agent to '$DEPLOY_PLATFORM' ($DEPLOY_ENV)..."
  DEPLOY_ARGS=(
    deploy "$AGENT_DIR"
    --platform "$DEPLOY_PLATFORM"
    --env "$DEPLOY_ENV"
    --endpoint "$DEPLOY_ENDPOINT"
    --keyvault-url "$KEYVAULT_URL"
    --no-auto-mcp
  )
  if [[ -n "$FOUNDRY_API_KEY" ]]; then
    DEPLOY_ARGS+=(--api-key "$FOUNDRY_API_KEY")
  fi
  if [[ -n "$MCP_URL" ]]; then
    DEPLOY_ARGS+=(--mcp-url "$MCP_URL")
  fi
  if [[ -n "$MCP_CONN_ID" ]]; then
    DEPLOY_ARGS+=(--mcp-connection-id "$MCP_CONN_ID")
  fi
  if [[ "$DRY_RUN_CHOICE" =~ ^[Yy]$ ]]; then
    DEPLOY_ARGS+=(--dry-run)
  fi

  DEPLOY_OUT=$($AF_CMD "${DEPLOY_ARGS[@]}")
  echo "$DEPLOY_OUT"

  echo ""
  echo "============================================================"
  echo " Banking & Credit Card Analyst Agent Deployment Complete!"
  echo " Project directory : $AGENT_DIR"
  echo " Agent type        : $AGENT_TYPE"
  echo "============================================================"
else
  echo ""
  echo "Skipping Foundry agent deployment. Run later with:"
  echo "  $AF_CMD deploy \"$AGENT_DIR\" --platform microsoft_foundry --env \"$DEPLOY_ENV\" --endpoint \"$DEPLOY_ENDPOINT\""
  echo ""
  echo "============================================================"
  echo " Banking & Credit Card Analyst Agent Ready (Not Deployed)"
  echo " Project directory : $AGENT_DIR"
  echo " Agent type        : $AGENT_TYPE"
  echo "============================================================"
fi
