<#
.SYNOPSIS
  Upgrade one shared SCF package and synchronize one or more WSL daemons.
.EXAMPLE
  .\upgrade-scf-shared.ps1 -PackageDir /home/unlimitedtsar/scf-build/package
.EXAMPLE
  .\upgrade-scf-shared.ps1 -PackageDir /home/me/scf-package -Distros Ubuntu -SharedWindowsRoot E:\tools\codex-scf
#>
param(
    [string] $PackageDir,
    [switch] $MigrateCurrentOnly,
    [string] $SharedWindowsRoot = 'D:\wsl\codex-scf',
    [string[]] $Distros,
    # Compatibility option. When supplied, it must agree with wslpath in every distro.
    [string] $SharedWslRoot
)

$ErrorActionPreference = 'Stop'
$distrosSpecified = $PSBoundParameters.ContainsKey('Distros')
if ($MigrateCurrentOnly -and $PackageDir) {
    throw 'Use -PackageDir or -MigrateCurrentOnly, not both.'
}
if (-not $MigrateCurrentOnly -and ($PackageDir -notmatch '^/')) {
    throw 'Provide the staged package as an absolute WSL path with -PackageDir.'
}
if ($distrosSpecified) {
    if ($Distros.Count -eq 0) {
        throw 'Specify at least one WSL distro with -Distros.'
    }
    $seenDistros = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($distro in $Distros) {
        if ($distro -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]*$' -or -not $seenDistros.Add($distro)) {
            throw "Invalid or repeated WSL distro name: $distro"
        }
    }
}
if ($SharedWindowsRoot -notmatch '^[A-Za-z]:[\\/]') {
    throw 'SharedWindowsRoot must be an absolute path on a Windows drive.'
}
if (-not (Test-Path -LiteralPath $SharedWindowsRoot -PathType Container)) {
    throw "Shared package root does not exist: $SharedWindowsRoot"
}
$SharedWindowsRoot = (Resolve-Path -LiteralPath $SharedWindowsRoot).Path
if ($PSScriptRoot -notmatch '^[A-Za-z]:[\\/]') {
    throw 'Run this script from a Windows drive accessible to every selected WSL distro.'
}
foreach ($name in @('install-scf-shared-package.sh', 'scf-upgrade-distro.sh')) {
    if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot $name) -PathType Leaf)) {
        throw "Missing upgrade component: $name"
    }
}

function Invoke-Distro([string] $distro, [string[]] $arguments) {
    # Windows PowerShell can promote a native command's stderr to a terminating
    # error when the script uses Stop. Capture it and report the exit code below.
    $ErrorActionPreference = 'Continue'
    $output = & wsl.exe -d $distro -- @arguments 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "$distro`: $($output -join [Environment]::NewLine)"
    }
    return ($output -join [Environment]::NewLine).Trim()
}

function Resolve-WslPath([string] $distro, [string] $windowsPath) {
    # Preserve the drive separator through the Windows native-command bridge.
    $portablePath = $windowsPath.Replace('\', '/')
    $mapped = Invoke-Distro $distro @('wslpath', '-u', $portablePath)
    if ($mapped -notmatch '^/[^\r\n]*$') {
        throw "$distro`: wslpath did not return one absolute Linux path for $windowsPath"
    }
    return $mapped.TrimEnd('/')
}

$roots = @{}
$helpers = @{}
$installers = @{}

function Invoke-Helper([string] $distro, [string] $action) {
    Invoke-Distro $distro @('env', "SCF_SHARED_ROOT=$($roots[$distro])", 'bash', $helpers[$distro], $action)
}

function Assert-EnrolledDistros {
    $registryPath = Join-Path $SharedWindowsRoot 'config\managed-distros.json'
    if (-not (Test-Path -LiteralPath $registryPath -PathType Leaf)) {
        throw "Missing managed-distros registry at $registryPath. Run the shared bootstrap to enroll all distros before upgrading."
    }
    $registryFile = Get-Item -LiteralPath $registryPath -Force
    if (([int] $registryFile.Attributes -band [int] [IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw 'Managed-distros registry must be a regular file, not a link.'
    }
    $registry = Get-Content -LiteralPath $registryPath -Raw | ConvertFrom-Json
    if ($null -eq $registry -or $registry.schema -ne 1 -or $registry.distros -isnot [array]) {
        throw 'Managed-distros registry has an unsupported schema.'
    }
    $enrolled = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
    foreach ($name in $registry.distros) {
        if ($name -isnot [string] -or $name -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]*$' -or
            -not $enrolled.Add($name)) {
            throw 'Managed-distros registry contains an invalid or repeated distro name.'
        }
    }
    if ($enrolled.Count -eq 0) {
        throw 'Managed-distros registry is empty; run the shared bootstrap before upgrading.'
    }
    if (-not $distrosSpecified) {
        $script:Distros = @($registry.distros)
        return
    }
    if ($enrolled.Count -ne $Distros.Count) {
        throw "Upgrade distro set differs from managed-distros registry. Enrolled: $($registry.distros -join ', '); requested: $($Distros -join ', ')."
    }
    foreach ($distro in $Distros) {
        if (-not $enrolled.Contains($distro)) {
            throw "Upgrade distro set differs from managed-distros registry. Enrolled: $($registry.distros -join ', '); requested: $($Distros -join ', ')."
        }
    }
}

$lockPath = Join-Path $SharedWindowsRoot '.upgrade.lock'
$gatePath = Join-Path $SharedWindowsRoot '.upgrade-in-progress'
$lock = $null
$gateCreated = $false
$token = [guid]::NewGuid().ToString('N')
function Assert-UpgradeGate {
    if (-not (Test-Path -LiteralPath $gatePath -PathType Leaf)) {
        throw 'Shared upgrade gate disappeared before the transaction completed.'
    }
    $gateFile = Get-Item -LiteralPath $gatePath -Force
    if (([int] $gateFile.Attributes -band [int] [IO.FileAttributes]::ReparsePoint) -ne 0 -or
        [IO.File]::ReadAllText($gatePath).Trim() -cne $token) {
        throw 'Shared upgrade gate changed unexpectedly; refusing to continue.'
    }
}
try {
    # Deny another orchestrator transaction until this one has been verified.
    $lock = [System.IO.File]::Open($lockPath,
        [System.IO.FileMode]::OpenOrCreate,
        [System.IO.FileAccess]::ReadWrite,
        [System.IO.FileShare]::None)

    Assert-EnrolledDistros

    foreach ($distro in $Distros) {
        # Ask each distro: automount prefixes need not be /mnt or identical.
        $roots[$distro] = Resolve-WslPath $distro $SharedWindowsRoot
        $scriptDir = Resolve-WslPath $distro $PSScriptRoot
        if ($SharedWslRoot -and $SharedWslRoot.TrimEnd('/') -ne $roots[$distro]) {
            throw "$distro`: -SharedWslRoot disagrees with the Windows path mapped by wslpath. Use -SharedWindowsRoot alone."
        }
        $helpers[$distro] = "$scriptDir/scf-upgrade-distro.sh"
        $installers[$distro] = "$scriptDir/install-scf-shared-package.sh"
    }

    # While this gate exists, launchers refuse new sessions. The installer
    # accepts only this transaction's token after obtaining its own flock.
    $gateStream = [IO.File]::Open($gatePath,
        [IO.FileMode]::CreateNew,
        [IO.FileAccess]::Write,
        [IO.FileShare]::None)
    $gateCreated = $true
    try {
        $gateBytes = [Text.Encoding]::ASCII.GetBytes("$token`n")
        $gateStream.Write($gateBytes, 0, $gateBytes.Length)
        $gateStream.Flush($true)
    }
    finally { $gateStream.Dispose() }

    # A direct package installer may have begun before this gate was written.
    # Wait for its shared flock; any later installer will see the gate and stop.
    Invoke-Helper $Distros[0] 'wait-install-lock' | Out-Host
    foreach ($distro in $Distros) {
        Invoke-Helper $distro 'preflight' | Out-Host
    }
    Assert-UpgradeGate
    $leader = $Distros[0]
    $previousVersion = Invoke-Helper $leader 'selected-version'
    $selectorChanged = $false
    try {
        # A one-time physical pkg migration is done only with both distros idle.
        Invoke-Distro $leader @('env', "SCF_SHARED_ROOT=$($roots[$leader])", "SCF_UPGRADE_TOKEN=$token", 'bash', $installers[$leader], '--migrate-current-idle') | Out-Host
        $selectorChanged = $true
        if (-not $MigrateCurrentOnly) {
            Invoke-Distro $leader @('env', "SCF_SHARED_ROOT=$($roots[$leader])", "SCF_UPGRADE_TOKEN=$token", 'bash', $installers[$leader], $PackageDir) | Out-Host
            # Update package copies while both daemons are still stopped.
            foreach ($distro in $Distros) {
                Invoke-Helper $distro 'install-daemon' | Out-Host
            }
        }
        foreach ($distro in $Distros) {
            Invoke-Helper $distro 'start-verify' | Out-Host
        }
        Assert-UpgradeGate
        $selectedVersion = Invoke-Helper $leader 'selected-version'
        Write-Host "Shared SCF upgrade complete in $($Distros.Count) distro(s): $selectedVersion"
    }
    catch {
        $upgradeFailure = $_
        if (-not $selectorChanged) { throw }
        $recoveryErrors = @()
        # Stop any daemon started by this transaction before restoring the
        # previous package. A failed stop is reported, never silently ignored.
        foreach ($distro in $Distros) {
            try {
                Invoke-Helper $distro 'stop-daemon' | Out-Host
            }
            catch { $recoveryErrors += "$distro stop: $_" }
        }
        try {
            Invoke-Distro $leader @('env', "SCF_SHARED_ROOT=$($roots[$leader])", "SCF_UPGRADE_TOKEN=$token", 'bash', $installers[$leader], '--select-release', $previousVersion) | Out-Host
        }
        catch { $recoveryErrors += "shared package selection: $_" }
        if ($recoveryErrors.Count -eq 0) {
            foreach ($distro in $Distros) {
                try {
                    Invoke-Helper $distro 'install-daemon' | Out-Host
                    Invoke-Helper $distro 'start-verify' | Out-Host
                }
                catch { $recoveryErrors += "$distro daemon recovery: $_" }
            }
        }
        if ($recoveryErrors.Count -gt 0) {
            throw "Upgrade failed: $upgradeFailure`nRollback incomplete: $($recoveryErrors -join '; ')"
        }
        throw "Upgrade failed and all $($Distros.Count) daemon(s) were restored to $previousVersion`: $upgradeFailure"
    }
}
finally {
    try {
        if ($gateCreated) {
            Assert-UpgradeGate
            Remove-Item -LiteralPath $gatePath -Force
        }
    }
    finally {
        if ($null -ne $lock) { $lock.Dispose() }
    }
}
