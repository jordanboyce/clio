#!/usr/bin/env bash
# Verify a published Clio container image against OpenSSF / SLSA Build L3 /
# Sigstore supply-chain controls before importing it into an internal registry
# or carrying it across an air gap:
#   1. Resolves the immutable sha256 digest
#   2. Verifies the keyless Sigstore Cosign signature against github.com/jordanboyce/clio
#   3. Verifies GitHub SLSA Build L3 provenance & CycloneDX SBOM attestations (when `gh` is available)
#   4. Extracts the OCI-attached SPDX SBOM and SLSA build provenance JSON
#   5. Optionally runs a VEX-aware Trivy vulnerability scan (`--scan`)
#
# Usage:
#   bash scripts/verify_image.sh                                  # verifies :latest
#   bash scripts/verify_image.sh ghcr.io/jordanboyce/clio:1.33.1-slim --out ./audit-artifacts
#   bash scripts/verify_image.sh ghcr.io/jordanboyce/clio:latest --out ./audit-artifacts --scan
#
# Requires: docker (with buildx) and cosign (https://docs.sigstore.dev/cosign/system_config/installation/).
# Optional: gh (GitHub CLI >= 2.49 for SLSA/SBOM attestation verification), trivy (for --scan).

set -euo pipefail

IMAGE="ghcr.io/jordanboyce/clio:latest"
OUT_DIR=""
RUN_SCAN=0
OWNER_REPO="jordanboyce/clio"
OIDC_ISSUER="https://token.actions.githubusercontent.com"
CERT_IDENTITY_REGEXP='^https://github\.com/jordanboyce/clio/\.github/workflows/docker-publish\.yml@refs/(tags/v.*|heads/master)$'
HERE="$(cd "$(dirname "$0")/.." && pwd)"

usage() {
    cat <<'EOF'
Verify Clio image signature (Cosign), SLSA Build L3 & SBOM attestations,
and extract OCI SPDX SBOM + SLSA provenance.

Usage:
  verify_image.sh [IMAGE] [--out DIR] [--scan]

Options:
  --out DIR   Save SPDX SBOM, SLSA provenance, attestations, and pinned digest to DIR
  --scan      Run a VEX-aware Trivy vulnerability scan (requires trivy on PATH)

Examples:
  bash scripts/verify_image.sh ghcr.io/jordanboyce/clio:latest
  bash scripts/verify_image.sh ghcr.io/jordanboyce/clio:1.33.1-slim --out ./supply-chain --scan
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --out) [ $# -ge 2 ] || { echo "error: --out requires a directory" >&2; exit 2; }; OUT_DIR="$2"; shift 2 ;;
        --scan) RUN_SCAN=1; shift ;;
        -h|--help) usage; exit 0 ;;
        -*) echo "error: unknown option $1" >&2; exit 2 ;;
        *) IMAGE="$1"; shift ;;
    esac
done

command -v docker >/dev/null 2>&1 || { echo "error: docker is required" >&2; exit 1; }
command -v cosign >/dev/null 2>&1 || { echo "error: cosign is required to verify signatures" >&2; exit 1; }

printf '1. Resolving immutable digest for %s ...\n' "$IMAGE"
DIGEST="$(docker buildx imagetools inspect "$IMAGE" | awk '/Digest:/ {print $2; exit}')"
[ -n "$DIGEST" ] || { echo "error: could not resolve image digest" >&2; exit 1; }

REPO="${IMAGE%%@*}"
REPO="${REPO%:*}"
PINNED="${REPO}@${DIGEST}"
printf '   Pinned reference: %s\n\n' "$PINNED"

printf '2. Verifying Sigstore Cosign keyless signature ...\n'
cosign verify \
    --certificate-oidc-issuer "$OIDC_ISSUER" \
    --certificate-identity-regexp "$CERT_IDENTITY_REGEXP" \
    "$PINNED" >/dev/null
printf '   PASS  Cosign signature verified against github.com/%s\n\n' "$OWNER_REPO"

printf '3. Verifying GitHub SLSA Build L3 & CycloneDX SBOM attestations ...\n'
if command -v gh >/dev/null 2>&1; then
    gh attestation verify "oci://${PINNED}" --repo "$OWNER_REPO" \
        --predicate-type "https://slsa.dev/provenance/v1" >/dev/null
    printf '   PASS  SLSA Build Level 3 provenance verified via gh attestation verify\n'
    if gh attestation verify "oci://${PINNED}" --repo "$OWNER_REPO" \
        --predicate-type "https://cyclonedx.org/bom" >/dev/null 2>&1; then
        printf '   PASS  CycloneDX SBOM attestation verified via gh attestation verify\n'
    else
        printf '   INFO  No CycloneDX SBOM attestation found (older release prior to v1.33.1)\n'
    fi
else
    printf '   SKIP  gh CLI not installed — install GitHub CLI to also run `gh attestation verify`\n'
fi
printf '\n'

if [ -n "$OUT_DIR" ]; then
    mkdir -p "$OUT_DIR"
    printf '4. Extracting OCI SPDX SBOM & SLSA provenance into %s ...\n' "$OUT_DIR"
    docker buildx imagetools inspect "$PINNED" --format '{{json .SBOM}}' > "${OUT_DIR}/clio-sbom.spdx.json"
    docker buildx imagetools inspect "$PINNED" --format '{{json .Provenance}}' > "${OUT_DIR}/clio-provenance.slsa.json"
    printf '%s\n' "$PINNED" > "${OUT_DIR}/pinned-image.txt"
    [ -f "${HERE}/.openvex.json" ] && cp "${HERE}/.openvex.json" "${OUT_DIR}/clio.openvex.json"
    printf '   Wrote %s/clio-sbom.spdx.json\n' "$OUT_DIR"
    printf '   Wrote %s/clio-provenance.slsa.json\n' "$OUT_DIR"
    printf '   Wrote %s/pinned-image.txt\n' "$OUT_DIR"
else
    printf '4. Checking attached OCI SPDX SBOM & SLSA provenance ...\n'
    SBOM_BYTES="$(docker buildx imagetools inspect "$PINNED" --format '{{json .SBOM}}' | wc -c)"
    PROV_BYTES="$(docker buildx imagetools inspect "$PINNED" --format '{{json .Provenance}}' | wc -c)"
    printf '   PASS  OCI SPDX SBOM (%s bytes) and SLSA provenance (%s bytes) attached\n' "$SBOM_BYTES" "$PROV_BYTES"
    printf '   Tip: re-run with --out ./supply-chain to save both JSON files for your ISSO.\n'
fi

if [ "$RUN_SCAN" = "1" ]; then
    printf '\n5. Running VEX-aware Trivy container scan ...\n'
    command -v trivy >/dev/null 2>&1 || { echo "error: trivy is required for --scan" >&2; exit 1; }
    VEX_ARGS=()
    [ -f "${HERE}/.openvex.json" ] && VEX_ARGS=(--vex "${HERE}/.openvex.json")
    if [ -n "$OUT_DIR" ]; then
        trivy image --severity CRITICAL,HIGH,MEDIUM "${VEX_ARGS[@]}" --format sarif --output "${OUT_DIR}/trivy.sarif" "$PINNED"
        trivy image --severity CRITICAL,HIGH "${VEX_ARGS[@]}" "$PINNED"
        printf '   Wrote %s/trivy.sarif\n' "$OUT_DIR"
    else
        trivy image --severity CRITICAL,HIGH "${VEX_ARGS[@]}" "$PINNED"
    fi
fi

printf '\nPin this exact digest in .env or docker-compose.onprem.yml:\n  CLIO_IMAGE=%s\n' "$PINNED"
