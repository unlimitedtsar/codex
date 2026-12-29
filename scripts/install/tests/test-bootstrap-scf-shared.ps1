$ErrorActionPreference = 'Stop'
$bootstrap = Join-Path (Split-Path $PSScriptRoot -Parent) 'bootstrap-scf-shared.ps1'
$global:ScfTestCalls = [System.Collections.Generic.List[string]]::new()
$global:ScfTestPathMap = @{}
$global:ScfTestSelectedPackage = $false

function wsl.exe {
    $parts = @($args)
    $global:ScfTestCalls.Add(($parts -join '|'))
    $global:LASTEXITCODE = 0
    $command = [string]$parts[2]
    if ($parts[2] -eq '-u') { $command = [string]$parts[4] }
    if ($command -eq 'wslpath') {
        $offset = if ($parts[2] -eq '-u') { 4 } else { 2 }
        if ($parts[$offset + 1] -eq '-u') {
            $windows = [string]$parts[$offset + 2]
            $mapped = '/mock/' + $global:ScfTestPathMap.Count
            $global:ScfTestPathMap[$mapped] = $windows
            return $mapped
        }
        return $global:ScfTestPathMap[[string]$parts[$offset + 2]]
    }
    if ($command -eq 'test' -and $parts[3] -eq '-e') {
        $global:LASTEXITCODE = if ($global:ScfTestSelectedPackage) { 0 } else { 1 }
        return
    }
    return 'mock ok'
}

$scratch = Join-Path ([System.IO.Path]::GetTempPath()) ('scf-bootstrap-test-' + [guid]::NewGuid().ToString('N'))
try {
    $firstRoot = Join-Path $scratch 'one'
    & $bootstrap -Distros @('One') -SharedWindowsRoot $firstRoot -PackageDir /tmp/scf-package -Provider local4321 -Model mock-local | Out-Null
    if (@($global:ScfTestCalls | Where-Object { $_ -match 'bootstrap-scf-distro.sh\|system' }).Count -ne 1) {
        throw 'One-distro system bootstrap was not called exactly once.'
    }
    if (@($global:ScfTestCalls | Where-Object { $_ -match 'install-scf-shared-package.sh' }).Count -ne 1) {
        throw 'Fresh shared package was not installed exactly once.'
    }
    $firstRegistry = Get-Content -LiteralPath (Join-Path $firstRoot 'config\managed-distros.json') -Raw | ConvertFrom-Json
    if ($firstRegistry.schema -ne 1 -or @($firstRegistry.distros).Count -ne 1 -or $firstRegistry.distros[0] -ne 'One') {
        throw 'One-distro enrollment registry is invalid.'
    }
    $global:ScfTestCalls.Clear()
    $global:ScfTestPathMap.Clear()
    $global:ScfTestSelectedPackage = $true
    & $bootstrap -Distros @('One', 'Two', 'Three') -SharedWindowsRoot $firstRoot -Provider gpt_api -Model mock-cloud | Out-Null
    if (@($global:ScfTestCalls | Where-Object { $_ -match 'bootstrap-scf-distro.sh\|system' }).Count -ne 3) {
        throw 'Three-distro system bootstrap did not cover every distro.'
    }
    if (@($global:ScfTestCalls | Where-Object { $_ -match 'install-scf-shared-package.sh' }).Count -ne 0) {
        throw 'Onboarding distros installed a duplicate package.'
    }
    $expandedRegistry = Get-Content -LiteralPath (Join-Path $firstRoot 'config\managed-distros.json') -Raw | ConvertFrom-Json
    if ((@($expandedRegistry.distros) -join ',') -ne 'One,Three,Two') {
        throw 'Existing and new distros were not enrolled as one unique set.'
    }
    $legacyRoot = Join-Path $scratch 'legacy'
    try {
        & $bootstrap -Distros @('One') -SharedWindowsRoot $legacyRoot -Provider local4321 -Model mock-local | Out-Null
        throw 'Legacy root without registry should require -EnrollExisting.'
    } catch {
        if ([string]$_ -notmatch 'EnrollExisting') { throw }
    }
    Write-Host 'Portable bootstrap mock tests passed.'
} finally {
    if (Test-Path -LiteralPath $scratch) {
        Remove-Item -LiteralPath $scratch -Recurse -Force
    }
}
