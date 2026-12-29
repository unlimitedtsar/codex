<#
.SYNOPSIS
  First-install or onboard 1..N explicitly selected WSL distros to one SCF package.
.EXAMPLE
  .\bootstrap-scf-shared.ps1 -Distros Ubuntu-22.04,ubuntu -SharedWindowsRoot D:\wsl\codex-scf -PackageDir /home/me/scf-package -Provider local4321 -Model ministral-local
.EXAMPLE
  .\bootstrap-scf-shared.ps1 -Distros NewUbuntu -SharedWindowsRoot D:\wsl\codex-scf -Provider local4321 -Model ministral-local
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)] [string[]] $Distros,
    [Parameter(Mandatory = $true)] [string] $Model,
    [Parameter(Mandatory = $true)]
    [ValidateSet('local4321', 'gpt_api', 'gemini_api', 'deepseek_api')]
    [string] $Provider,
    [string] $SharedWindowsRoot = 'D:\wsl\codex-scf',
    [string] $PackageDir,
    [switch] $EnrollExisting
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$completed = [System.Collections.Generic.List[string]]::new()

function Invoke-Wsl([string] $Distro, [string[]] $Arguments, [switch] $Root) {
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        if ($Root) {
            $output = & wsl.exe -d $Distro -u root -- @Arguments 2>&1
        } else {
            $output = & wsl.exe -d $Distro -- @Arguments 2>&1
        }
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousPreference
    }
    if ($exitCode -ne 0) {
        throw "WSL distro '$Distro' failed ($exitCode): $($output -join [Environment]::NewLine)"
    }
    return ($output -join [Environment]::NewLine).Trim()
}

function Convert-ToWslPath([string] $Distro, [string] $WindowsPath) {
    # wsl.exe can consume backslashes in native arguments before wslpath sees
    # them. A drive path with forward slashes survives the Windows/WSL bridge.
    $portablePath = $WindowsPath.Replace('\', '/')
    $mapped = Invoke-Wsl $Distro @('wslpath', '-u', $portablePath)
    if ($mapped -notmatch '^/[^\r\n]+$') {
        throw "Invalid WSL path mapping in '$Distro' for $WindowsPath"
    }
    $roundTrip = Invoke-Wsl $Distro @('wslpath', '-w', $mapped)
    $expected = [System.IO.Path]::GetFullPath($WindowsPath).TrimEnd('\')
    $actual = [System.IO.Path]::GetFullPath($roundTrip).TrimEnd('\')
    if ($actual -ine $expected) {
        throw "Windows/WSL path mapping mismatch in '$Distro': $actual is not $expected"
    }
    return $mapped
}

if ($Distros.Count -eq 0 -or @($Distros | Where-Object { $_ -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$' }).Count -gt 0) {
    throw 'Specify one or more explicit, valid WSL distro names with -Distros.'
}
if (@($Distros | Sort-Object -Unique).Count -ne $Distros.Count) {
    throw 'Duplicate WSL distro names are not allowed.'
}
if ([string]::IsNullOrWhiteSpace($Model) -or $Model.Length -gt 200 -or $Model -match '[\x00-\x1f\x7f]') {
    throw 'Provide a nonempty model name without control characters.'
}
if ($SharedWindowsRoot -notmatch '^[A-Za-z]:\\[^\\]') {
    throw 'SharedWindowsRoot must be a Windows drive path below the drive root.'
}
if ($PackageDir -and $PackageDir -notmatch '^/[^\r\n]+$') {
    throw 'PackageDir must be an absolute WSL path visible in the first distro.'
}
if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
    throw 'wsl.exe is unavailable. Run this script from Windows PowerShell with WSL installed.'
}

$sharedWindows = [System.IO.Path]::GetFullPath($SharedWindowsRoot).TrimEnd('\')
$scriptWindows = [System.IO.Path]::GetFullPath($PSScriptRoot).TrimEnd('\')
if ($sharedWindows -ieq [System.IO.Path]::GetPathRoot($sharedWindows).TrimEnd('\')) {
    throw 'SharedWindowsRoot cannot be a drive root.'
}
if (-not (Test-Path -LiteralPath (Join-Path $scriptWindows 'bootstrap-scf-distro.sh') -PathType Leaf) -or
    -not (Test-Path -LiteralPath (Join-Path $scriptWindows 'install-scf-shared-package.sh') -PathType Leaf)) {
    throw 'Bootstrap helper or shared package installer is missing from the cloned repository.'
}
if (-not (Test-Path -LiteralPath $sharedWindows)) {
    New-Item -ItemType Directory -Path $sharedWindows -Force | Out-Null
}
$sharedItem = Get-Item -LiteralPath $sharedWindows -Force
if (-not $sharedItem.PSIsContainer -or ($sharedItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
    throw 'SharedWindowsRoot must be a real directory, not a link or reparse point.'
}
$configWindows = Join-Path $sharedWindows 'config'
if ((Test-Path -LiteralPath $configWindows) -and
    ((Get-Item -LiteralPath $configWindows -Force).Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
    throw 'Refusing a linked shared config directory.'
}
$lockPath = Join-Path $sharedWindows '.upgrade.lock'
if ((Test-Path -LiteralPath $lockPath) -and
    ((Get-Item -LiteralPath $lockPath -Force).Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
    throw 'Refusing a linked upgrade lock.'
}
$lock = [System.IO.File]::Open($lockPath, [System.IO.FileMode]::OpenOrCreate,
    [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
if (Test-Path -LiteralPath (Join-Path $sharedWindows '.upgrade-in-progress')) {
    $lock.Dispose()
    throw 'A shared package upgrade is in progress or needs recovery; bootstrap is blocked.'
}
$registryPath = Join-Path $sharedWindows 'config\managed-distros.json'
$previousDistros = @()
if (Test-Path -LiteralPath $registryPath) {
    if ((Get-Item -LiteralPath $registryPath -Force).Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
        $lock.Dispose()
        throw 'Refusing a linked managed-distros registry.'
    }
    try {
        $registry = Get-Content -LiteralPath $registryPath -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop
        if ($registry.schema -ne 1 -or $registry.distros -isnot [array] -or $registry.distros.Count -eq 0) {
            throw 'Invalid managed-distros schema.'
        }
        $previousDistros = @($registry.distros)
        if (@($previousDistros | Where-Object { $_ -isnot [string] -or $_ -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$' }).Count -gt 0 -or
            @($previousDistros | Sort-Object -Unique).Count -ne $previousDistros.Count) {
            throw 'Invalid or duplicate managed distro names.'
        }
    } catch {
        $lock.Dispose()
        throw "Invalid managed-distros registry: $_"
    }
}

$mapped = @{}
try {
    # Validate every selected distro before writing inside any one distro.
    foreach ($distro in $Distros) {
        $rootWsl = Convert-ToWslPath $distro $sharedWindows
        $repoWsl = Convert-ToWslPath $distro $scriptWindows
        $mapped[$distro] = @{ Root = $rootWsl; Repo = $repoWsl }
        Invoke-Wsl $distro @('bash', "$repoWsl/bootstrap-scf-distro.sh", 'preflight', $rootWsl, $repoWsl) | Out-Host
    }
    foreach ($distro in $previousDistros) {
        if ($distro -in $Distros) { continue }
        $mapped[$distro] = @{
            Root = Convert-ToWslPath $distro $sharedWindows
            Repo = Convert-ToWslPath $distro $scriptWindows
        }
        Invoke-Wsl $distro @('bash', "$($mapped[$distro].Repo)/bootstrap-scf-distro.sh", 'verify',
            $mapped[$distro].Root, $mapped[$distro].Repo) | Out-Host
    }
    $primary = $Distros[0]
    $primaryRoot = $mapped[$primary].Root
    $primaryRepo = $mapped[$primary].Repo
    if (-not (Test-Path -LiteralPath $registryPath) -and -not $PackageDir -and -not $EnrollExisting) {
        throw 'Existing shared package has no enrollment registry. Rerun with -EnrollExisting and list ALL distros already using it.'
    }
    if ($EnrollExisting -and -not (Test-Path -LiteralPath $registryPath)) {
        # This can detect managed installations with /etc metadata, but cannot
        # prove absence of older launchers that predate it. The operator must
        # still explicitly list every legacy distro that shares this root.
        $known = @(& wsl.exe --list --quiet | ForEach-Object { ([string]$_).Trim([char]0).Trim() } | Where-Object { $_ })
        if ($LASTEXITCODE -ne 0) { throw 'Could not enumerate WSL distros for legacy enrollment.' }
        foreach ($candidate in $known) {
            if ($candidate -in $Distros) { continue }
            $null = & wsl.exe -d $candidate -- test -f /etc/codex-scf/shared-root 2>$null
            if ($LASTEXITCODE -ne 0) { continue }
            $candidateRoot = Invoke-Wsl $candidate @('cat', '/etc/codex-scf/shared-root')
            if ($candidateRoot -notmatch '^/[^\r\n]+$') { continue }
            $candidateWindows = Invoke-Wsl $candidate @('wslpath', '-w', $candidateRoot)
            if ([System.IO.Path]::GetFullPath($candidateWindows).TrimEnd('\') -ieq $sharedWindows) {
                throw "Distro '$candidate' already uses this shared root but was omitted from -Distros."
            }
        }
    }
    if ($PackageDir) {
        # Installing into an already selected package is an upgrade, not a bootstrap.
        $existing = & wsl.exe -d $primary -- test -e "$primaryRoot/pkg"
        if ($LASTEXITCODE -eq 0) {
            throw 'A shared package already exists. Use upgrade-scf-shared.ps1 for package changes, or omit -PackageDir to add a distro.'
        }
        Invoke-Wsl $primary @('env', "SCF_SHARED_ROOT=$primaryRoot", 'bash', "$primaryRepo/install-scf-shared-package.sh", $PackageDir) | Out-Host
        $completed.Add('shared package installed')
    } else {
        Invoke-Wsl $primary @('test', '-x', "$primaryRoot/pkg/bin/codex") | Out-Null
    }
    foreach ($distro in $Distros) {
        $rootWsl = $mapped[$distro].Root
        $repoWsl = $mapped[$distro].Repo
        Invoke-Wsl $distro @('bash', "$repoWsl/bootstrap-scf-distro.sh", 'system', $rootWsl, $repoWsl) -Root | Out-Host
        $completed.Add("$distro system launcher")
        Invoke-Wsl $distro @('bash', "$repoWsl/bootstrap-scf-distro.sh", 'user', $rootWsl, $repoWsl, $Model, $Provider) | Out-Host
        $completed.Add("$distro user configuration")
        Invoke-Wsl $distro @('bash', "$repoWsl/bootstrap-scf-distro.sh", 'daemon', $rootWsl, $repoWsl) | Out-Host
        $completed.Add("$distro persistent daemon")
    }
    # Existing registry members must also be healthy before a newly enrolled
    # distro can be added; otherwise a later upgrade would skip a stale member.
    foreach ($distro in @($previousDistros + $Distros | Sort-Object -Unique)) {
        if (-not $mapped.ContainsKey($distro)) {
            $mapped[$distro] = @{
                Root = Convert-ToWslPath $distro $sharedWindows
                Repo = Convert-ToWslPath $distro $scriptWindows
            }
        }
        Invoke-Wsl $distro @('bash', "$($mapped[$distro].Repo)/bootstrap-scf-distro.sh", 'verify',
            $mapped[$distro].Root, $mapped[$distro].Repo) | Out-Host
    }
    if (-not (Test-Path -LiteralPath $configWindows)) {
        New-Item -ItemType Directory -Path $configWindows | Out-Null
    }
    if ((Get-Item -LiteralPath $configWindows -Force).Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
        throw 'Refusing a linked shared config directory.'
    }
    $enrolled = @($previousDistros + $Distros | Sort-Object -Unique)
    $record = @{ schema = 1; distros = $enrolled } | ConvertTo-Json -Depth 3
    $temporaryRegistry = Join-Path $configWindows ('.managed-distros.' + [guid]::NewGuid().ToString('N') + '.tmp')
    try {
        [System.IO.File]::WriteAllText($temporaryRegistry, "$record`n", [System.Text.UTF8Encoding]::new($false))
        if (Test-Path -LiteralPath $registryPath) {
            $backupRegistry = Join-Path $configWindows ('managed-distros.' + [guid]::NewGuid().ToString('N') + '.bak')
            [System.IO.File]::Replace($temporaryRegistry, $registryPath, $backupRegistry)
        } else {
            [System.IO.File]::Move($temporaryRegistry, $registryPath)
        }
    } finally {
        if (Test-Path -LiteralPath $temporaryRegistry) { Remove-Item -LiteralPath $temporaryRegistry -Force }
    }
    $completed.Add('managed-distros registry')
    Write-Host "SCF bootstrap complete for $($Distros -join ', '). Shared package: $sharedWindows"
    Write-Host 'Add each distro credential only to its own ~/.config/codex-scf/local.env; no secret was written to the shared drive.'
} catch {
    $done = if ($completed.Count) { $completed -join ', ' } else { 'none' }
    throw "Bootstrap stopped; completed steps: $done. Existing package, backups and local credentials were retained. Rerun the same command after fixing the error. Cause: $_"
} finally {
    $lock.Dispose()
}
