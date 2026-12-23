#!/usr/bin/env bash
# Build a self-contained, verifiable offline air-gap transfer bundle for Clio (Pillar 5).
#
# Run on a connected staging machine:
#   ./scripts/build_airgap_bundle.sh [output_dir]
#
# Produces inside <output_dir>:
#   - clio-airgap-image.tar.gz   (Docker image built with OFFLINE_BUNDLE=1)
#   - docker-compose.airgap.yml  (Zero-egress internal-network compose file)
#   - sbom.cdx.json              (CycloneDX 1.5 SBOM of Python + npm components)
#   - scripts/saphire_bridge/    (Desktop clio:// protocol handler & Windows registry script)
#   - SHA256SUMS                 (Cryptographic verification manifest for enclave transfer)
#
# Set SKIP_DOCKER=1 to generate only the SBOM, compose, bridge assets, and manifest
# without invoking docker build/save.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT_DIR="${1:-${REPO_ROOT}/dist/airgap}"
IMAGE_TAG="${CLIO_IMAGE:-clio:airgap}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

mkdir -p "${OUT_DIR}"

echo "[1/4] Generating CycloneDX 1.5 SBOM..."
"${PYTHON_BIN}" "${REPO_ROOT}/scripts/generate_sbom.py" \
  --repo-root "${REPO_ROOT}" \
  --output "${OUT_DIR}/sbom.cdx.json"

echo "[2/4] Copying air-gap compose file and SAPHIRE desktop bridge..."
cp "${REPO_ROOT}/docker-compose.airgap.yml" "${OUT_DIR}/docker-compose.airgap.yml"
if [[ -d "${REPO_ROOT}/scripts/saphire_bridge" ]]; then
  rm -rf "${OUT_DIR}/saphire_bridge"
  cp -r "${REPO_ROOT}/scripts/saphire_bridge" "${OUT_DIR}/saphire_bridge"
  find "${OUT_DIR}/saphire_bridge" -name '__pycache__' -type d -exec rm -rf {} +
fi

if [[ "${SKIP_DOCKER:-0}" != "1" ]]; then
  echo "[3/4] Building offline Docker image (${IMAGE_TAG}) with OFFLINE_BUNDLE=1..."
  docker build \
    --build-arg OFFLINE_BUNDLE=1 \
    --build-arg BAKE_EMBEDDING=1 \
    -t "${IMAGE_TAG}" \
    "${REPO_ROOT}"
  echo "      Exporting image tarball..."
  docker save "${IMAGE_TAG}" | gzip -9 > "${OUT_DIR}/clio-airgap-image.tar.gz"
else
  echo "[3/4] SKIP_DOCKER=1 — skipping docker build/save."
fi

echo "[4/4] Writing SHA256SUMS manifest..."
(
  cd "${OUT_DIR}"
  find . -maxdepth 3 -type f ! -name 'SHA256SUMS' | sort | xargs sha256sum > SHA256SUMS
)

echo "Air-gap bundle ready in: ${OUT_DIR}"
cat "${OUT_DIR}/SHA256SUMS"
