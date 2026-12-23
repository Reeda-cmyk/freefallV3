"""The Windows one-line installer (install.ps1 served by the website).

On Windows the real script runs in Windows PowerShell against a fake release
folder (file:// URL), with Start-Process replaced, so no installer runs and
nothing opens. A bad or missing hash must stop before it. Elsewhere only the
text is checked. No network."""

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CANDIDATES = [ROOT / "scripts" / "public" / "site" / "install.ps1", ROOT / "docs" / "install.ps1"]
SCRIPT = next((p for p in CANDIDATES if p.exists()), None)
if SCRIPT is None:
    pytest.skip("install.ps1 not present", allow_module_level=True)
TEXT = SCRIPT.read_text(encoding="utf-8")
MSI = "Freefall-windows-x64.msi"


def test_the_checksum_comes_before_the_installer():
    assert TEXT.index("Get-FileHash") < TEXT.index("checksum mismatch") < TEXT.index('"msiexec.exe"')
    # Quiet switches would skip the license page the user accepts.
    assert "/qn" not in TEXT and "/quiet" not in TEXT and "/passive" not in TEXT


def test_https_only_and_no_code_from_the_network():
    assert '--proto "=https,file" --proto-redir "=https"' in TEXT and "http://" not in TEXT
    code = "\n".join(ln for ln in TEXT.splitlines() if not ln.lstrip().startswith("#"))
    for word in ("iex", "Invoke-Expression", "ExecutionPolicy", "Unblock-File", "Add-MpPreference", "RunAs"):
        assert not re.search(rf"\b{word}\b", code), word


def test_a_download_cut_short_runs_nothing_and_a_failure_keeps_the_window():
    lines = [ln for ln in TEXT.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    assert lines[0] == "function Install-Freefall {" and lines[-1] == "Install-Freefall" and lines[-2] == "}"
    assert not any(ln.strip().startswith("exit") for ln in lines)
    assert TEXT.isascii(), "Windows PowerShell 5.1 reads a file without a BOM as the local code page"


def run(tmp_path, sums, *, code=0, drop=(), **env):
    release, temp = tmp_path / "release", tmp_path / "temp"
    release.mkdir()
    temp.mkdir()
    (release / MSI).write_bytes(b"not a real installer")
    digest = hashlib.sha256(b"not a real installer").hexdigest()
    (release / "SHA256SUMS").write_text(sums.format(good=digest), encoding="ascii")
    for name in drop:
        (release / name).unlink()
    log = tmp_path / "started.txt"
    fake = (
        "function Start-Process { param($FilePath, $ArgumentList, [switch] $Wait, [switch] $PassThru) "
        f"Add-Content -LiteralPath '{log}' -Value \"$FilePath $ArgumentList\"; "
        f"if ($PassThru) {{ [pscustomobject] @{{ ExitCode = {code} }} }} }}; "
        f"Get-Content -Raw -LiteralPath '{SCRIPT}' | Invoke-Expression"
    )
    # PowerShell 7 (the CI shell) leaves its own module folders in PSModulePath,
    # and Windows PowerShell started through Python then loads the wrong ones.
    base = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    done = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", fake],
        capture_output=True,
        text=True,
        timeout=120,
        env={
            **base,
            "FREEFALL_RELEASE_URL": release.as_uri(),
            "FREEFALL_NO_OPEN": "1",
            "TEMP": str(temp),
            "TMP": str(temp),
            **env,
        },
    )
    assert list(temp.glob("freefall-install-*")) == [], "the download is removed either way"
    started = log.read_text().splitlines() if log.exists() else []
    return done.returncode, done.stdout + done.stderr, started


windows = pytest.mark.skipif(sys.platform != "win32", reason="runs Windows PowerShell")


@windows
def test_a_good_checksum_runs_the_installer(tmp_path):
    code, out, started = run(tmp_path, f"{'0' * 64}  other.zip\n{{good}}  {MSI}\n")
    assert code == 0 and "Checksum OK" in out and "Installed." in out, out
    assert len(started) == 1 and "msiexec.exe /i " in started[0] and MSI in started[0]


@windows
@pytest.mark.parametrize(
    ("sums", "why"),
    [
        (f"{'0' * 64}  {MSI}\n", "checksum mismatch"),
        ("{good}  other.msi\n", "is not listed"),
        (f"xyz  {MSI}\n", "malformed line"),
    ],
)
def test_a_bad_checksum_installs_nothing(tmp_path, sums, why):
    code, out, started = run(tmp_path, sums)
    assert code != 0 and why in " ".join(out.split()) and started == [], out


@windows
def test_a_missing_file_or_a_cancelled_installer_says_so(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    code, out, started = run(tmp_path / "a", f"{{good}}  {MSI}\n", drop=["SHA256SUMS"])
    assert code != 0 and "could not download" in " ".join(out.split()) and started == []
    code, out, started = run(tmp_path / "b", f"{{good}}  {MSI}\n", code=1602)
    assert code != 0 and "cancelled" in " ".join(out.split()) and len(started) == 1
