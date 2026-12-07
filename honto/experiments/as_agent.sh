#!/usr/bin/env bash
# Run a command as the unprivileged experiment user, with a reset environment (Linux CI runners only).
#
#   as_agent.sh --create                         make the user (once per job)
#   as_agent.sh [-C <dir>] <command> [args...]   run as the user, in <dir>
#
# The user (hxagent) has no sudo, is in no group but its own, and cannot read the runner's home (chmod 700), so it
# can't reach the runner's process environments, the job's other files or its tokens. sudo resets the environment.
# Only the variable named by HONTO_MODEL_VAR (the model token, when the calling step holds it) is passed through,
# plus a fixed PATH, HOME, LANG and CI. The agent, the isolation checks and the grader all go through this wrapper,
# so the checks see what the agent sees.
set -euo pipefail
AGENT=hxagent
if [ "${1:-}" = "--create" ]; then
  sudo useradd --create-home --shell /bin/bash --user-group "$AGENT"
  sudo chmod 700 "/home/$AGENT"
  chmod 700 "$HOME"            # the runner's home: workspace, _temp, tool caches written by actions
  id "$AGENT"
  exit 0
fi
dir=/
if [ "${1:-}" = "-C" ]; then dir=$2; shift 2; fi
cd /                           # sudo keeps the cwd, and the agent user can't enter the runner's
path=/home/$AGENT/.local/bin:/usr/local/bin:/usr/bin:/bin   # ~/.local/bin: `pip install --user` in a setup command
if [ -n "${pythonLocation:-}" ]; then path="$pythonLocation/bin:$path"; fi     # actions/setup-python
if command -v node > /dev/null; then
  path="$(dirname "$(command -v node)"):$(npm prefix -g 2> /dev/null)/bin:$path"
fi
keep=()
if [ -n "${HONTO_MODEL_VAR:-}" ]; then
  case "$HONTO_MODEL_VAR" in
    CLAUDE_CODE_OAUTH_TOKEN|ANTHROPIC_API_KEY) keep=("--preserve-env=$HONTO_MODEL_VAR") ;;
    *) echo "as_agent.sh: refusing to pass $HONTO_MODEL_VAR" >&2; exit 2 ;;
  esac
fi
# env -u: sudo's own SUDO_* variables go too (the command line it ran, and who ran it).
exec sudo -u "$AGENT" -H "${keep[@]}" -- /usr/bin/env \
  -u SUDO_COMMAND -u SUDO_USER -u SUDO_UID -u SUDO_GID -u MAIL \
  PATH="$path" HOME="/home/$AGENT" LANG=C.UTF-8 CI=true DISABLE_AUTOUPDATER=1 DISABLE_TELEMETRY=1 \
  /bin/bash -c 'cd "$0" && exec "$@"' "$dir" "$@"
