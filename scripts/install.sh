#!/usr/bin/env bash
# Clio — guided, inspectable Docker installer for Linux and macOS.
#
# Creates a small, self-contained directory (default: ./clio) with an auditable
# docker-compose.yml and a 0600 .env file, pulls the prebuilt image from GHCR,
# starts Clio, waits for /readyz, and runs scripts/preflight.py inside the
# container to confirm where data can go.
#
# Inspect before running (recommended):
#   curl -fsSL https://raw.githubusercontent.com/jordanboyce/clio/master/scripts/install.sh -o install-clio.sh
#   less install-clio.sh
#   bash install-clio.sh --dry-run
#   bash install-clio.sh
#
# Examples:
#   bash install-clio.sh                           # solo on 127.0.0.1:8473 (slim)
#   bash install-clio.sh --image latest --gpu      # full image (OCR + Whisper) with NVIDIA GPU
#   bash install-clio.sh --mode team               # LAN/team with generated AUTH_PASSWORD
#   bash install-clio.sh --mode secure             # CLIO_PROFILE=secure, OFFLINE_MODE=1, read-only container
#   bash install-clio.sh --upgrade                 # pull latest image, keep clio-data volume

set -euo pipefail

REGISTRY_IMAGE="ghcr.io/jordanboyce/clio"
MODE="solo"
IMAGE_TAG="slim"
PORT="8473"
BIND_ADDRESS=""
INSTALL_DIR="${CLIO_INSTALL_DIR:-./clio}"
PASSWORD=""
ALLOWED_HOSTS=""
GPU_MODE="auto"
DRY_RUN=0
UPGRADE=0
NON_INTERACTIVE=0

usage() {
    cat <<'EOF'
Clio Docker installer (zero-clone, prebuilt GHCR image)

Usage:
  install.sh [options]

Options:
  --mode solo|team|secure   Deployment posture (default: solo)
                              solo   : 127.0.0.1 only, no password
                              team   : 0.0.0.0 with generated AUTH_PASSWORD
                              secure : CLIO_PROFILE=secure, OFFLINE_MODE=1,
                                       read-only non-root container (10001:10001)
  --image TAG               Image tag: slim (default), latest, bge-slim, bge,
                            or a pinned version such as 1.28.0-slim
  --port PORT               Host port to publish (default: 8473)
  --bind ADDR               Host bind address (default: 127.0.0.1 for solo/secure,
                            0.0.0.0 for team)
  --dir PATH                Directory for docker-compose.yml and .env (default: ./clio)
  --password SECRET         Shared password (>= 12 chars) for team/network installs
                            (omit to generate a random 32-char password)
  --allowed-hosts HOSTS     Comma-separated hostnames for ALLOWED_HOSTS
  --gpu                     Enable NVIDIA GPU passthrough
  --no-gpu                  Disable NVIDIA GPU auto-detection
  --upgrade                 Pull the configured image and recreate the container
  --dry-run                 Print generated docker-compose.yml and .env without running
  --yes                     Do not prompt interactively
  -h, --help                Show this help
EOF
}

die() {
    printf 'error: %s\n' "$1" >&2
    exit 1
}

validate_safe_token() {
    local name="$1"
    local val="$2"
    if [[ "$val" =~ [[:space:]\"\'\`\$\\] ]]; then
        die "invalid characters in ${name}"
    fi
}

generate_password() {
    if command -v openssl >/dev/null 2>&1; then
        openssl rand -base64 24 | tr '+/' '-_' | tr -d '='
    elif [ -r /dev/urandom ]; then
        LC_ALL=C tr -dc 'A-Za-z0-9_-' </dev/urandom | head -c 32
    else
        die "cannot generate a random password (install openssl or pass --password)"
    fi
}

while [ $# -gt 0 ]; do
    case "$1" in
        --mode)           [ $# -ge 2 ] || die "--mode requires a value"; MODE="$2"; shift 2 ;;
        --image|--tag)    [ $# -ge 2 ] || die "$1 requires a value"; IMAGE_TAG="$2"; shift 2 ;;
        --port)           [ $# -ge 2 ] || die "--port requires a value"; PORT="$2"; shift 2 ;;
        --bind)           [ $# -ge 2 ] || die "--bind requires a value"; BIND_ADDRESS="$2"; shift 2 ;;
        --dir)            [ $# -ge 2 ] || die "--dir requires a value"; INSTALL_DIR="$2"; shift 2 ;;
        --password)       [ $# -ge 2 ] || die "--password requires a value"; PASSWORD="$2"; shift 2 ;;
        --allowed-hosts)  [ $# -ge 2 ] || die "--allowed-hosts requires a value"; ALLOWED_HOSTS="$2"; shift 2 ;;
        --gpu)            GPU_MODE="on"; shift ;;
        --no-gpu)         GPU_MODE="off"; shift ;;
        --upgrade)        UPGRADE=1; shift ;;
        --dry-run)        DRY_RUN=1; shift ;;
        --yes|-y)         NON_INTERACTIVE=1; shift ;;
        -h|--help)        usage; exit 0 ;;
        *)                die "unknown option: $1 (try --help)" ;;
    esac
done

case "$MODE" in
    solo|team|secure) ;;
    *) die "--mode must be solo, team, or secure (got: ${MODE})" ;;
esac

[[ "$PORT" =~ ^[0-9]+$ ]] && [ "$PORT" -ge 1 ] && [ "$PORT" -le 65535 ] \
    || die "--port must be a number between 1 and 65535"

validate_safe_token "--image" "$IMAGE_TAG"
validate_safe_token "--allowed-hosts" "$ALLOWED_HOSTS"

if [ -z "$BIND_ADDRESS" ]; then
    if [ "$MODE" = "team" ]; then
        BIND_ADDRESS="0.0.0.0"
    else
        BIND_ADDRESS="127.0.0.1"
    fi
fi
validate_safe_token "--bind" "$BIND_ADDRESS"

# Upgrade path: reuse existing directory without overwriting .env.
if [ "$UPGRADE" -eq 1 ]; then
    [ -f "${INSTALL_DIR}/docker-compose.yml" ] || die "no docker-compose.yml found in ${INSTALL_DIR}"
    if [ "$DRY_RUN" -eq 1 ]; then
        printf '[dry-run] cd %s && docker compose pull && docker compose up -d\n' "$INSTALL_DIR"
        exit 0
    fi
    command -v docker >/dev/null 2>&1 || die "docker is required"
    (cd "$INSTALL_DIR" && docker compose pull && docker compose up -d)
    printf '\nClio upgraded. Your data volume (clio-data) was preserved.\n'
    exit 0
fi

# Determine whether a shared password is needed.
GENERATED_PASSWORD=0
IS_LOOPBACK=0
case "$BIND_ADDRESS" in
    127.0.0.1|::1|localhost) IS_LOOPBACK=1 ;;
esac

if [ "$MODE" = "team" ] || [ "$IS_LOOPBACK" -eq 0 ]; then
    if [ -n "$PASSWORD" ]; then
        [ "${#PASSWORD}" -ge 12 ] || die "--password must be at least 12 characters"
    else
        PASSWORD="$(generate_password)"
        GENERATED_PASSWORD=1
    fi
elif [ -n "$PASSWORD" ]; then
    [ "${#PASSWORD}" -ge 12 ] || die "--password must be at least 12 characters"
fi

# GPU detection.
USE_GPU=0
if [ "$GPU_MODE" = "on" ]; then
    USE_GPU=1
elif [ "$GPU_MODE" = "auto" ]; then
    if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi >/dev/null 2>&1; then
        USE_GPU=1
    fi
fi

FULL_IMAGE="${REGISTRY_IMAGE}:${IMAGE_TAG}"
CLIO_PROFILE="standard"
OFFLINE_MODE="0"
if [ "$MODE" = "secure" ]; then
    CLIO_PROFILE="secure"
    OFFLINE_MODE="1"
fi

render_env() {
    local pw_value="$1"
    cat <<EOF
# Clio deployment configuration (generated by scripts/install.sh)
# Keep this file private (chmod 600).
CLIO_IMAGE=${FULL_IMAGE}
BIND_ADDRESS=${BIND_ADDRESS}
HOST_PORT=${PORT}
CLIO_PROFILE=${CLIO_PROFILE}
OFFLINE_MODE=${OFFLINE_MODE}
AUTH_PASSWORD=${pw_value}
ALLOWED_HOSTS=${ALLOWED_HOSTS}
EOF
}

render_compose() {
    cat <<'EOF'
# Clio — self-hosted knowledge base with cited, verifiable answers.
# Generated by scripts/install.sh. Review freely; no build step required.
name: clio

services:
  clio:
    image: ${CLIO_IMAGE}
    container_name: clio
    restart: unless-stopped
    ports:
      - "${BIND_ADDRESS}:${HOST_PORT}:8473"
    env_file:
      - .env
    environment:
      - DATA_DIR=/app/data
      - HOST=0.0.0.0
      - PORT=8473
      - BIND_ADDRESS=${BIND_ADDRESS}
      - EMBEDDING_PROVIDER=local
      - OLLAMA_BASE_URL=${OLLAMA_BASE_URL:-http://host.docker.internal:11434}
EOF

    if [ "$MODE" = "secure" ]; then
        cat <<'EOF'
      - PYTHONDONTWRITEBYTECODE=1
      - HOME=/tmp
    user: "10001:10001"
    read_only: true
    tmpfs:
      - /tmp:size=512m,mode=1777
EOF
    fi

    cat <<'EOF'
    volumes:
      - clio-data:/app/data
    extra_hosts:
      - "host.docker.internal:host-gateway"
    cap_drop:
      - ALL
    security_opt:
      - no-new-privileges:true
    pids_limit: 512
    stop_grace_period: 60s
EOF

    if [ "$USE_GPU" -eq 1 ]; then
        cat <<'EOF'
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              count: all
              capabilities: [gpu]
EOF
    fi

    cat <<'EOF'

volumes:
  clio-data:
EOF
}

if [ "$DRY_RUN" -eq 1 ]; then
    printf '=== [dry-run] Target directory: %s ===\n' "$INSTALL_DIR"
    printf '=== [dry-run] Mode: %s | Image: %s | Bind: %s:%s | GPU: %s ===\n\n' \
        "$MODE" "$FULL_IMAGE" "$BIND_ADDRESS" "$PORT" "$USE_GPU"
    printf -- '--- %s/docker-compose.yml ---\n' "$INSTALL_DIR"
    render_compose
    printf '\n--- %s/.env (chmod 600; password masked in dry-run) ---\n' "$INSTALL_DIR"
    if [ -n "$PASSWORD" ]; then
        render_env "<generated-or-provided>"
    else
        render_env ""
    fi
    printf '\n--- Commands that would run ---\n'
    printf 'cd %s && docker compose pull && docker compose up -d\n' "$INSTALL_DIR"
    printf 'docker compose exec -T clio python scripts/preflight.py\n'
    exit 0
fi

# Verify Docker + Compose v2 are available.
command -v docker >/dev/null 2>&1 || die "docker is not installed. Install Docker Engine or Docker Desktop first: https://docs.docker.com/get-docker/"
docker info >/dev/null 2>&1 || die "cannot talk to the Docker daemon. Is Docker running?"
docker compose version >/dev/null 2>&1 || die "Docker Compose v2 ('docker compose') is required."

if [ -f "${INSTALL_DIR}/.env" ] && [ "$NON_INTERACTIVE" -eq 0 ] && [ -t 0 ]; then
    printf 'An existing installation was found in %s.\n' "$INSTALL_DIR"
    printf 'Overwrite docker-compose.yml and .env (data volume clio-data is untouched)? [y/N] '
    read -r ans
    case "$ans" in
        y|Y|yes|YES) ;;
        *) printf 'Cancelled. Use --upgrade to update the image without changing .env.\n'; exit 0 ;;
    esac
fi

mkdir -p "$INSTALL_DIR"

# Write .env with 0600 permissions before writing any secret.
umask 077
ENV_FILE="${INSTALL_DIR}/.env"
if [ -f "$ENV_FILE" ]; then
    cp "$ENV_FILE" "${ENV_FILE}.bak"
    chmod 600 "${ENV_FILE}.bak"
fi
render_env "$PASSWORD" > "$ENV_FILE"
chmod 600 "$ENV_FILE"

umask 022
render_compose > "${INSTALL_DIR}/docker-compose.yml"

printf 'Pulling %s and starting Clio (%s mode)...\n' "$FULL_IMAGE" "$MODE"
(cd "$INSTALL_DIR" && docker compose pull && docker compose up -d)

# Wait for /readyz.
printf 'Waiting for Clio to become ready on http://127.0.0.1:%s/readyz' "$PORT"
READY=0
for _ in $(seq 1 45); do
    if command -v curl >/dev/null 2>&1; then
        if curl -fsS --max-time 2 "http://127.0.0.1:${PORT}/readyz" >/dev/null 2>&1; then
            READY=1
            break
        fi
    else
        if (cd "$INSTALL_DIR" && docker compose exec -T clio python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8473/readyz', timeout=2)") >/dev/null 2>&1; then
            READY=1
            break
        fi
    fi
    printf '.'
    sleep 1
done
printf '\n\n'

if [ "$READY" -eq 1 ]; then
    printf 'Clio is running.\n\n'
else
    printf 'Clio started, but /readyz did not answer within 45s. Check logs with:\n'
    printf '  cd %s && docker compose logs --tail 50\n\n' "$INSTALL_DIR"
fi

# Run live posture check from inside the container.
printf '--- Security & egress check (scripts/preflight.py) ---\n'
(cd "$INSTALL_DIR" && docker compose exec -T clio python scripts/preflight.py) || true
printf '\n'

DISPLAY_HOST="localhost"
if [ "$IS_LOOPBACK" -eq 0 ]; then
    DISPLAY_HOST="<this-host>"
fi

printf 'Next steps:\n'
printf '  1. Open http://%s:%s and choose "Explore with sample documents".\n' "$DISPLAY_HOST" "$PORT"
if [ -n "$PASSWORD" ] && [ "$GENERATED_PASSWORD" -eq 1 ]; then
    printf '  2. Sign in with any username and password: %s\n' "$PASSWORD"
    printf '     (Stored in %s/.env with mode 0600; printed once here.)\n' "$INSTALL_DIR"
    printf '  3. Put a TLS reverse proxy (or Tailscale) in front before sharing outside a trusted LAN.\n'
    printf '     Guide: https://github.com/jordanboyce/clio/blob/master/docs/DEPLOYMENT.md\n'
elif [ "$MODE" = "secure" ]; then
    printf '  2. Secure profile is active (CLIO_PROFILE=secure, OFFLINE_MODE=1, read-only container).\n'
    printf '     Connect a local/on-prem model or place behind your TLS proxy + IdP.\n'
    printf '     Guide: https://github.com/jordanboyce/clio/blob/master/docs/SECURE_PROFILE.md\n'
else
    printf '  2. Connect Claude Code (optional):\n'
    printf '     claude mcp add --transport http clio http://localhost:%s/mcp\n' "$PORT"
fi
printf '\nManage:\n'
printf '  Logs:    cd %s && docker compose logs -f\n' "$INSTALL_DIR"
printf '  Stop:    cd %s && docker compose down\n' "$INSTALL_DIR"
printf '  Upgrade: bash %s --dir %s --upgrade\n' "$0" "$INSTALL_DIR"
