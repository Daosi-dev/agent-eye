[CmdletBinding()]
param(
    [switch]$AllAgents,
    [switch]$Dev,
    [switch]$NoDaemon,
    [string]$InstallDir = "",
    [switch]$SkipVerify,
    [switch]$DryRun,
    [Parameter(DontShow = $true)]
    [switch]$LoadHelpersOnly
)

$ErrorActionPreference = "Stop"

$script:RepoGitUrl = "https://github.com/Daosi-dev/agent-eye.git"
$script:RepoZipUrl = "https://github.com/Daosi-dev/agent-eye/archive/refs/heads/main.zip"
$script:UvInstallUrl = "https://astral.sh/uv/install.ps1"
$script:SkillName = "antigravity-human-control"

function Enable-Tls12 {
    try {
        [Net.ServicePointManager]::SecurityProtocol = (
            [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        )
    } catch {
        # Managed automatically on newer runtimes
    }
}

function Resolve-InstallDir {
    param(
        [string]$InstallDir = ""
    )
    if (-not [string]::IsNullOrWhiteSpace($InstallDir)) {
        return $InstallDir.Trim()
    }
    return (Join-Path $env:USERPROFILE "agent-eye")
}

function Test-IsRemoteBootstrapNeeded {
    param(
        [AllowEmptyString()]
        [string]$ScriptPath = "",
        [AllowEmptyString()]
        [string]$CandidateRepoRoot = ""
    )
    if ([string]::IsNullOrWhiteSpace($ScriptPath)) {
        return $true
    }
    $root = $CandidateRepoRoot
    if ([string]::IsNullOrWhiteSpace($root)) {
        try {
            $root = Split-Path -Parent $ScriptPath
        } catch {
            return $true
        }
    }
    if ([string]::IsNullOrWhiteSpace($root)) {
        return $true
    }
    $pyprojectPath = Join-Path $root "pyproject.toml"
    if (-not (Test-Path -LiteralPath $pyprojectPath -PathType Leaf)) {
        return $true
    }
    return $false
}

function Test-IsWindowsAppsStub {
    param(
        [Parameter(Mandatory = $true, Position = 0)]
        [AllowEmptyString()]
        [string]$Path
    )
    if ([string]::IsNullOrWhiteSpace($Path)) {
        return $true
    }
    $normalized = $Path.Trim().Replace("/", "\")
    if ($normalized -match '(?i)\\Microsoft\\WindowsApps\\') {
        return $true
    }
    try {
        if (Test-Path -LiteralPath $Path) {
            $item = Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
            if ($null -ne $item) {
                if ($item.PSIsContainer) {
                    return $true
                }
                if (
                    ($item.Length -eq 0) -and
                    ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -and
                    ($item.FullName -match '(?i)\\WindowsApps\\')
                ) {
                    return $true
                }
            }
        }
    } catch {
        # Fall through
    }
    return $false
}

function Get-PythonProbeResult {
    param(
        [Parameter(Mandatory = $true, Position = 0)]
        [AllowEmptyString()]
        [string]$PythonPath,
        [string[]]$ExtraArgs = @()
    )

    if (Test-IsWindowsAppsStub -Path $PythonPath) {
        return $null
    }

    if (-not (Test-Path -LiteralPath $PythonPath -PathType Leaf)) {
        return $null
    }

    $probeCode = "import sys, venv; assert sys.version_info >= (3, 10); print(sys.executable); print('.'.join(map(str, sys.version_info[:3])))"
    $allArgs = @()
    if ($ExtraArgs -and $ExtraArgs.Count -gt 0) {
        $allArgs += $ExtraArgs
    }
    $allArgs += @("-c", $probeCode)

    $prevEap = $ErrorActionPreference
    $output = $null
    $exitCode = 1
    try {
        $ErrorActionPreference = "Continue"
        $output = & $PythonPath @allArgs 2>$null
        $exitCode = $LASTEXITCODE
    } catch {
        return $null
    } finally {
        $ErrorActionPreference = $prevEap
    }

    if ($exitCode -ne 0 -or -not $output) {
        return $null
    }

    $lines = @($output | ForEach-Object { "$($_)".Trim() } | Where-Object { $_ -ne "" })
    if ($lines.Count -lt 2) {
        return $null
    }

    $resolvedExe = $lines[0]
    $versionStr = $lines[1]

    if (Test-IsWindowsAppsStub -Path $resolvedExe) {
        return $null
    }

    if ($versionStr -notmatch '^(\d+)\.(\d+)\.(\d+)') {
        return $null
    }
    $major = [int]$Matches[1]
    $minor = [int]$Matches[2]
    if (($major -lt 3) -or (($major -eq 3) -and ($minor -lt 10))) {
        return $null
    }

    return [PSCustomObject]@{
        Executable = $resolvedExe
        Version    = $versionStr
    }
}

function Test-ValidPython {
    param(
        [Parameter(Mandatory = $true, Position = 0)]
        [AllowEmptyString()]
        [string]$PythonPath,
        [string[]]$ExtraArgs = @()
    )
    $probe = Get-PythonProbeResult -PythonPath $PythonPath -ExtraArgs $ExtraArgs
    return ($null -ne $probe)
}

function Update-SessionPath {
    param(
        [string[]]$ExtraDirs = @()
    )
    $candidates = @()
    if ($ExtraDirs) {
        $candidates += $ExtraDirs
    }
    if ($env:USERPROFILE) {
        $candidates += (Join-Path $env:USERPROFILE ".local\bin")
        $candidates += (Join-Path $env:USERPROFILE ".cargo\bin")
    }
    if ($env:LOCALAPPDATA) {
        $candidates += (Join-Path $env:LOCALAPPDATA "uv")
    }

    try {
        $userPath = [System.Environment]::GetEnvironmentVariable("Path", "User")
        if (-not [string]::IsNullOrWhiteSpace($userPath)) {
            $candidates += ($userPath -split ";")
        }
    } catch {
        # Ignore registry access failures
    }

    $currentEntries = @($env:PATH -split ";" | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
    $normalizedSet = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
    foreach ($entry in $currentEntries) {
        [void]$normalizedSet.Add($entry.TrimEnd("\"))
    }

    $prepended = @()
    foreach ($dir in $candidates) {
        if ([string]::IsNullOrWhiteSpace($dir)) { continue }
        $cleanDir = $dir.Trim().TrimEnd("\")
        if ((Test-Path -LiteralPath $cleanDir -PathType Container) -and (-not $normalizedSet.Contains($cleanDir))) {
            $prepended += $cleanDir
            [void]$normalizedSet.Add($cleanDir)
        }
    }

    if ($prepended.Count -gt 0) {
        $env:PATH = (($prepended + $currentEntries) -join ";")
    }
}

function Find-UvCommand {
    $cmd = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd -and -not [string]::IsNullOrWhiteSpace($cmd.Source) -and (Test-Path -LiteralPath $cmd.Source -PathType Leaf)) {
        return $cmd.Source
    }

    $knownLocations = @()
    if ($env:USERPROFILE) {
        $knownLocations += (Join-Path $env:USERPROFILE ".local\bin\uv.exe")
        $knownLocations += (Join-Path $env:USERPROFILE ".cargo\bin\uv.exe")
    }
    if ($env:LOCALAPPDATA) {
        $knownLocations += (Join-Path $env:LOCALAPPDATA "uv\uv.exe")
    }

    foreach ($candidate in $knownLocations) {
        if (Test-Path -LiteralPath $candidate -PathType Leaf) {
            Update-SessionPath -ExtraDirs @((Split-Path -Parent $candidate))
            return $candidate
        }
    }

    return $null
}

function Find-SystemPython {
    # 1. py -3 launcher (prefer stable 3.12 / 3.13 / 3.11 / 3.14 / 3.10, then generic -3)
    $pyLauncher = Get-Command py -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($pyLauncher -and -not [string]::IsNullOrWhiteSpace($pyLauncher.Source)) {
        $pyVersions = @("-3.12", "-3.13", "-3.11", "-3.14", "-3.10", "-3")
        foreach ($verFlag in $pyVersions) {
            $probe = Get-PythonProbeResult -PythonPath $pyLauncher.Source -ExtraArgs @($verFlag)
            if ($null -ne $probe) {
                return [PSCustomObject]@{
                    Executable = $probe.Executable
                    Version    = $probe.Version
                    Source     = "py $verFlag"
                }
            }
        }
    }

    # 2. python / python3 in PATH (explicitly skipping WindowsApps alias stubs)
    foreach ($cmdName in @("python", "python3")) {
        $cmds = @(Get-Command $cmdName -CommandType Application -All -ErrorAction SilentlyContinue)
        foreach ($c in $cmds) {
            if ([string]::IsNullOrWhiteSpace($c.Source)) { continue }
            if (Test-IsWindowsAppsStub -Path $c.Source) { continue }
            $probe = Get-PythonProbeResult -PythonPath $c.Source
            if ($null -ne $probe) {
                return [PSCustomObject]@{
                    Executable = $probe.Executable
                    Version    = $probe.Version
                    Source     = "PATH ($cmdName)"
                }
            }
        }
    }

    # 3. Common Windows Python installation directories
    $searchRoots = @()
    if ($env:LOCALAPPDATA) {
        $searchRoots += [PSCustomObject]@{ Dir = (Join-Path $env:LOCALAPPDATA "Programs\Python"); Label = "LocalAppData" }
    }
    if ($env:ProgramFiles) {
        $searchRoots += [PSCustomObject]@{ Dir = $env:ProgramFiles; Label = "ProgramFiles" }
    }
    $pf86 = [System.Environment]::GetEnvironmentVariable("ProgramFiles(x86)")
    if (-not [string]::IsNullOrWhiteSpace($pf86)) {
        $searchRoots += [PSCustomObject]@{ Dir = $pf86; Label = "ProgramFiles(x86)" }
    }
    $searchRoots += [PSCustomObject]@{ Dir = "C:\"; Label = "SystemDrive" }

    $candidates = @()
    foreach ($rootInfo in $searchRoots) {
        if (-not (Test-Path -LiteralPath $rootInfo.Dir -PathType Container)) { continue }
        $dirs = @(Get-ChildItem -LiteralPath $rootInfo.Dir -Directory -Filter "Python3*" -ErrorAction SilentlyContinue)
        foreach ($d in $dirs) {
            $minor = 0
            if ($d.Name -match '^Python3(\d+)') {
                $minor = [int]$Matches[1]
            }
            if ($minor -lt 10) { continue }
            $exePath = Join-Path $d.FullName "python.exe"
            if (Test-Path -LiteralPath $exePath -PathType Leaf) {
                $priority = switch ($minor) {
                    12 { 100 }
                    13 { 90 }
                    11 { 80 }
                    14 { 70 }
                    10 { 60 }
                    default { 50 + $minor }
                }
                $candidates += [PSCustomObject]@{
                    Path     = $exePath
                    Source   = $rootInfo.Label
                    Priority = $priority
                }
            }
        }
    }

    foreach ($cand in ($candidates | Sort-Object -Property Priority -Descending)) {
        $probe = Get-PythonProbeResult -PythonPath $cand.Path
        if ($null -ne $probe) {
            return [PSCustomObject]@{
                Executable = $probe.Executable
                Version    = $probe.Version
                Source     = $cand.Source
            }
        }
    }

    return $null
}

function Ensure-UvToolchain {
    param(
        [switch]$DryRun
    )

    $existingUv = Find-UvCommand
    if ($existingUv) {
        return [PSCustomObject]@{
            Available    = $true
            Path         = $existingUv
            Bootstrapped = $false
            DryRun       = [bool]$DryRun
            Error        = $null
        }
    }

    if ($DryRun) {
        Write-Host "  [DryRun] Would bootstrap standalone uv (zero-Admin) from $script:UvInstallUrl" -ForegroundColor Yellow
        return [PSCustomObject]@{
            Available    = $false
            Path         = $null
            Bootstrapped = $false
            DryRun       = $true
            Error        = $null
        }
    }

    Write-Host "  No uv or Python 3.10+ found. Bootstrapping standalone uv (zero Admin required)..." -ForegroundColor Yellow
    Enable-Tls12

    $prevProgress = $ProgressPreference
    $prevEap = $ErrorActionPreference
    try {
        $ProgressPreference = "SilentlyContinue"
        if ($PSVersionTable.PSVersion.Major -lt 6) {
            $installerScript = Invoke-RestMethod -Uri $script:UvInstallUrl -UseBasicParsing
        } else {
            $installerScript = Invoke-RestMethod -Uri $script:UvInstallUrl
        }
        $ErrorActionPreference = "Continue"
        & ([scriptblock]::Create($installerScript))
    } catch {
        return [PSCustomObject]@{
            Available    = $false
            Path         = $null
            Bootstrapped = $false
            DryRun       = $false
            Error        = $_.Exception.Message
        }
    } finally {
        $ProgressPreference = $prevProgress
        $ErrorActionPreference = $prevEap
    }

    Update-SessionPath
    $bootstrappedUv = Find-UvCommand
    if ($bootstrappedUv) {
        Write-Host "  Bootstrapped uv -> $bootstrappedUv" -ForegroundColor Green
        return [PSCustomObject]@{
            Available    = $true
            Path         = $bootstrappedUv
            Bootstrapped = $true
            DryRun       = $false
            Error        = $null
        }
    }

    return [PSCustomObject]@{
        Available    = $false
        Path         = $null
        Bootstrapped = $false
        DryRun       = $false
        Error        = "uv installer completed, but uv.exe was not found in PATH or ~/.local/bin."
    }
}

function Show-PythonFallbackInstructions {
    param(
        [string]$Reason = ""
    )

    Write-Host ""
    Write-Host "======================================================================" -ForegroundColor Red
    Write-Host "  Unable to locate Python 3.10+ or bootstrap standalone uv toolchain  " -ForegroundColor Red
    Write-Host "======================================================================" -ForegroundColor Red
    if (-not [string]::IsNullOrWhiteSpace($Reason)) {
        Write-Host "Reason: $Reason" -ForegroundColor Yellow
    }
    Write-Host ""

    $wingetCmd = Get-Command winget -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($wingetCmd) {
        Write-Host "Option 1 (Recommended - winget detected on this PC):" -ForegroundColor Cyan
        Write-Host "  winget install --id astral-sh.uv -e --source winget"
        Write-Host "  # OR install Python 3.12 directly:"
        Write-Host "  winget install --id Python.Python.3.12 -e --source winget"
        Write-Host ""
    }

    Write-Host "Option 2 (Official Windows Python Installer):" -ForegroundColor Cyan
    Write-Host "  1. Download Python 3.12 from https://www.python.org/downloads/windows/"
    Write-Host "  2. Check 'Add python.exe to PATH' during setup."
    Write-Host "  3. Open a NEW PowerShell window and re-run:"
    Write-Host "     powershell -ExecutionPolicy Bypass -File .\install.ps1"
    Write-Host ""
    Write-Host "Option 3 (Offline / Restricted Network Notes):" -ForegroundColor Cyan
    Write-Host "  - Manual uv install guide: https://docs.astral.sh/uv/getting-started/installation/"
    Write-Host "  - Note: Windows Store 'python.exe' App Execution Aliases in"
    Write-Host "    %LOCALAPPDATA%\Microsoft\WindowsApps are placeholder stubs and are rejected."
    Write-Host ""
}

function Invoke-RemoteBootstrap {
    param(
        [Parameter(Mandatory = $true)]
        [string]$TargetDir,
        [switch]$DryRun
    )

    $existingPyproject = Join-Path $TargetDir "pyproject.toml"
    $gitCmd = Get-Command git -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1

    if (Test-Path -LiteralPath $existingPyproject -PathType Leaf) {
        if ($DryRun) {
            Write-Host "  [DryRun] Existing repository found at $TargetDir (would reuse / fast-forward pull)." -ForegroundColor Yellow
            return $TargetDir
        }
        Write-Host "  Found existing Agent-Eye repository at $TargetDir" -ForegroundColor Green
        if ($gitCmd -and (Test-Path -LiteralPath (Join-Path $TargetDir ".git"))) {
            Write-Host "  Updating repository via git pull --ff-only..." -ForegroundColor Cyan
            $prevEap = $ErrorActionPreference
            try {
                $ErrorActionPreference = "Continue"
                & $gitCmd.Source -C $TargetDir pull --ff-only 2>&1 | Out-Host
                if ($LASTEXITCODE -ne 0) {
                    Write-Warning "git pull --ff-only skipped (local changes or offline). Continuing with existing checkout."
                }
            } finally {
                $ErrorActionPreference = $prevEap
            }
        }
        return $TargetDir
    }

    if ($DryRun) {
        if ($gitCmd) {
            Write-Host "  [DryRun] Would clone $script:RepoGitUrl into $TargetDir using git." -ForegroundColor Yellow
        } else {
            Write-Host "  [DryRun] Would download and extract $script:RepoZipUrl into $TargetDir." -ForegroundColor Yellow
        }
        return $TargetDir
    }

    if (Test-Path -LiteralPath $TargetDir) {
        $existingEntries = @(Get-ChildItem -LiteralPath $TargetDir -Force -ErrorAction SilentlyContinue)
        if ($existingEntries.Count -gt 0) {
            throw "Target directory '$TargetDir' already exists and is not an Agent-Eye repository. Specify a clean path with -InstallDir <path>."
        }
    }

    $parentDir = Split-Path -Parent $TargetDir
    if (-not [string]::IsNullOrWhiteSpace($parentDir) -and (-not (Test-Path -LiteralPath $parentDir))) {
        New-Item -ItemType Directory -Path $parentDir -Force | Out-Null
    }

    if ($gitCmd) {
        Write-Host "  Cloning $script:RepoGitUrl into $TargetDir..." -ForegroundColor Cyan
        $prevEap = $ErrorActionPreference
        try {
            $ErrorActionPreference = "Continue"
            & $gitCmd.Source clone --depth 1 $script:RepoGitUrl $TargetDir
            $gitExit = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $prevEap
        }
        if (($gitExit -eq 0) -and (Test-Path -LiteralPath $existingPyproject -PathType Leaf)) {
            return $TargetDir
        }
        Write-Warning "git clone failed (exit code $gitExit). Falling back to GitHub main.zip archive..."
        if (Test-Path -LiteralPath $TargetDir) {
            $leftover = @(Get-ChildItem -LiteralPath $TargetDir -Force -ErrorAction SilentlyContinue)
            if ($leftover.Count -eq 0) {
                Remove-Item -LiteralPath $TargetDir -Force -ErrorAction SilentlyContinue
            }
        }
    }

    Write-Host "  Downloading $script:RepoZipUrl..." -ForegroundColor Cyan
    Enable-Tls12
    $guid = [System.Guid]::NewGuid().ToString("N")
    $zipPath = Join-Path $env:TEMP "agent-eye-$guid.zip"
    $extractRoot = Join-Path $env:TEMP "agent-eye-extract-$guid"

    $prevProgress = $ProgressPreference
    try {
        $ProgressPreference = "SilentlyContinue"
        if ($PSVersionTable.PSVersion.Major -lt 6) {
            Invoke-WebRequest -Uri $script:RepoZipUrl -OutFile $zipPath -UseBasicParsing
        } else {
            Invoke-WebRequest -Uri $script:RepoZipUrl -OutFile $zipPath
        }
        Expand-Archive -LiteralPath $zipPath -DestinationPath $extractRoot -Force

        $extractedRepo = Get-ChildItem -LiteralPath $extractRoot -Directory | Where-Object {
            Test-Path -LiteralPath (Join-Path $_.FullName "pyproject.toml") -PathType Leaf
        } | Select-Object -First 1

        if ($null -eq $extractedRepo) {
            throw "Downloaded archive did not contain pyproject.toml."
        }

        if (Test-Path -LiteralPath $TargetDir) {
            Remove-Item -LiteralPath $TargetDir -Force -ErrorAction SilentlyContinue
        }

        $srcRoot = [System.IO.Path]::GetPathRoot($extractedRepo.FullName)
        $dstRoot = [System.IO.Path]::GetPathRoot([System.IO.Path]::GetFullPath($TargetDir))
        if ([string]::Equals($srcRoot, $dstRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            Move-Item -LiteralPath $extractedRepo.FullName -Destination $TargetDir
        } else {
            New-Item -ItemType Directory -Path $TargetDir -Force | Out-Null
            Copy-Item -Path (Join-Path $extractedRepo.FullName "*") -Destination $TargetDir -Recurse -Force
        }
    } finally {
        $ProgressPreference = $prevProgress
        if (Test-Path -LiteralPath $zipPath) {
            Remove-Item -LiteralPath $zipPath -Force -ErrorAction SilentlyContinue
        }
        if (Test-Path -LiteralPath $extractRoot) {
            Remove-Item -LiteralPath $extractRoot -Recurse -Force -ErrorAction SilentlyContinue
        }
    }

    if (-not (Test-Path -LiteralPath $existingPyproject -PathType Leaf)) {
        throw "Failed to extract Agent-Eye repository into $TargetDir."
    }

    Write-Host "  Extracted repository -> $TargetDir" -ForegroundColor Green
    return $TargetDir
}

function Invoke-InstallerMain {
    param(
        [string]$InvocationScriptPath = "",
        [switch]$AllAgents,
        [switch]$Dev,
        [switch]$NoDaemon,
        [string]$InstallDir = "",
        [switch]$SkipVerify,
        [switch]$DryRun
    )

    $isRemote = Test-IsRemoteBootstrapNeeded -ScriptPath $InvocationScriptPath
    $isInteractiveIex = [string]::IsNullOrWhiteSpace($InvocationScriptPath)

    Write-Host ""
    Write-Host "=== Agent-Eye (antigravity-human-control) v3.0.0 Zero-Friction Installer ===" -ForegroundColor Cyan
    if ($DryRun) {
        Write-Host "[DryRun Mode] No files, environments, junctions, or system state will be modified." -ForegroundColor Yellow
    }

    # Step 0: Resolve / bootstrap repository directory
    if ($isRemote) {
        $targetDir = Resolve-InstallDir -InstallDir $InstallDir
        Write-Host "[0/5] Remote execution detected -> target directory: $targetDir" -ForegroundColor Cyan
        $repoRoot = Invoke-RemoteBootstrap -TargetDir $targetDir -DryRun:$DryRun
    } else {
        $repoRoot = Split-Path -Parent $InvocationScriptPath
        Write-Host "[0/5] Local repository detected -> $repoRoot" -ForegroundColor Cyan
    }

    if (-not $DryRun) {
        Set-Location -LiteralPath $repoRoot
    }

    # Step 1: Detect Python 3.10+ / uv toolchain or bootstrap uv (zero Admin)
    Write-Host "[1/5] Detecting Python 3.10+ / uv toolchain & setting up .venv..." -ForegroundColor Cyan
    $pkgSpec = if ($Dev) { ".[dev]" } else { "." }
    $venvDir = Join-Path $repoRoot ".venv"
    $venvPy = Join-Path $venvDir "Scripts\python.exe"

    $uvPath = Find-UvCommand
    $sysPython = $null
    $toolchainMode = ""
    $toolchainSummary = ""

    if ($uvPath) {
        $toolchainMode = "uv"
        $toolchainSummary = "uv ($uvPath)"
        Write-Host "  Detected uv: $uvPath" -ForegroundColor Green
    } else {
        $sysPython = Find-SystemPython
        if ($null -ne $sysPython) {
            $toolchainMode = "python"
            $toolchainSummary = "Python $($sysPython.Version) [$($sysPython.Source)] ($($sysPython.Executable))"
            Write-Host "  Detected $toolchainSummary" -ForegroundColor Green
        } else {
            Write-Host "  Neither uv nor a valid system Python 3.10+ was detected (WindowsApps stubs rejected)." -ForegroundColor Yellow
            $uvBootstrap = Ensure-UvToolchain -DryRun:$DryRun
            if ($uvBootstrap.Available) {
                $uvPath = $uvBootstrap.Path
                $toolchainMode = "uv-bootstrapped"
                $toolchainSummary = "uv (auto-bootstrapped: $uvPath) -> Python 3.12"
            } elseif ($DryRun) {
                $toolchainMode = "uv-dryrun"
                $toolchainSummary = "uv (would auto-bootstrap -> Python 3.12)"
            } else {
                Show-PythonFallbackInstructions -Reason $uvBootstrap.Error
                if ($isInteractiveIex) {
                    throw "Python 3.10+ or uv is required to install Agent-Eye. Follow the instructions above."
                }
                exit 1
            }
        }
    }

    if ($DryRun) {
        if ($toolchainMode -like "uv*") {
            Write-Host "  [DryRun] Would create/verify $venvDir via uv venv (Python 3.12) and run: uv pip install -e $pkgSpec" -ForegroundColor Yellow
        } else {
            Write-Host "  [DryRun] Would create/verify $venvDir via '$($sysPython.Executable) -m venv .venv' and install -e $pkgSpec" -ForegroundColor Yellow
        }
    } else {
        $needsVenv = $true
        if (Test-Path -LiteralPath $venvDir) {
            if (Test-ValidPython -PythonPath $venvPy) {
                $needsVenv = $false
                Write-Host "  Reusing existing valid virtual environment: $venvDir" -ForegroundColor Green
            } else {
                Write-Warning "Existing .venv appears incomplete or corrupted. Recreating $venvDir..."
                Remove-Item -LiteralPath $venvDir -Recurse -Force
            }
        }

        if ($toolchainMode -like "uv*") {
            if ($needsVenv) {
                $prevEap = $ErrorActionPreference
                try {
                    $ErrorActionPreference = "Continue"
                    & $uvPath venv .venv --python 3.12
                    $venvExit = $LASTEXITCODE
                    if ($venvExit -ne 0) {
                        Write-Warning "Could not provision Python 3.12 via uv; falling back to available Python >= 3.10..."
                        & $uvPath venv .venv --python ">=3.10"
                        $venvExit = $LASTEXITCODE
                    }
                } finally {
                    $ErrorActionPreference = $prevEap
                }
                if ($venvExit -ne 0) {
                    throw "uv failed to create .venv (exit code $venvExit)."
                }
            }

            & $uvPath pip install --python $venvPy -e $pkgSpec
            if ($LASTEXITCODE -ne 0) {
                throw "uv pip install failed with exit code $LASTEXITCODE."
            }
        } else {
            if ($needsVenv) {
                & $sysPython.Executable -m venv .venv
                if ($LASTEXITCODE -ne 0) {
                    throw "Failed to create virtual environment using $($sysPython.Executable) (exit code $LASTEXITCODE)."
                }
            }
            & $venvPy -m pip install --upgrade pip
            if ($LASTEXITCODE -ne 0) {
                Write-Warning "pip self-upgrade returned exit code $LASTEXITCODE; continuing with bundled pip."
            }
            & $venvPy -m pip install -e $pkgSpec
            if ($LASTEXITCODE -ne 0) {
                throw "pip install -e $pkgSpec failed with exit code $LASTEXITCODE."
            }
        }
    }

    # Step 2: Integrity-isolated local state & session key
    Write-Host "[2/5] Initializing integrity-isolated local state & session key..." -ForegroundColor Cyan
    $stateDir = Join-Path $env:LOCALAPPDATA "AntigravityControl"
    $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator
    )
    $integrityTag = if ($isAdmin) { "high" } else { "medium" }
    $keyPath = Join-Path $stateDir "session_$integrityTag.key"

    if ($DryRun) {
        Write-Host "  [DryRun] Would ensure state dir: $stateDir" -ForegroundColor Yellow
        Write-Host "  [DryRun] Would initialize integrity-scoped key: $keyPath (integrity: $integrityTag)" -ForegroundColor Yellow
    } else {
        if (-not (Test-Path -LiteralPath $stateDir)) {
            New-Item -ItemType Directory -Path $stateDir -Force | Out-Null
        }
        $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
        if (Test-Path -LiteralPath $keyPath) {
            $existing = ([System.IO.File]::ReadAllText($keyPath)).Trim([char]0xFEFF, [char]0x20, [char]0x0D, [char]0x0A)
            if ($existing.Length -ge 32) {
                [System.IO.File]::WriteAllText($keyPath, $existing, $utf8NoBom)
            } else {
                Remove-Item -LiteralPath $keyPath -Force
            }
        }
        if (-not (Test-Path -LiteralPath $keyPath)) {
            $bytes = New-Object byte[] 32
            $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
            try {
                $rng.GetBytes($bytes)
            } finally {
                if ($rng -is [System.IDisposable]) {
                    $rng.Dispose()
                }
            }
            $hex = -join ($bytes | ForEach-Object { $_.ToString("x2") })
            [System.IO.File]::WriteAllText($keyPath, $hex, $utf8NoBom)
            if ($isAdmin) {
                & icacls $keyPath /inheritance:r /grant:r "*S-1-5-32-544:(R,W)" /grant:r "*S-1-5-18:(F)" | Out-Null
            } elseif ($env:USERNAME) {
                & icacls $keyPath /inheritance:r /grant:r "$($env:USERNAME):(R,W)" | Out-Null
            }
        }
        Write-Host "  Session key ready -> $keyPath ($integrityTag integrity)" -ForegroundColor Green
    }

    # Step 3: Multi-agent skill Directory Junctions
    Write-Host "[3/5] Linking skill into multi-agent skill directories (Junction)..." -ForegroundColor Cyan
    $targets = @(
        (Join-Path $env:USERPROFILE ".gemini\config\skills\$script:SkillName"),
        (Join-Path $env:USERPROFILE ".agents\skills\$script:SkillName")
    )
    $claudeDir = Join-Path $env:USERPROFILE ".claude"
    if ($AllAgents -or (Test-Path -LiteralPath $claudeDir)) {
        $targets += (Join-Path $claudeDir "skills\$script:SkillName")
    }

    foreach ($target in $targets) {
        if ($DryRun) {
            Write-Host "  [DryRun] Would link junction -> $target (target: $repoRoot)" -ForegroundColor Yellow
            continue
        }
        $parent = Split-Path -Parent $target
        if (-not (Test-Path -LiteralPath $parent)) {
            New-Item -ItemType Directory -Path $parent -Force | Out-Null
        }
        $existingItem = Get-Item -LiteralPath $target -Force -ErrorAction SilentlyContinue
        if ($null -ne $existingItem) {
            if ($existingItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
                [System.IO.Directory]::Delete($target, $false)
            } else {
                Write-Warning "Skipping existing non-junction directory: $target"
                continue
            }
        }
        New-Item -ItemType Junction -Path $target -Target $repoRoot | Out-Null
        Write-Host "  Linked -> $target" -ForegroundColor Green
    }

    # Step 4: Warm Daemon
    if ($NoDaemon) {
        Write-Host "[4/5] Skipping Warm Daemon startup (-NoDaemon specified)." -ForegroundColor Yellow
    } elseif ($DryRun) {
        Write-Host "[4/5] [DryRun] Would restart Warm Daemon: .\.venv\Scripts\python.exe scripts\cli.py daemon restart" -ForegroundColor Yellow
    } else {
        Write-Host "[4/5] Starting Warm Daemon..." -ForegroundColor Cyan
        & $venvPy scripts\cli.py daemon restart | Out-Host
    }

    # Step 5: System Diagnostics (doctor)
    if ($SkipVerify) {
        Write-Host "[5/5] Skipping system diagnostics (-SkipVerify specified)." -ForegroundColor Yellow
    } elseif ($NoDaemon) {
        if ($DryRun) {
            Write-Host "[5/5] [DryRun] Would verify CLI/package imports without starting daemon (-NoDaemon)." -ForegroundColor Yellow
        } else {
            Write-Host "[5/5] Verifying installed package imports (daemon skipped via -NoDaemon)..." -ForegroundColor Cyan
            & $venvPy -c "import scripts.cli, scripts.fallback_router; print('Package verification OK (daemon skipped via -NoDaemon).')" | Out-Host
            if ($LASTEXITCODE -ne 0) {
                throw "Package import verification failed with exit code $LASTEXITCODE."
            }
        }
    } elseif ($DryRun) {
        Write-Host "[5/5] [DryRun] Would run diagnostics: .\.venv\Scripts\python.exe scripts\cli.py doctor" -ForegroundColor Yellow
    } else {
        Write-Host "[5/5] Running system diagnostics (doctor)..." -ForegroundColor Cyan
        & $venvPy scripts\cli.py doctor | Out-Host
    }

    # Helpful completion summary
    Write-Host ""
    if ($DryRun) {
        Write-Host "Dry-run complete! No files, environments, or system state were modified." -ForegroundColor Green
    } else {
        Write-Host "Installation complete! No Admin privileges required." -ForegroundColor Green
    }
    Write-Host "  Install Dir  : $repoRoot" -ForegroundColor Gray
    Write-Host "  Toolchain    : $toolchainSummary" -ForegroundColor Gray
    $mcpExe = Join-Path $repoRoot ".venv\Scripts\agent-eye.exe"
    $mcpExeJson = $mcpExe.Replace("\", "\\")
    Write-Host "  CLI Shim     : .\.venv\Scripts\antigravity-control.exe --help" -ForegroundColor Cyan
    Write-Host "  Tray Icon    : .\.venv\Scripts\pythonw.exe -m scripts.tray_icon" -ForegroundColor Cyan
    Write-Host "  Quick Check  : .\.venv\Scripts\antigravity-control.exe doctor" -ForegroundColor Cyan
    Write-Host "  MCP Server   : .\.venv\Scripts\agent-eye.exe mcp --mode full  (or --mode lazy)" -ForegroundColor Cyan
    Write-Host ""
    Write-Host "  MCP Config Snippet (Claude / Antigravity / Codex / Gemini):" -ForegroundColor Cyan
    Write-Host '    {' -ForegroundColor Gray
    Write-Host '      "mcpServers": {' -ForegroundColor Gray
    Write-Host '        "agent-eye": {' -ForegroundColor Gray
    Write-Host ('          "command": "' + $mcpExeJson + '",') -ForegroundColor Gray
    Write-Host '          "args": ["mcp", "--mode", "full"]' -ForegroundColor Gray
    Write-Host '        }' -ForegroundColor Gray
    Write-Host '      }' -ForegroundColor Gray
    Write-Host '    }' -ForegroundColor Gray
    Write-Host '  MCP Lazy Mode: replace "full" with "lazy" for deferred BM25 discovery (search_tools).' -ForegroundColor Gray
    Write-Host '  Policy Note  : --policy strict denies mutating/uncertain ops unless --approve-tools is passed.' -ForegroundColor Gray
    Write-Host '  Exit Codes   : 0=ok, 1=error, 2=human/UAC/policy, 3=stale/uncertain (v3.0.0).' -ForegroundColor Gray
    Write-Host ""
}

if (-not $LoadHelpersOnly) {
    Invoke-InstallerMain `
        -InvocationScriptPath $MyInvocation.MyCommand.Path `
        -AllAgents:$AllAgents `
        -Dev:$Dev `
        -NoDaemon:$NoDaemon `
        -InstallDir $InstallDir `
        -SkipVerify:$SkipVerify `
        -DryRun:$DryRun
}
