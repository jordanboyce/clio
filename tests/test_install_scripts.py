"""Verify scripts/install.sh and scripts/install.ps1 dry-run and hardening defaults."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
INSTALL_SH = ROOT / "scripts" / "install.sh"
INSTALL_PS1 = ROOT / "scripts" / "install.ps1"


def _find_bash():
    candidates = [r"C:\Program Files\Git\bin\bash.exe", "bash"] if os.name == "nt" else ["bash"]
    for candidate in candidates:
        path = candidate if os.path.isfile(candidate) else shutil.which(candidate)
        if not path:
            continue
        if os.name == "nt" and path.lower().endswith(r"\system32\bash.exe"):
            continue
        probe = subprocess.run([path, "-c", "true"], capture_output=True)
        if probe.returncode == 0:
            return path
    return None


def _find_powershell():
    for candidate in ("pwsh", "powershell"):
        path = shutil.which(candidate)
        if path:
            return path
    return None


def test_install_scripts_exist_and_have_hardened_defaults():
    sh_bytes = INSTALL_SH.read_bytes()
    assert b"\r\n" not in sh_bytes, "scripts/install.sh must use LF line endings"
    sh_text = sh_bytes.decode("utf-8")
    ps_text = INSTALL_PS1.read_text(encoding="utf-8")
    for text in (sh_text, ps_text):
        assert "ghcr.io/jordanboyce/clio" in text
        assert "no-new-privileges:true" in text
        assert "cap_drop:" in text
        assert "pids_limit: 512" in text
        assert "read_only: true" in text
        assert "scripts/preflight.py" in text


def test_install_sh_syntax_and_dry_run():
    bash = _find_bash()
    if not bash:
        pytest.skip("bash not available on this runner")

    # Syntax check
    check = subprocess.run([bash, "-n", str(INSTALL_SH)], capture_output=True, text=True)
    assert check.returncode == 0, check.stderr

    # Solo dry-run
    solo = subprocess.run(
        [bash, str(INSTALL_SH), "--dry-run", "--no-gpu"],
        capture_output=True, text=True,
    )
    assert solo.returncode == 0, solo.stderr
    assert "BIND_ADDRESS=127.0.0.1" in solo.stdout
    assert "CLIO_IMAGE=ghcr.io/jordanboyce/clio:slim" in solo.stdout
    assert "CLIO_PROFILE=standard" in solo.stdout

    # Secure dry-run
    secure = subprocess.run(
        [bash, str(INSTALL_SH), "--mode", "secure", "--bind", "0.0.0.0",
         "--image", "latest", "--allowed-hosts", "clio.internal", "--dry-run", "--no-gpu"],
        capture_output=True, text=True,
    )
    assert secure.returncode == 0, secure.stderr
    assert "CLIO_PROFILE=secure" in secure.stdout
    assert "OFFLINE_MODE=1" in secure.stdout
    assert 'user: "10001:10001"' in secure.stdout
    assert "read_only: true" in secure.stdout
    assert "AUTH_PASSWORD=<generated-or-provided>" in secure.stdout
    assert "ALLOWED_HOSTS=clio.internal" in secure.stdout

    # Rejects short password
    bad_pw = subprocess.run(
        [bash, str(INSTALL_SH), "--mode", "team", "--password", "short", "--dry-run"],
        capture_output=True, text=True,
    )
    assert bad_pw.returncode != 0
    assert "12 characters" in bad_pw.stderr


def test_install_ps1_dry_run():
    ps = _find_powershell()
    if not ps:
        pytest.skip("PowerShell not available on this runner")

    solo = subprocess.run(
        [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(INSTALL_PS1),
         "-DryRun", "-NoGpu"],
        capture_output=True, text=True,
    )
    assert solo.returncode == 0, solo.stderr
    assert "BIND_ADDRESS=127.0.0.1" in solo.stdout
    assert "CLIO_IMAGE=ghcr.io/jordanboyce/clio:slim" in solo.stdout
    assert "CLIO_PROFILE=standard" in solo.stdout

    secure = subprocess.run(
        [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(INSTALL_PS1),
         "-Mode", "secure", "-Bind", "0.0.0.0", "-Image", "latest",
         "-AllowedHosts", "clio.internal", "-DryRun", "-NoGpu"],
        capture_output=True, text=True,
    )
    assert secure.returncode == 0, secure.stderr
    assert "CLIO_PROFILE=secure" in secure.stdout
    assert "OFFLINE_MODE=1" in secure.stdout
    assert 'user: "10001:10001"' in secure.stdout
    assert "read_only: true" in secure.stdout
    assert "AUTH_PASSWORD=<generated-or-provided>" in secure.stdout
    assert "ALLOWED_HOSTS=clio.internal" in secure.stdout

    bad_pw = subprocess.run(
        [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(INSTALL_PS1),
         "-Mode", "team", "-Password", "short", "-DryRun"],
        capture_output=True, text=True,
    )
    assert bad_pw.returncode != 0
    assert "12 characters" in (bad_pw.stderr + bad_pw.stdout)
