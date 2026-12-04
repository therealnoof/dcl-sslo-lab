#!/usr/bin/env bash
# deploy/install.sh - install AI-Assisted Data Classification with SSLO (internal name: dcl) as proper services, whoever runs it.
#
# Usage (from the cloned repo, as root or with sudo):
#   sudo ./deploy/install.sh classifier      # Ubuntu A: ICAP server + dashboard
#   sudo ./deploy/install.sh repo [NAME]     # Ubuntu B: HTTPS repository (NAME default repo.lab.local)
#   sudo ./deploy/install.sh all  [NAME]     # one-VM lab: everything on this host
#
# What it does, and why:
#   * Creates a locked-down system account "dcl" (no login shell). The services run
#     as dcl, never as root, so a bug in a document parser can't take over the host.
#   * Copies the code to /opt/dcl-lab (or uses it in place if you cloned there) and
#     makes dcl the owner, so the services can write logs/ and repo_store/.
#   * Builds the Python virtual environment AS dcl, so file ownership stays right
#     even when you run this script as root.
#   * Installs the systemd units and starts them.
# Safe to re-run: every step checks before it changes anything.
#
# Environment overrides:
#   APP_DIR=/opt/dcl-lab   SVC_USER=dcl   SKIP_SYSTEMD=1 (copy files only, don't start)
set -euo pipefail

ROLE="${1:-}"
REPO_NAME="${2:-repo.lab.local}"
APP_DIR="${APP_DIR:-/opt/dcl-lab}"
SVC_USER="${SVC_USER:-dcl}"
SVC_HOME="/var/lib/${SVC_USER}"          # holds the model cache, outside the code folder
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

say()  { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33mWARNING: %s\033[0m\n' "$*"; }
as_svc() { sudo -u "$SVC_USER" -H env HOME="$SVC_HOME" "$@"; }   # run a command as dcl

case "$ROLE" in
  classifier|repo|all) ;;
  *) echo "Usage: sudo $0 classifier | repo [NAME] | all [NAME]"; exit 1 ;;
esac
if [[ $EUID -ne 0 ]]; then
  echo "Please run with sudo:  sudo $0 $*"; exit 1
fi

# ------------------------------------------------------------------ packages
say "Installing OS packages"
PKGS=(python3-venv python3-dev git openssl sudo)
[[ "$ROLE" != "repo" ]] && PKGS+=(tesseract-ocr)
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q "${PKGS[@]}"

# ------------------------------------------------------------------ service account
if id "$SVC_USER" >/dev/null 2>&1; then
  say "Service account '$SVC_USER' already exists"
else
  say "Creating service account '$SVC_USER' (no login shell)"
  useradd --system --home-dir "$SVC_HOME" --create-home --shell /usr/sbin/nologin "$SVC_USER"
fi
mkdir -p "$SVC_HOME" && chown "$SVC_USER:$SVC_USER" "$SVC_HOME"

# ------------------------------------------------------------------ code
if [[ "$SRC_DIR" != "$APP_DIR" ]]; then
  say "Copying code from $SRC_DIR to $APP_DIR"
  mkdir -p "$APP_DIR"
  # Copy everything except a virtualenv or local data from the source checkout.
  tar -C "$SRC_DIR" --exclude=.venv --exclude=logs/events.jsonl --exclude=repo_store -cf - . \
    | tar -C "$APP_DIR" -xf -
else
  say "Using the checkout already at $APP_DIR"
fi
mkdir -p "$APP_DIR/logs" "$APP_DIR/repo_store"
chown -R "$SVC_USER:$SVC_USER" "$APP_DIR"
# Let root keep running "git pull" in a folder owned by dcl.
git config --system --get-all safe.directory 2>/dev/null | grep -qx "$APP_DIR" \
  || git config --system --add safe.directory "$APP_DIR"

# ------------------------------------------------------------------ python env (as dcl)
say "Building the Python environment as '$SVC_USER'"
[[ -x "$APP_DIR/.venv/bin/python" ]] || as_svc python3 -m venv "$APP_DIR/.venv"
PIP="$APP_DIR/.venv/bin/pip"
as_svc "$PIP" install -q --upgrade pip
if [[ "$ROLE" == "repo" ]]; then
  as_svc "$PIP" install -q fastapi "uvicorn[standard]" python-multipart
else
  if command -v nvidia-smi >/dev/null 2>&1; then
    say "NVIDIA GPU found - installing the default (CUDA) PyTorch build"
  else
    say "No GPU found - installing the smaller CPU-only PyTorch build"
    if ! as_svc "$PIP" install -q torch --index-url https://download.pytorch.org/whl/cpu; then
      warn "download.pytorch.org unreachable - falling back to the default PyTorch build (larger download)"
    fi
  fi
  as_svc "$PIP" install -q -r "$APP_DIR/requirements.txt"

  say "Downloading the embedding model into $SVC_HOME (one time)"
  if ! as_svc "$APP_DIR/.venv/bin/python" -c \
      "from sentence_transformers import SentenceTransformer as S; S('BAAI/bge-small-en-v1.5')"; then
    warn "Model download failed (no internet?). The classifier will run in markings-only mode until it succeeds."
  fi
fi

# ------------------------------------------------------------------ repo certificate
if [[ "$ROLE" != "classifier" ]]; then
  if [[ -f "$APP_DIR/certs/repo.crt" ]]; then
    say "Repo certificate already exists"
  else
    say "Creating the repo server certificate for $REPO_NAME (issued by the lab internal CA)"
    (cd "$APP_DIR" && as_svc ./make_certs.sh "$REPO_NAME")
  fi
fi

# ------------------------------------------------------------------ systemd
UNITS=()
[[ "$ROLE" != "repo" ]] && UNITS+=(dcl-icap dcl-dashboard)
[[ "$ROLE" != "classifier" ]] && UNITS+=(dcl-repo)

say "Installing systemd units: ${UNITS[*]}"
for u in "${UNITS[@]}"; do
  # Rewrite the account and folder in case they were overridden.
  sed -e "s#^User=.*#User=${SVC_USER}#" -e "s#^Group=.*#Group=${SVC_USER}#" \
      -e "s#/opt/dcl-lab#${APP_DIR}#g" -e "s#/var/lib/dcl#${SVC_HOME}#g" \
      "$APP_DIR/systemd/$u.service" > "/etc/systemd/system/$u.service"
done
if [[ "${SKIP_SYSTEMD:-0}" == "1" ]] || ! command -v systemctl >/dev/null 2>&1; then
  warn "systemd not used (SKIP_SYSTEMD=1 or no systemctl). Unit files copied only."
else
  systemctl daemon-reload
  for u in "${UNITS[@]}"; do systemctl enable -q "$u"; systemctl restart "$u"; done
  sleep 3
  for u in "${UNITS[@]}"; do
    printf '  %-16s %s\n' "$u" "$(systemctl is-active "$u")"
  done
  # The ICAP service loads PyTorch and the model BEFORE it opens port 1344,
  # so "active" can come 10-30 s before it actually accepts connections.
  if [[ "$ROLE" != "repo" ]]; then
    printf '  waiting for ICAP port 1344 '
    for _ in $(seq 1 90); do
      if ss -ltn 2>/dev/null | grep -q ':1344 '; then printf ' open\n'; break; fi
      printf '.'; sleep 1
    done
    ss -ltn 2>/dev/null | grep -q ':1344 ' \
      || { printf '\n'; warn "port 1344 not open after 90 s - check: journalctl -u dcl-icap -n 40"; }
  fi
fi

say "Done."
[[ "$ROLE" != "repo" ]] && echo "  ICAP:      port 1344   (check: $APP_DIR/.venv/bin/python $APP_DIR/tools/icap_client.py --options)"
[[ "$ROLE" != "repo" ]] && echo "  Dashboard: http://$(hostname -I | awk '{print $1}'):8090"
[[ "$ROLE" != "classifier" ]] && echo "  Repo:      https://$REPO_NAME  (port 443)"
[[ "$ROLE" != "repo" ]] && echo "  Logs:      journalctl -u dcl-icap -f"
[[ "$ROLE" != "classifier" ]] && echo "  Repo log:  journalctl -u dcl-repo -f"
echo "  Update:    cd $APP_DIR && git pull && sudo ./deploy/install.sh $ROLE"
