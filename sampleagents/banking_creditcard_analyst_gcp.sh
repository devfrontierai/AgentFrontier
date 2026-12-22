#!/usr/bin/env bash
set -euo pipefail

echo "======================================================================"
echo " AgentFrontier: Banking & Credit Card Analyst (Google Cloud / Vertex)"
echo "======================================================================"
echo

if command -v agentfrontier >/dev/null 2>&1; then
  AF_CMD="agentfrontier"
elif python3 -c "import agentfrontier" >/dev/null 2>&1; then
  AF_CMD="python3 -m agentfrontier.cli"
else
  echo "ERROR: AgentFrontier is not installed in your current Python environment."
  echo "Install with: pip install -e '.[postgres]'"
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEFAULT_POLICY_FILE="${SCRIPT_DIR}/default_banking_policy.json"

read -rp "Target agent directory [tmp/agentfrontier/banking-creditcard-analyst-gcp]: " AGENT_DIR
AGENT_DIR="${AGENT_DIR:-tmp/agentfrontier/banking-creditcard-analyst-gcp}"

AGENT_NAME="banking-creditcard-analyst-gcp"
AGENT_TYPE="conversational"
PLATFORM="google_cloud"
GCP_PROJECT="devfrontier-gcp-proj"
GCP_LOCATION="us-central1"
PG_HOST="localhost"
PG_PORT="5432"
PG_DB="banking_credit_card"
PG_USER="postgres"

read -rp "Agent name [$AGENT_NAME]: " in_name; AGENT_NAME="${in_name:-$AGENT_NAME}"
read -rp "Agent type (conversational|autonomous) [$AGENT_TYPE]: " in_type; AGENT_TYPE="${in_type:-$AGENT_TYPE}"
read -rp "Agent auth mode (oauth2|api_key|none) [oauth2]: " AUTH_MODE; AUTH_MODE="${AUTH_MODE:-oauth2}"
read -rp "LLM provider (gemini|openai|claude|mock) [gemini]: " LLM_PROVIDER; LLM_PROVIDER="${LLM_PROVIDER:-gemini}"
read -rp "LLM model name [gemini-2.5-flash]: " LLM_MODEL; LLM_MODEL="${LLM_MODEL:-gemini-2.5-flash}"

read -rp "Create and seed 'banking-credit-card' PostgreSQL sample DB now? (y/n) [n]: " CREATE_SAMPLE_DB
CREATE_SAMPLE_DB="${CREATE_SAMPLE_DB:-n}"
read -rp "PostgreSQL / Cloud SQL Host [$PG_HOST]: " in_host; PG_HOST="${in_host:-$PG_HOST}"
read -rp "PostgreSQL Port [$PG_PORT]: " in_port; PG_PORT="${in_port:-$PG_PORT}"
read -rp "PostgreSQL Database name [$PG_DB]: " in_db; PG_DB="${in_db:-$PG_DB}"
read -rp "PostgreSQL Username [$PG_USER]: " in_user; PG_USER="${in_user:-$PG_USER}"
read -rp "GCP Secret Manager / Key Vault URI (optional) []: " SECRET_RESOURCE

DESCRIPTION="Conversational banking and credit card analyst agent on Google Cloud Vertex AI recommending card offers and detecting payment default risk."

echo "[1/6] Creating conversational Google Cloud agent in '$AGENT_DIR'..."
$AF_CMD create agent "$AGENT_NAME" "$DESCRIPTION" -t single-analyst -auth "$AUTH_MODE" --agent-type "$AGENT_TYPE" -d "$AGENT_DIR" --platform "$PLATFORM" --llm-provider "$LLM_PROVIDER" --model "$LLM_MODEL" --yes

if [[ "${CREATE_SAMPLE_DB,,}" == "y" ]]; then
  read -rsp "PostgreSQL password for seeding '$PG_DB': " PG_RAW_PASSWORD
  echo
  $AF_CMD create sample-db --domain banking-credit-card --host "$PG_HOST" --port "$PG_PORT" --database "$PG_DB" --user "$PG_USER" --password "$PG_RAW_PASSWORD"
fi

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
    "sslmode": "prefer"
  }
}
EOF

if [[ -n "$SECRET_RESOURCE" ]]; then
  $AF_CMD add datasource "$AGENT_DIR" --type postgresql --connection-config "$PG_CONN_FILE" --keyvault-url "$SECRET_RESOURCE" --password-secret "pg-password"
else
  $AF_CMD add datasource "$AGENT_DIR" --type postgresql --connection-config "$PG_CONN_FILE"
fi

TASK_SPEC="Conversational banking and credit card analyst assistant for bank analysts: recommend optimal credit card usage/offers and identify cardholders at risk of payment default using governed AgentFrontier NL2SQL."
$AF_CMD add task "$AGENT_DIR" "$TASK_SPEC"

read -rp "Governance policy JSON file or endpoint URL [$DEFAULT_POLICY_FILE]: " GOVERNANCE_SOURCE
GOVERNANCE_SOURCE="${GOVERNANCE_SOURCE:-$DEFAULT_POLICY_FILE}"
if [[ "$GOVERNANCE_SOURCE" == http* ]]; then
  $AF_CMD add governance "$AGENT_DIR" --policy-endpoint "$GOVERNANCE_SOURCE"
else
  $AF_CMD add governance "$AGENT_DIR" --policy "$GOVERNANCE_SOURCE"
fi

read -rp "Deployment environment (dev|staging|prod) [prod]: " DEPLOY_ENV; DEPLOY_ENV="${DEPLOY_ENV:-prod}"
read -rp "Google Cloud Project ID [$GCP_PROJECT]: " in_proj; GCP_PROJECT="${in_proj:-$GCP_PROJECT}"
read -rp "Google Cloud Region / Location [$GCP_LOCATION]: " in_loc; GCP_LOCATION="${in_loc:-$GCP_LOCATION}"
VERTEX_ENDPOINT="https://${GCP_LOCATION}-aiplatform.googleapis.com"
read -rp "Google Cloud Vertex AI Endpoint [$VERTEX_ENDPOINT]: " in_ep; VERTEX_ENDPOINT="${in_ep:-$VERTEX_ENDPOINT}"
read -rp "Run as dry-run (local manifest + Cloud Run MCP bundle)? (y/n) [y]: " DRY_RUN_CHOICE; DRY_RUN_CHOICE="${DRY_RUN_CHOICE:-y}"

python3 -c "import json,sys; from pathlib import Path; p=Path(sys.argv[1])/'deploy.json'; d=json.loads(p.read_text()) if p.exists() else {}; d['gcp_project']=sys.argv[2]; d['location']=sys.argv[3]; p.write_text(json.dumps(d,indent=2))" "$AGENT_DIR" "$GCP_PROJECT" "$GCP_LOCATION"

if [[ "${DRY_RUN_CHOICE,,}" == "y" ]]; then
  $AF_CMD deploy "$AGENT_DIR" --platform google_cloud --env "$DEPLOY_ENV" --endpoint "$VERTEX_ENDPOINT" --dry-run
else
  $AF_CMD deploy "$AGENT_DIR" --platform google_cloud --env "$DEPLOY_ENV" --endpoint "$VERTEX_ENDPOINT"
fi

echo "Vertex AI Console: https://console.cloud.google.com/vertex-ai/agent-builder?project=$GCP_PROJECT"
