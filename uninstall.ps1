[CmdletBinding()]
param(
    [switch]$PurgeProfile,
    [switch]$RemoveVenv,
    [switch]$DryRun
)

$ErrorActionPreference = "Continue"

$ScriptPath = $MyInvocation.MyCommand.Path
$RepoRoot = if (-not [string]::IsNullOrWhiteSpace($ScriptPath)) {
    Split-Path -Parent $ScriptPath
} else {
    (Get-Location).Path
}

if (Test-Path -LiteralPath $RepoRoot -PathType Container) {
    Set-Location -LiteralPath $RepoRoot
}

$StateDir = Join-Path $env:LOCALAPPDATA "AntigravityControl"
$VenvDir = Join-Path $RepoRoot ".venv"
$VenvPy = Join-Path $VenvDir "Scripts\python.exe"
$SkillName = "antigravity-human-control"

function Stop-PythonProcessFromStateFile {
    param(
        [Parameter(Mandatory = $true)]
        [string]$StateFilePath,
        [Parameter(Mandatory = $true)]
        [string]$Label,
        [switch]$DryRun
    )

    if (-not (Test-Path -LiteralPath $StateFilePath -PathType Leaf)) {
        return
    }

    $raw = $null
    try {
        $raw = Get-Content -LiteralPath $StateFilePath -Raw -Encoding UTF8 -ErrorAction SilentlyContinue
        if ([string]::IsNullOrWhiteSpace($raw)) { return }
        $info = $raw | ConvertFrom-Json -ErrorAction Stop
    } catch {
        return
    }

    $procId = 0
    if ($null -ne $info.pid) {
        [void][int]::TryParse("$($info.pid)", [ref]$procId)
    }
    if ($procId -le 0) {
        return
    }

    $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
    if ($null -eq $proc) {
        return
    }

    # Safety guard: only stop python / pythonw processes to avoid killing an unrelated reused PID
    if ($proc.ProcessName -notmatch '^(?i)pythonw?$') {
        Write-Warning "Skipping PID $procId from $StateFilePath (process '$($proc.ProcessName)' is not Python)."
        return
    }

    if ($DryRun) {
        Write-Host "  [DryRun] Would stop $Label (PID $procId, $($proc.ProcessName)) from $(Split-Path -Leaf $StateFilePath)" -ForegroundColor Yellow
        return
    }

    try {
        # Try gentle close first (allows Win32 tray/HUD window loop to clean up icon), then fallback to Stop-Process
        if ($proc.MainWindowHandle -ne [IntPtr]::Zero) {
            [void]$proc.CloseMainWindow()
            [void]$proc.WaitForExit(1500)
        }
        if (-not $proc.HasExited) {
            Stop-Process -Id $procId -ErrorAction SilentlyContinue
            try { [void]$proc.WaitForExit(1500) } catch { }
        }
        if (-not $proc.HasExited) {
            Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
        }
        Write-Host "  Stopped $Label (PID $procId)" -ForegroundColor Green
    } catch {
        Write-Warning "Could not stop $Label (PID $procId): $($_.Exception.Message)"
    }
}

Write-Host ""
Write-Host "=== Agent-Eye (antigravity-human-control) v3.0.0 Uninstaller ===" -ForegroundColor Cyan
if ($DryRun) {
    Write-Host "[DryRun Mode] No processes, junctions, or files will be modified." -ForegroundColor Yellow
}

# Step 1: Stop Warm Daemon, Tray Icon, and Debug HUD gracefully
Write-Host "[1/4] Stopping Warm Daemon, System Tray Icon, and Debug HUD..." -ForegroundColor Cyan
if (Test-Path -LiteralPath $VenvPy -PathType Leaf) {
    if ($DryRun) {
        Write-Host "  [DryRun] Would run CLI graceful shutdown for HUD, Tray Icon, and Warm Daemon." -ForegroundColor Yellow
    } else {
        $cliScript = Join-Path $RepoRoot "scripts\cli.py"
        if (Test-Path -LiteralPath $cliScript -PathType Leaf) {
            & $VenvPy $cliScript hud off 2>$null | Out-Null
        }
        $trayScript = Join-Path $RepoRoot "scripts\tray_icon.py"
        if (Test-Path -LiteralPath $trayScript -PathType Leaf) {
            & $VenvPy -m scripts.tray_icon stop 2>$null | Out-Null
        }
        if (Test-Path -LiteralPath $cliScript -PathType Leaf) {
            & $VenvPy $cliScript daemon stop 2>$null | Out-Null
        }
        Start-Sleep -Milliseconds 200
    }
}

# Graceful state-file PID fallback (works even if .venv was already removed or elevated/medium mismatch)
if (Test-Path -LiteralPath $StateDir -PathType Container) {
    $stateTargets = @(
        @{ File = "tray_medium.json";   Label = "System Tray Icon (medium)" },
        @{ File = "tray_high.json";     Label = "System Tray Icon (high)" },
        @{ File = "tray.json";          Label = "System Tray Icon" },
        @{ File = "hud.json";           Label = "Debug HUD" },
        @{ File = "daemon_medium.json"; Label = "Warm Daemon (medium)" },
        @{ File = "daemon_high.json";   Label = "Warm Daemon (high)" },
        @{ File = "daemon.json";        Label = "Warm Daemon" }
    )
    foreach ($entry in $stateTargets) {
        Stop-PythonProcessFromStateFile `
            -StateFilePath (Join-Path $StateDir $entry.File) `
            -Label $entry.Label `
            -DryRun:$DryRun
    }
}

# Step 2: Remove all skill directory junctions safely (including dangling junctions)
Write-Host "[2/4] Removing skill directory junctions safely..." -ForegroundColor Cyan
$Targets = @(
    (Join-Path $env:USERPROFILE ".gemini\config\skills\$SkillName"),
    (Join-Path $env:USERPROFILE ".agents\skills\$SkillName"),
    (Join-Path $env:USERPROFILE ".claude\skills\$SkillName")
)

foreach ($Target in $Targets) {
    $item = Get-Item -LiteralPath $Target -Force -ErrorAction SilentlyContinue
    if ($null -ne $item) {
        if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
            if ($DryRun) {
                Write-Host "  [DryRun] Would unlink junction -> $Target" -ForegroundColor Yellow
            } else {
                [System.IO.Directory]::Delete($Target, $false)
                Write-Host "  Unlinked -> $Target" -ForegroundColor Green
            }
        } else {
            Write-Warning "Skipping non-junction directory (preserved safely): $Target"
        }
    }
}

# Step 3: Clean runtime state files (daemon, tray, hud, session keys, snapshots, v3 audit/idempotency/archives)
Write-Host "[3/4] Cleaning daemon, tray, and v3 runtime state..." -ForegroundColor Cyan
if (Test-Path -LiteralPath $StateDir -PathType Container) {
    $RuntimeFiles = @(
        "daemon.json",
        "daemon_medium.json",
        "daemon_high.json",
        "tray.json",
        "tray_medium.json",
        "tray_high.json",
        "hud.json",
        "session.key",
        "session_medium.key",
        "session_high.key",
        "winrt_ocr_worker.ps1",
        "ocr_probe.bmp",
        "extract_ocr.bmp"
    )
    foreach ($f in $RuntimeFiles) {
        $fp = Join-Path $StateDir $f
        if (Test-Path -LiteralPath $fp -PathType Leaf) {
            if ($DryRun) {
                Write-Host "  [DryRun] Would remove state file -> $fp" -ForegroundColor Yellow
            } else {
                Remove-Item -LiteralPath $fp -Force -ErrorAction SilentlyContinue
                Write-Host "  Removed -> $f" -ForegroundColor Gray
            }
        }
    }

    # Optional v3.0.0 SQLite audit & idempotency DBs (including -wal, -shm, -journal sidecars)
    $V3DbPatterns = @(
        "audit_medium.db*",
        "audit_high.db*",
        "idempotency_medium.db*",
        "idempotency_high.db*"
    )
    foreach ($pattern in $V3DbPatterns) {
        $dbMatches = @(Get-ChildItem -LiteralPath $StateDir -Filter $pattern -File -ErrorAction SilentlyContinue)
        foreach ($dbFile in $dbMatches) {
            if ($DryRun) {
                Write-Host "  [DryRun] Would remove v3 state file -> $($dbFile.FullName)" -ForegroundColor Yellow
            } else {
                Remove-Item -LiteralPath $dbFile.FullName -Force -ErrorAction SilentlyContinue
                Write-Host "  Removed -> $($dbFile.Name)" -ForegroundColor Gray
            }
        }
    }

    $SnapDir = Join-Path $StateDir "snapshots"
    if (Test-Path -LiteralPath $SnapDir) {
        if ($DryRun) {
            Write-Host "  [DryRun] Would remove snapshots dir -> $SnapDir" -ForegroundColor Yellow
        } else {
            Remove-Item -LiteralPath $SnapDir -Recurse -Force -ErrorAction SilentlyContinue
            Write-Host "  Removed -> snapshots\" -ForegroundColor Gray
        }
    }

    # Optional v3.0.0 local context archive directories (safe against missing dirs and reparse points)
    $V3ArchiveDirs = @(
        "archives_medium",
        "archives_high"
    )
    foreach ($dirName in $V3ArchiveDirs) {
        $dirPath = Join-Path $StateDir $dirName
        if (Test-Path -LiteralPath $dirPath -PathType Container) {
            if ($DryRun) {
                Write-Host "  [DryRun] Would remove v3 archive dir -> $dirPath" -ForegroundColor Yellow
            } else {
                $dirItem = Get-Item -LiteralPath $dirPath -Force -ErrorAction SilentlyContinue
                if ($null -ne $dirItem -and ($dirItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
                    [System.IO.Directory]::Delete($dirPath, $false)
                } else {
                    Remove-Item -LiteralPath $dirPath -Recurse -Force -ErrorAction SilentlyContinue
                }
                Write-Host "  Removed -> $dirName\" -ForegroundColor Gray
            }
        }
    }

    if ($PurgeProfile) {
        $ProfileDir = Join-Path $StateDir "BrowserProfile"
        if (Test-Path -LiteralPath $ProfileDir) {
            if ($DryRun) {
                Write-Host "  [DryRun] Would purge browser profile -> $ProfileDir" -ForegroundColor Yellow
            } else {
                Remove-Item -LiteralPath $ProfileDir -Recurse -Force -ErrorAction SilentlyContinue
                Write-Host "  Purged -> BrowserProfile\" -ForegroundColor Gray
            }
        }
    }
} else {
    Write-Host "  No local state directory found at $StateDir" -ForegroundColor Gray
}

# Step 4: Optional .venv removal
if ($RemoveVenv) {
    Write-Host "[4/4] Removing Python virtual environment (.venv)..." -ForegroundColor Cyan
    if (Test-Path -LiteralPath $VenvDir) {
        if ($DryRun) {
            Write-Host "  [DryRun] Would remove virtual environment -> $VenvDir" -ForegroundColor Yellow
        } else {
            Remove-Item -LiteralPath $VenvDir -Recurse -Force
            Write-Host "  Removed -> $VenvDir" -ForegroundColor Green
        }
    } else {
        Write-Host "  No .venv found at $VenvDir" -ForegroundColor Gray
    }
} else {
    Write-Host "[4/4] Keeping .venv (pass -RemoveVenv to delete virtual environment)." -ForegroundColor Gray
}

Write-Host ""
if ($DryRun) {
    Write-Host "Uninstall dry-run complete! No changes were made." -ForegroundColor Green
} else {
    Write-Host "Uninstall complete." -ForegroundColor Green
}
