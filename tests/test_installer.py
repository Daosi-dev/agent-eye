"""Automated tests for Zero-Friction Windows installer, wrapper, and uninstaller."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_PS1 = REPO_ROOT / "install.ps1"
UNINSTALL_PS1 = REPO_ROOT / "uninstall.ps1"
INSTALL_BAT = REPO_ROOT / "install.bat"


def _find_powershell() -> str:
    exe = shutil.which("powershell.exe") or shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        pytest.skip("PowerShell is not available on this platform.")
    return exe


def _run_ps(
    command: str,
    *,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
    timeout: int = 30,
) -> subprocess.CompletedProcess[str]:
    ps_exe = _find_powershell()
    return subprocess.run(
        [ps_exe, "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
        cwd=str(cwd or REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def _run_ps_file(
    script: Path,
    args: list[str] | None = None,
    *,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
    timeout: int = 30,
) -> subprocess.CompletedProcess[str]:
    ps_exe = _find_powershell()
    cmd = [ps_exe, "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)]
    if args:
        cmd.extend(args)
    return subprocess.run(
        cmd,
        cwd=str(cwd or script.parent),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def _isolated_env(tmp_path: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    fake_home = tmp_path / "home"
    fake_local = tmp_path / "localappdata"
    env["USERPROFILE"] = str(fake_home)
    env["LOCALAPPDATA"] = str(fake_local)
    if extra:
        env.update(extra)
    return env


@pytest.mark.parametrize("script_path", [INSTALL_PS1, UNINSTALL_PS1], ids=["install.ps1", "uninstall.ps1"])
def test_powershell_ast_syntax(script_path: Path) -> None:
    """Verify both PowerShell scripts parse with zero AST syntax errors and use pure ASCII."""
    assert script_path.is_file(), f"Missing script: {script_path}"
    raw_bytes = script_path.read_bytes()
    assert all(b < 128 for b in raw_bytes), f"{script_path.name} must stay pure ASCII for PS 5.1 safety"

    escaped = str(script_path).replace("'", "''")
    ps_cmd = (
        "$tokens = $null; $errors = $null; "
        f"[void][System.Management.Automation.Language.Parser]::ParseFile('{escaped}', [ref]$tokens, [ref]$errors); "
        "$out = @($errors | ForEach-Object { \"$($_.Extent.StartLineNumber): $($_.Message)\" }); "
        "ConvertTo-Json -Compress @{ count = $errors.Count; errors = $out }"
    )
    res = _run_ps(ps_cmd)
    assert res.returncode == 0, f"Parser invocation failed: {res.stderr}\n{res.stdout}"
    payload = json.loads(res.stdout.strip())
    assert payload["count"] == 0, f"AST parse errors in {script_path.name}: {payload['errors']}"


def test_install_ps1_declares_required_params_and_helpers() -> None:
    """Verify install.ps1 exposes all required CLI parameters and helper functions in its AST."""
    escaped = str(INSTALL_PS1).replace("'", "''")
    ps_cmd = (
        "$tokens = $null; $errors = $null; "
        f"$ast = [System.Management.Automation.Language.Parser]::ParseFile('{escaped}', [ref]$tokens, [ref]$errors); "
        "$params = @($ast.ParamBlock.Parameters | ForEach-Object { $_.Name.VariablePath.UserPath }); "
        "$funcs = @($ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true) "
        "| ForEach-Object { $_.Name }); "
        "ConvertTo-Json -Compress @{ params = $params; funcs = $funcs }"
    )
    res = _run_ps(ps_cmd)
    assert res.returncode == 0, res.stderr
    data = json.loads(res.stdout.strip())

    params = set(data["params"])
    for expected_param in ("AllAgents", "Dev", "NoDaemon", "InstallDir", "SkipVerify", "DryRun"):
        assert expected_param in params, f"Missing parameter -{expected_param} in install.ps1"

    funcs = set(data["funcs"])
    for expected_func in (
        "Test-ValidPython",
        "Find-SystemPython",
        "Ensure-UvToolchain",
        "Test-IsWindowsAppsStub",
        "Test-IsRemoteBootstrapNeeded",
        "Invoke-RemoteBootstrap",
        "Show-PythonFallbackInstructions",
    ):
        assert expected_func in funcs, f"Missing helper function {expected_func} in install.ps1"


def test_uninstall_ps1_declares_required_params_and_tray_support() -> None:
    """Verify uninstall.ps1 supports -RemoveVenv, -PurgeProfile, and cleans daemon & tray state."""
    escaped = str(UNINSTALL_PS1).replace("'", "''")
    ps_cmd = (
        "$tokens = $null; $errors = $null; "
        f"$ast = [System.Management.Automation.Language.Parser]::ParseFile('{escaped}', [ref]$tokens, [ref]$errors); "
        "$params = @($ast.ParamBlock.Parameters | ForEach-Object { $_.Name.VariablePath.UserPath }); "
        "ConvertTo-Json -Compress @{ params = $params }"
    )
    res = _run_ps(ps_cmd)
    assert res.returncode == 0, res.stderr
    params = set(json.loads(res.stdout.strip())["params"])
    assert {"PurgeProfile", "RemoveVenv", "DryRun"}.issubset(params)

    content = UNINSTALL_PS1.read_text(encoding="utf-8")
    for token in (
        "tray_medium.json",
        "tray_high.json",
        "daemon_medium.json",
        "daemon_high.json",
        "scripts.tray_icon",
        ".gemini\\config\\skills",
        ".agents\\skills",
        ".claude\\skills",
    ):
        assert token in content, f"Expected '{token}' in uninstall.ps1"


def test_install_dry_run_end_to_end_no_mutation(tmp_path: Path) -> None:
    """install.ps1 -DryRun should report toolchain & planned steps without mutating any state."""
    env = _isolated_env(tmp_path)
    venv_before = (REPO_ROOT / ".venv").exists()

    res = _run_ps_file(INSTALL_PS1, ["-DryRun"], env=env)
    assert res.returncode == 0, f"install.ps1 -DryRun failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"

    out = res.stdout
    assert "[DryRun Mode]" in out
    assert "Local repository detected" in out
    assert ("Detected uv:" in out) or ("Detected Python " in out) or ("Would bootstrap standalone uv" in out)
    assert "session_medium.key" in out or "session_high.key" in out
    assert ".gemini\\config\\skills\\antigravity-human-control" in out
    assert ".agents\\skills\\antigravity-human-control" in out
    assert "scripts.tray_icon" in out
    assert "antigravity-control.exe" in out
    assert "Dry-run complete!" in out

    # Ensure zero installer state mutation (PowerShell itself initializes AppData under USERPROFILE)
    assert not (tmp_path / "home" / ".gemini").exists()
    assert not (tmp_path / "home" / ".agents").exists()
    assert not (tmp_path / "home" / ".claude").exists()
    assert not (tmp_path / "localappdata" / "AntigravityControl").exists()
    assert (REPO_ROOT / ".venv").exists() == venv_before


def test_install_dry_run_cli_switches(tmp_path: Path) -> None:
    """Verify -AllAgents, -Dev, -NoDaemon, and -SkipVerify alter dry-run plan cleanly."""
    env = _isolated_env(tmp_path)
    res = _run_ps_file(
        INSTALL_PS1,
        ["-DryRun", "-AllAgents", "-Dev", "-NoDaemon", "-SkipVerify"],
        env=env,
    )
    assert res.returncode == 0, f"stderr={res.stderr}\nstdout={res.stdout}"
    out = res.stdout
    assert ".[dev]" in out
    assert ".claude\\skills\\antigravity-human-control" in out
    assert "Skipping Warm Daemon startup (-NoDaemon specified)" in out
    assert "Skipping system diagnostics (-SkipVerify specified)" in out
    assert not (tmp_path / "home" / ".gemini").exists()
    assert not (tmp_path / "home" / ".agents").exists()
    assert not (tmp_path / "home" / ".claude").exists()
    assert not (tmp_path / "localappdata" / "AntigravityControl").exists()


def test_fallback_instructions_output() -> None:
    """Show-PythonFallbackInstructions should emit clear offline/winget/official guidance."""
    escaped = str(INSTALL_PS1).replace("'", "''")
    res = _run_ps(f". '{escaped}' -LoadHelpersOnly; Show-PythonFallbackInstructions -Reason 'Simulated offline network'")
    assert res.returncode == 0, res.stderr
    assert "Simulated offline network" in res.stdout
    assert "https://www.python.org/downloads/windows/" in res.stdout
    assert "WindowsApps" in res.stdout
    if shutil.which("winget"):
        assert "winget install" in res.stdout


def test_windowsapps_stub_rejection_and_python_validation(tmp_path: Path) -> None:
    """Unit-test Test-IsWindowsAppsStub, Test-ValidPython, and Find-SystemPython directly."""
    fake_store_stub = tmp_path / "Microsoft" / "WindowsApps" / "python.exe"
    fake_store_stub.parent.mkdir(parents=True, exist_ok=True)
    fake_store_stub.write_bytes(b"")

    fake_old_py = tmp_path / "fake_py39.cmd"
    fake_old_py.write_text("@echo off\r\necho C:\\Fake\\python.exe\r\necho 3.9.18\r\n", encoding="ascii")

    fake_broken_py = tmp_path / "fake_no_venv.cmd"
    fake_broken_py.write_text("@echo off\r\nexit /b 1\r\n", encoding="ascii")

    real_py = Path(sys.executable)
    missing_py = tmp_path / "does_not_exist" / "python.exe"

    def _esc(p: str | Path) -> str:
        return str(p).replace("'", "''")

    ps_cmd = f"""
. '{_esc(INSTALL_PS1)}' -LoadHelpersOnly
$sysFound = Find-SystemPython
$result = @{{
    stub_path_winapps_py     = (Test-IsWindowsAppsStub 'C:\\Users\\Alice\\AppData\\Local\\Microsoft\\WindowsApps\\python.exe')
    stub_path_winapps_py3    = (Test-IsWindowsAppsStub 'c:/users/alice/appdata/local/microsoft/windowsapps/python3.exe')
    valid_winapps_py         = (Test-ValidPython 'C:\\Users\\Alice\\AppData\\Local\\Microsoft\\WindowsApps\\python.exe')
    valid_fake_store_file    = (Test-ValidPython '{_esc(fake_store_stub)}')
    valid_missing_file       = (Test-ValidPython '{_esc(missing_py)}')
    valid_fake_py39          = (Test-ValidPython '{_esc(fake_old_py)}')
    valid_fake_broken        = (Test-ValidPython '{_esc(fake_broken_py)}')
    valid_real_python        = (Test-ValidPython '{_esc(real_py)}')
    stub_real_python         = (Test-IsWindowsAppsStub '{_esc(real_py)}')
    sys_python_exe           = if ($null -ne $sysFound) {{ $sysFound.Executable }} else {{ "" }}
}}
ConvertTo-Json -Compress $result
"""
    res = _run_ps(ps_cmd)
    assert res.returncode == 0, f"stderr={res.stderr}\nstdout={res.stdout}"
    data = json.loads(res.stdout.strip())

    assert data["stub_path_winapps_py"] is True
    assert data["stub_path_winapps_py3"] is True
    assert data["valid_winapps_py"] is False
    assert data["valid_fake_store_file"] is False
    assert data["valid_missing_file"] is False
    assert data["valid_fake_py39"] is False
    assert data["valid_fake_broken"] is False
    assert data["stub_real_python"] is False
    assert data["valid_real_python"] is True
    assert "\\microsoft\\windowsapps\\" not in data["sys_python_exe"].lower()


def test_remote_bootstrap_guard_and_iex_simulation(tmp_path: Path) -> None:
    """Unit-test Test-IsRemoteBootstrapNeeded, Resolve-InstallDir, and simulated irm|iex DryRun."""
    orphan_dir = tmp_path / "downloads"
    orphan_dir.mkdir(parents=True, exist_ok=True)
    orphan_script = orphan_dir / "install.ps1"
    orphan_script.write_text("# orphan copy\n", encoding="ascii")

    def _esc(p: str | Path) -> str:
        return str(p).replace("'", "''")

    env = _isolated_env(tmp_path)
    ps_cmd = f"""
. '{_esc(INSTALL_PS1)}' -LoadHelpersOnly
$result = @{{
    empty_path_is_remote   = (Test-IsRemoteBootstrapNeeded -ScriptPath '')
    orphan_dir_is_remote   = (Test-IsRemoteBootstrapNeeded -ScriptPath '{_esc(orphan_script)}')
    repo_script_is_remote  = (Test-IsRemoteBootstrapNeeded -ScriptPath '{_esc(INSTALL_PS1)}')
    default_install_dir    = (Resolve-InstallDir -InstallDir '')
    custom_install_dir     = (Resolve-InstallDir -InstallDir 'D:\\Tools\\agent-eye')
}}
ConvertTo-Json -Compress $result
"""
    res = _run_ps(ps_cmd, env=env)
    assert res.returncode == 0, f"stderr={res.stderr}\nstdout={res.stdout}"
    data = json.loads(res.stdout.strip())

    assert data["empty_path_is_remote"] is True
    assert data["orphan_dir_is_remote"] is True
    assert data["repo_script_is_remote"] is False
    assert data["default_install_dir"] == str(tmp_path / "home" / "agent-eye")
    assert data["custom_install_dir"] == "D:\\Tools\\agent-eye"

    # Simulate remote `irm ... | iex` via [scriptblock]::Create where $MyInvocation.MyCommand.Path is empty
    remote_target = tmp_path / "remote_install_target"
    iex_cmd = (
        f"$code = Get-Content -LiteralPath '{_esc(INSTALL_PS1)}' -Raw; "
        f"& ([scriptblock]::Create($code)) -DryRun -InstallDir '{_esc(remote_target)}'"
    )
    iex_res = _run_ps(iex_cmd, env=env, cwd=tmp_path)
    assert iex_res.returncode == 0, f"Simulated iex failed:\nSTDOUT:\n{iex_res.stdout}\nSTDERR:\n{iex_res.stderr}"
    assert "Remote execution detected" in iex_res.stdout
    assert str(remote_target) in iex_res.stdout
    assert ("Would clone" in iex_res.stdout) or ("Would download and extract" in iex_res.stdout)
    assert not remote_target.exists(), "DryRun remote simulation must not create InstallDir"


def test_ensure_uv_toolchain_dry_run_when_uv_absent(tmp_path: Path) -> None:
    """When uv is not in PATH or user profile, Ensure-UvToolchain -DryRun should plan zero-Admin bootstrap."""
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    minimal_path = ";".join(
        [
            str(Path(system_root) / "System32"),
            str(Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0"),
        ]
    )
    env = _isolated_env(tmp_path, extra={"PATH": minimal_path})
    escaped = str(INSTALL_PS1).replace("'", "''")
    ps_cmd = (
        f". '{escaped}' -LoadHelpersOnly; "
        "$r = Ensure-UvToolchain -DryRun; "
        "ConvertTo-Json -Compress @{ available = $r.Available; bootstrapped = $r.Bootstrapped; dry_run = $r.DryRun }"
    )
    res = _run_ps(ps_cmd, env=env)
    assert res.returncode == 0, f"stderr={res.stderr}\nstdout={res.stdout}"
    assert "https://astral.sh/uv/install.ps1" in res.stdout
    json_line = [ln.strip() for ln in res.stdout.splitlines() if ln.strip().startswith("{")][-1]
    data = json.loads(json_line)
    assert data["available"] is False
    assert data["bootstrapped"] is False
    assert data["dry_run"] is True


def test_install_bat_wrapper_structure_and_dry_run(tmp_path: Path) -> None:
    """Verify install.bat exists, has CRLF endings, references install.ps1, and runs -DryRun cleanly."""
    assert INSTALL_BAT.is_file(), "install.bat is missing"
    raw = INSTALL_BAT.read_bytes()
    if sys.platform == "win32":
        assert b"\r\n" in raw, "install.bat should use Windows CRLF line endings"
    text = raw.decode("ascii")
    assert "install.ps1" in text
    assert "-NoProfile" in text
    assert "-ExecutionPolicy Bypass" in text
    assert "%*" in text
    assert "pause" in text.lower()

    if not shutil.which("cmd.exe"):
        pytest.skip("cmd.exe is not available on this platform.")

    env = _isolated_env(tmp_path, extra={"AGY_NO_PAUSE": "1"})
    res = subprocess.run(
        ["cmd.exe", "/c", str(INSTALL_BAT), "-DryRun", "-NoDaemon", "-SkipVerify"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert res.returncode == 0, f"install.bat -DryRun failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    assert "Dry-run complete!" in res.stdout
    assert "[OK] Agent-Eye installer completed successfully." in res.stdout


def test_uninstall_dry_run_and_isolated_cleanup(tmp_path: Path) -> None:
    """Verify uninstall.ps1 respects -DryRun and cleanly removes junctions, tray/daemon state, and -RemoveVenv."""
    fake_repo = tmp_path / "fake_repo"
    fake_repo.mkdir()
    fake_uninstall = fake_repo / "uninstall.ps1"
    shutil.copy2(UNINSTALL_PS1, fake_uninstall)

    fake_venv = fake_repo / ".venv"
    fake_venv.mkdir()
    (fake_venv / "marker.txt").write_text("venv", encoding="utf-8")

    env = _isolated_env(tmp_path)
    fake_home = tmp_path / "home"
    fake_local = tmp_path / "localappdata"

    # Create isolated state files (including daemon + tray + snapshots + browser profile)
    state_dir = fake_local / "AntigravityControl"
    (state_dir / "snapshots").mkdir(parents=True)
    (state_dir / "BrowserProfile").mkdir(parents=True)
    for fname, content in [
        ("daemon_medium.json", '{"pid": 999999, "port": 12345}'),
        ("daemon_high.json", '{"pid": 999998, "port": 12346}'),
        ("tray_medium.json", '{"pid": 999997, "integrity": "medium"}'),
        ("tray_high.json", '{"pid": 999996, "integrity": "high"}'),
        ("hud.json", '{"pid": 999995, "port": 12347}'),
        ("session_medium.key", "a" * 64),
    ]:
        (state_dir / fname).write_text(content, encoding="utf-8")
    (state_dir / "snapshots" / "s1.png").write_bytes(b"PNG")
    (state_dir / "BrowserProfile" / "prefs.json").write_text("{}", encoding="utf-8")

    # Create real Windows Directory Junctions for .gemini and .agents, plus a real non-junction dir for .claude
    gemini_junc = fake_home / ".gemini" / "config" / "skills" / "antigravity-human-control"
    agents_junc = fake_home / ".agents" / "skills" / "antigravity-human-control"
    claude_real = fake_home / ".claude" / "skills" / "antigravity-human-control"
    gemini_junc.parent.mkdir(parents=True)
    agents_junc.parent.mkdir(parents=True)
    claude_real.mkdir(parents=True)
    (claude_real / "keep.txt").write_text("preserve me", encoding="utf-8")

    def _esc(p: Path) -> str:
        return str(p).replace("'", "''")

    mk_junc = _run_ps(
        f"New-Item -ItemType Junction -Path '{_esc(gemini_junc)}' -Target '{_esc(fake_repo)}' | Out-Null; "
        f"New-Item -ItemType Junction -Path '{_esc(agents_junc)}' -Target '{_esc(fake_repo)}' | Out-Null"
    )
    assert mk_junc.returncode == 0, mk_junc.stderr

    # 1. DryRun must preserve everything
    dry_res = _run_ps_file(fake_uninstall, ["-DryRun", "-RemoveVenv"], env=env, cwd=fake_repo)
    assert dry_res.returncode == 0, f"stderr={dry_res.stderr}\nstdout={dry_res.stdout}"
    assert "Uninstall dry-run complete!" in dry_res.stdout
    assert gemini_junc.exists()
    assert agents_junc.exists()
    assert (state_dir / "tray_medium.json").exists()
    assert fake_venv.exists()

    # 2. Real uninstall with -RemoveVenv (without -PurgeProfile)
    real_res = _run_ps_file(fake_uninstall, ["-RemoveVenv"], env=env, cwd=fake_repo)
    assert real_res.returncode == 0, f"stderr={real_res.stderr}\nstdout={real_res.stdout}"
    assert "Uninstall complete." in real_res.stdout

    # Junctions removed without harming target repo
    assert not gemini_junc.exists()
    assert not agents_junc.exists()
    assert fake_repo.exists()
    assert fake_uninstall.exists()

    # Non-junction directory preserved safely
    assert (claude_real / "keep.txt").read_text(encoding="utf-8") == "preserve me"

    # Runtime state files cleaned, BrowserProfile preserved
    for fname in ("daemon_medium.json", "daemon_high.json", "tray_medium.json", "tray_high.json", "hud.json", "session_medium.key"):
        assert not (state_dir / fname).exists(), f"{fname} should have been removed"
    assert not (state_dir / "snapshots").exists()
    assert (state_dir / "BrowserProfile" / "prefs.json").exists()

    # .venv removed by -RemoveVenv
    assert not fake_venv.exists()
