# OpenSSF & Federal Supply-Chain Compliance Guide

Clio aligns its source repository, CI/CD pipelines, and container images with
the **Open Source Security Foundation (OpenSSF)** standards commonly audited by
national laboratories (including DOE / INL), federal agencies, and regulated
enterprise intake teams:

- **OpenSSF Scorecard** (automated supply-chain & repository health checks)
- **OpenSSF OSPS Baseline v2026** (Open Source Project Security Baseline)
- **OpenSSF Security Insights v2.2.0** ([`.github/security-insights.yml`](../.github/security-insights.yml))
- **SLSA Build Level 3** (isolated, non-falsifiable GitHub-hosted build provenance)
- **Sigstore Cosign v3** (keyless OIDC image & release-bundle signing)
- **SPDX + CycloneDX SBOMs & OpenVEX v0.2.0** ([`.openvex.json`](../.openvex.json))
- **NIST SP 800-218 (SSDF)** & **EO 14028** software supply-chain controls

For enclave boundary, egress, and NIST SP 800-53 controls, see
[docs/ASSESSMENT.md](ASSESSMENT.md).

---

## 1. Quick Verification for Container Intake Auditors

Run a complete cryptographic and supply-chain audit on any published Clio image
before mirroring it into an internal registry or carrying it across an air gap:

```bash
# 1. Resolve immutable digest, verify Cosign signature, verify GitHub SLSA L3 +
#    CycloneDX SBOM attestations, extract SPDX SBOM + SLSA provenance, and run
#    a VEX-aware Trivy scan:
bash scripts/verify_image.sh ghcr.io/jordanboyce/clio:latest --out ./audit-artifacts --scan
```

Or verify each control independently:

```bash
IMAGE="ghcr.io/jordanboyce/clio:latest"
DIGEST="$(docker buildx imagetools inspect "$IMAGE" | awk '/Digest:/ {print $2; exit}')"
PINNED="ghcr.io/jordanboyce/clio@${DIGEST}"

# Keyless Sigstore Cosign signature (Fulcio + Rekor)
cosign verify \
  --certificate-oidc-issuer "https://token.actions.githubusercontent.com" \
  --certificate-identity-regexp '^https://github\.com/jordanboyce/clio/\.github/workflows/docker-publish\.yml@refs/(tags/v.*|heads/master)$' \
  "$PINNED"

# SLSA Build Level 3 provenance attestation
gh attestation verify "oci://${PINNED}" \
  --repo jordanboyce/clio \
  --predicate-type "https://slsa.dev/provenance/v1"

# CycloneDX SBOM attestation
gh attestation verify "oci://${PINNED}" \
  --repo jordanboyce/clio \
  --predicate-type "https://cyclonedx.org/bom"

# Extract OCI-attached SPDX SBOM (includes bundled frontend build stage)
docker buildx imagetools inspect "$PINNED" --format '{{json .SBOM}}' > clio-sbom.spdx.json

# Run VEX-aware container vulnerability scan
trivy image --vex .openvex.json "$PINNED"
```

### Verifying Signed GitHub Releases

Every tagged release (`v*`) publishes `clio-<tag>-image-digests.txt`,
`clio-<tag>-sboms.tar.gz` (SPDX + CycloneDX + OpenVEX),
`clio-<tag>-checksums.sha256`, and its Cosign v3 Sigstore bundle
`clio-<tag>-checksums.sha256.sigstore.json` plus GitHub SLSA provenance:

```bash
cosign verify-blob \
  --bundle clio-v1.33.1-checksums.sha256.sigstore.json \
  --certificate-oidc-issuer "https://token.actions.githubusercontent.com" \
  --certificate-identity-regexp '^https://github\.com/jordanboyce/clio/\.github/workflows/docker-publish\.yml@refs/tags/v.*$' \
  clio-v1.33.1-checksums.sha256

sha256sum -c clio-v1.33.1-checksums.sha256
```

---

## 2. OpenSSF Scorecard Control Matrix

Automated Scorecard runs continuously via
[`.github/workflows/scorecard.yml`](../.github/workflows/scorecard.yml), uploads
SARIF to GitHub Code Scanning, and publishes public results to
`https://api.securityscorecards.dev/projects/github.com/jordanboyce/clio`.

| OpenSSF Scorecard Check | Clio Implementation | Evidence / Path |
|---|---|---|
| **Binary-Artifacts** | Zero compiled executables or opaque binaries in Git history/tree. | Enforced in source + `tests/test_openssf_compliance.py` |
| **Branch-Protection** | Active GitHub repository ruleset on `master` preventing deletion, force-pushes, and non-linear history. | GitHub Ruleset `master` |
| **CI-Tests** | Backend (SQLite + PostgreSQL), Frontend (lint/unit/build), Playwright E2E, and Deterministic Gold-Gate suites run on push/PR and gate image publishing. | [`.github/workflows/tests.yml`](../.github/workflows/tests.yml) |
| **CII-Best-Practices** | OpenSSF OSPS Baseline & Best Practices criteria documented and machine-readable via Security Insights v2.2.0. | [`.github/security-insights.yml`](../.github/security-insights.yml) |
| **Dangerous-Workflow** | No untrusted code checkout in `pull_request_target`; no script injection from untrusted PR fields; `persist-credentials: false` on security workflows. | All `.github/workflows/*.yml` |
| **Dependency-Update-Tool** | Dependabot configured for both `github-actions` SHA updates and pinned `docker` base digests. | [`.github/dependabot.yml`](../.github/dependabot.yml) |
| **Fuzzing** | Google ClusterFuzzLite + Atheris fuzzing of untrusted-input security parsers (`safe_names`, `access_tiers`, `prompt_injection_detector`, `epistemic`). | [`.clusterfuzzlite/`](../.clusterfuzzlite/), [`fuzz/fuzz_security_parsers.py`](../fuzz/fuzz_security_parsers.py), [`.github/workflows/cflite.yml`](../.github/workflows/cflite.yml) |
| **License** | OSI-approved MIT License in repository root and OCI image label. | [`LICENSE`](../LICENSE), [`Dockerfile`](../Dockerfile) |
| **Maintained** | Active commits, automated weekly security scans, and continuous releases. | Git history & GitHub Releases |
| **Packaging** | Automated CI build, hardened offline smoke test, signing, and publishing to GHCR (`ghcr.io/jordanboyce/clio`). | [`.github/workflows/docker-publish.yml`](../.github/workflows/docker-publish.yml) |
| **Pinned-Dependencies** | Every GitHub Action pinned to a 40-char commit SHA; every `Dockerfile`, `.clusterfuzzlite/Dockerfile`, and CI service `FROM`/image pinned to an immutable `@sha256:` digest; Python lockfiles (`constraints*.txt`), `npm ci` (`package-lock.json`), and `pip-audit` pinned. | [`Dockerfile`](../Dockerfile), `.github/workflows/*.yml`, `constraints*.txt`, `tests/test_openssf_compliance.py` |
| **SAST** | GitHub CodeQL (`security-extended`) for Python and JavaScript/TypeScript on push, PR, and weekly schedule; Trivy container SARIF on release. | [`.github/workflows/codeql.yml`](../.github/workflows/codeql.yml), [`.github/workflows/docker-publish.yml`](../.github/workflows/docker-publish.yml) |
| **Security-Policy** | Coordinated Vulnerability Disclosure policy with GitHub Private Vulnerability Reporting and response timelines. | [`SECURITY.md`](../SECURITY.md) |
| **Signed-Releases** | Keyless Sigstore Cosign v3 signatures on every GHCR image digest and GitHub Release checksum bundle + SLSA Build L3 attestations. | [`.github/workflows/docker-publish.yml`](../.github/workflows/docker-publish.yml) |
| **Token-Permissions** | Top-level `permissions: contents: read` (or `{}`) in every workflow; write scopes granted strictly per job. | All `.github/workflows/*.yml`, `tests/test_openssf_compliance.py` |
| **Vulnerabilities** | Scheduled & push-triggered `pip-audit` + `npm audit`, release Trivy container scan, and machine-readable OpenVEX justifications. | [`.github/workflows/dependency-audit.yml`](../.github/workflows/dependency-audit.yml), [`.openvex.json`](../.openvex.json) |
| **Code-Review / Contributors** | *Single-maintainer governance model*: Clio is maintained by a single author (`CONTRIBUTING.md`, `close-external-prs.yml`). Scorecard structurally scores single-maintainer projects lower on these two multi-org metrics; compensating controls are enforced CI gates, SAST, fuzzing, and deterministic gold benchmarks. | [`CONTRIBUTING.md`](../CONTRIBUTING.md) |

---

## 3. OpenSSF OSPS Baseline v2026 & SLSA Mapping

| Control Family | Baseline / SLSA Requirement | Clio Control |
|---|---|---|
| **Access Control (`OSPS-AC`)** | Least-privilege CI tokens, secret scanning + push protection, branch rulesets. | Top-level read-only `GITHUB_TOKEN`, GitHub Secret Scanning & Push Protection enabled, active `master` ruleset. |
| **Build & Release (`OSPS-BR`, SLSA L3)** | Isolated hosted builds, non-falsifiable provenance, immutable digests, signed releases, SBOMs. | GitHub-hosted BuildKit builds (`provenance: mode=max`, `sbom: true`), `actions/attest-build-provenance`, `actions/attest-sbom`, Syft CycloneDX SBOM, Cosign v3 keyless signing, signed GitHub Releases. |
| **Documentation (`OSPS-DO`)** | Machine-readable security metadata, CVD policy, architecture & verification guides. | [`.github/security-insights.yml`](../.github/security-insights.yml), [`SECURITY.md`](../SECURITY.md), [`docs/ASSESSMENT.md`](ASSESSMENT.md), `docs/OPENSSF.md`. |
| **Governance & Legal (`OSPS-GV`, `OSPS-LE`)** | Clear maintainer identity, contribution policy, SPDX license. | `LICENSE` (MIT), `CONTRIBUTING.md`, OCI license & source labels. |
| **Quality (`OSPS-QA`)** | Automated regression, E2E, SAST, fuzzing, and supply-chain invariant tests. | `tests.yml` (3,700+ unit tests + Postgres parity + Playwright E2E + gold gate), `codeql.yml`, `cflite.yml`, `tests/test_openssf_compliance.py`. |
| **Vulnerability Management (`OSPS-VM`)** | Private reporting channel, automated SCA/container scanning, transparent VEX. | GitHub Private Vulnerability Reporting, `dependency-audit.yml`, Trivy + [`.openvex.json`](../.openvex.json). |

---

## 4. Container Hardening & Runtime Verification

Every published image is smoke-tested in CI (`scripts/smoke_image.sh`) under the
exact hardened constraints documented in [`docker-compose.hardened.yml`](../docker-compose.hardened.yml):

- Unprivileged UID/GID (`10001:10001`, `clio:clio`); even when started with
  default compose for runtime CA bundle injection, `docker/entrypoint.sh` drops
  all capabilities and transitions via `setpriv --reuid=10001 --regid=10001 --clear-groups --inh-caps=-all --bounding-set=-all --no-new-privs`.
- Read-only root filesystem (`--read-only`) with bounded `/tmp` tmpfs and single
  writable data volume (`/app/data`).
- All Linux capabilities dropped (`--cap-drop ALL`) and `--security-opt no-new-privileges:true`.
- Process limit enforced (`--pids-limit 512`) and zero outbound network (`--network none`) verified in smoke tests.
- Multi-stage build separates Node/C/C++ build toolchains from the runtime image
  while scanning the frontend build stage into the BuildKit SPDX SBOM
  (`ARG BUILDKIT_SBOM_SCAN_STAGE=true`).
