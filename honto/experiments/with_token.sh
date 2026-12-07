#!/usr/bin/env bash
# Expose the model token under the provider's variable name, for one command, and nothing else.
#
#   with_token.sh <agent.json> <command> [args...]
#
# The calling step holds the token as HONTO_MODEL_TOKEN (the reusable workflow's model_token secret). This moves it to
# agent.json's token_env (e.g. CLAUDE_CODE_OAUTH_TOKEN) with a shell builtin, so it never appears on a command line,
# and sets HONTO_MODEL_VAR so that as_agent.sh passes exactly that variable through to the agent user.
set -euo pipefail
var=$(python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))["token_env"])' "$1")
shift
case "$var" in
  CLAUDE_CODE_OAUTH_TOKEN|ANTHROPIC_API_KEY) ;;
  *) echo "with_token.sh: unknown token variable $var" >&2; exit 2 ;;
esac
if [ -z "${HONTO_MODEL_TOKEN:-}" ]; then echo "with_token.sh: the model_token secret is empty" >&2; exit 1; fi
export "$var=$HONTO_MODEL_TOKEN"
unset HONTO_MODEL_TOKEN
export HONTO_MODEL_VAR="$var"
exec "$@"
