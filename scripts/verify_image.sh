#!/usr/bin/env bash
# Verify a published Clio container image before importing it into an internal
# registry or carrying it across an air gap:
#   1. Resolves the immutable sha256 digest
#   2. Verifies the keyless Sigstore Cosign signature against github.com/jordanboyce/clio
#   3. Extracts the OCI-attached SPDX SBOM and SLSA build provenance JSON
#
# Usage:
#   bash scripts/verify_image.sh                                  # verifies :latest
#   bash scripts/verify_image.sh ghcr.io/jordanboyce/clio:1.28.0-slim --out ./audit-artifacts
#
# Requires: docker (with buildx) and cosign (https://docs.sigstore.dev/cosign/system_config/installation/).

set -euo pipefail

IMAGE="ghcr.io/jordanboyce/clio:latest"
OUT_DIR=""
OIDC_ISSUER="https://token.actions.githubusercontent.com"
CERT_IDENTITY_REGEXP='^https://github\.com/jordanboyce/clio/\.github/workflows/docker-publish\.yml@refs/(tags/v.*|heads/master)$'

usage() {
    cat <<'EOF'
Verify Clio image signature (Cosign) and extract OCI SPDX SBOM + SLSA provenance.

Usage:
  verify_image.sh [IMAGE] [--out DIR]

Examples:
  bash scripts/verify_image.sh ghcr.io/jordanboyce/clio:latest
  bash scripts/verify_image.sh ghcr.io/jordanboyce/clio:1.28.0-slim --out ./supply-chain
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --out) [ $# -ge 2 ] || { echo "error: --out requires a directory" >&2; exit 2; }; OUT_DIR="$2"; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        -*) echo "error: unknown option $1" >&2; exit 2 ;;
        *) IMAGE="$1"; shift ;;
    esac
done

command -v docker >/dev/null 2>&1 || { echo "error: docker is required" >&2; exit 1; }
command -v cosign >/dev/null 2>&1 || { echo "error: cosign is required to verify signatures" >&2; exit 1; }

printf '1. Resolving immutable digest for %s ...\n' "$IMAGE"
RAW_INSPECT="$(docker buildx imagetools inspect "$IMAGE" --raw)"
DIGEST="$(docker buildx imagetools inspect "$IMAGE" | awk '/Digest:/ {print $2; exit}')"
[ -n "$DIGEST" ] || { echo "error: could not resolve image digest" >&2; exit 1; }

REPO="${IMAGE%%@*}"
REPO="${REPO%:*}"
PINNED="${REPO}@${DIGEST}"
printf '   Pinned reference: %s\n\n' "$PINNED"

printf '2. Verifying Sigstore Cosign signature ...\n'
cosign verify \
    --certificate-oidc-issuer "$OIDC_ISSUER" \
    --certificate-identity-regexp "$CERT_IDENTITY_REGEXP" \
    "$PINNED" >/dev/null
printf '   PASS  Signature verified against github.com/jordanboyce/clio\n\n'

if [ -n "$OUT_DIR" ]; then
    mkdir -p "$OUT_DIR"
    printf '3. Extracting OCI SPDX SBOM & SLSA provenance into %s ...\n' "$OUT_DIR"
    docker buildx imagetools inspect "$PINNED" --format '{{json .SBOM}}' > "${OUT_DIR}/clio-sbom.spdx.json"
    docker buildx imagetools inspect "$PINNED" --format '{{json .Provenance}}' > "${OUT_DIR}/clio-provenance.slsa.json"
    printf '%s\n' "$PINNED" > "${OUT_DIR}/pinned-image.txt"
    printf '   Wrote %s/clio-sbom.spdx.json\n' "$OUT_DIR"
    printf '   Wrote %s/clio-provenance.slsa.json\n' "$OUT_DIR"
    printf '   Wrote %s/pinned-image.txt\n' "$OUT_DIR"
else
    printf '3. Checking attached OCI SPDX SBOM & SLSA provenance ...\n'
    SBOM_BYTES="$(docker buildx imagetools inspect "$PINNED" --format '{{json .SBOM}}' | wc -c)"
    PROV_BYTES="$(docker buildx imagetools inspect "$PINNED" --format '{{json .Provenance}}' | wc -c)"
    printf '   PASS  OCI SPDX SBOM (%s bytes) and SLSA provenance (%s bytes) attached\n' "$SBOM_BYTES" "$PROV_BYTES"
    printf '   Tip: re-run with --out ./supply-chain to save both JSON files for your ISSO.\n'
fi

printf '\nPin this exact digest in .env or docker-compose.onprem.yml:\n  CLIO_IMAGE=%s\n' "$PINNED"
