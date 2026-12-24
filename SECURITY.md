# Security

## Reporting a vulnerability

Please do not report security problems in a public issue.

Use GitHub's private vulnerability reporting:
[github.com/jordanboyce/clio/security/advisories/new](https://github.com/jordanboyce/clio/security/advisories/new).
The report is visible only to the maintainer until a fix is published.

Include what you can of the following:

- The version (About dialog, `GET /health`, or the image tag) and how it is
  deployed (`docker compose`, prebuilt image, Python, PaaS, offline bundle).
- The configuration that matters: `AUTH_PASSWORD` set or not, bind address,
  `IDENTITY_PROVIDER`, `PRIVATE_COLLECTIONS`, whether MCP tokens are in use.
- Steps to reproduce, and what an attacker gains.

### Coordinated Vulnerability Disclosure (CVD) timelines

- **Acknowledgement:** within 7 calendar days (target: 72 hours for critical issues).
- **Triage & remediation:** confirmed vulnerabilities are patched on `master` and
  published in a new signed container image release and GitHub Release.
- **Advisory publication:** a GitHub Security Advisory (with CVE where applicable)
  is published once the fix is available. Credit is given in the advisory and
  release notes unless you prefer to remain anonymous.

## Supported versions

Fixes go to the current `master` branch and the newest tagged release (`latest`
and versioned image tags). There are no backported long-term support branches.

## Supply-chain security & OpenSSF alignment

Clio aligns with **OpenSSF Scorecard**, **OpenSSF OSPS Baseline v2026**,
**OpenSSF Security Insights v2.2.0**
([`.github/security-insights.yml`](.github/security-insights.yml)),
**SLSA Build Level 3**, **Sigstore Cosign**, **SPDX + CycloneDX SBOMs**, and
**OpenVEX** ([`.openvex.json`](.openvex.json)).

- Verify published container images (Cosign signature, SLSA Build L3 provenance,
  CycloneDX & SPDX SBOMs, and VEX-aware Trivy scan) with:
  ```bash
  bash scripts/verify_image.sh ghcr.io/jordanboyce/clio:latest --out ./audit-artifacts
  ```
- Full control mappings and auditor commands live in
  [docs/OPENSSF.md](docs/OPENSSF.md) and [docs/ASSESSMENT.md](docs/ASSESSMENT.md).
- Known upstream advisories evaluated as non-exploitable in Clio's runtime are
  documented transparently in [`.openvex.json`](.openvex.json).

## Deploying safely

Clio has no accounts of its own. The default install binds to loopback with no
password; set `AUTH_PASSWORD` before anyone else can reach it, put TLS in
front, and read the security section of the README and these guides:

- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) covers shared deployments, the
  reverse-proxy setup, content governance and the hardened container.
- [docs/SECURE_PROFILE.md](docs/SECURE_PROFILE.md) covers `CLIO_PROFILE=secure`
  and the preflight check that reports every place data can go.
- [docs/IDENTITY.md](docs/IDENTITY.md) covers single sign-on and per-person
  collections.
- [docs/SECURITY_AUTHORED_TEXT.md](docs/SECURITY_AUTHORED_TEXT.md) covers how
  text written by people is kept apart from instructions to a model.

## Secrets in this repository

There are none. GitHub Secret Scanning and Push Protection are enabled, the
example environment files contain placeholders only, and the full git history
was audited for credentials with no findings. Never commit a real `.env`; it is
ignored by `.gitignore`.
