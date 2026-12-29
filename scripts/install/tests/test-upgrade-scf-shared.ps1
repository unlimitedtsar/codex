# Run with: powershell -NoProfile -File scripts/install/tests/test-upgrade-scf-shared.ps1
# Replaces wsl.exe with a function; no distro or live SCF files are touched.
$ErrorActionPreference = 'Stop'
$upgrade = (Resolve-Path (Join-Path $PSScriptRoot '..\upgrade-scf-shared.ps1')).Path

function global:wsl.exe {
    param([Parameter(ValueFromRemainingArguments = $true)] [object[]] $CallArgs)
    $tokens = @($CallArgs | ForEach-Object { [string] $_ })
    $distro = $tokens[0]
    $action = $tokens[-1]
    $global:LASTEXITCODE = 0
    $global:scfCalls += ,@($tokens)
    if ($tokens[1] -eq 'wslpath') {
        if ($distro -eq $global:scfMissingDistro) {
            $global:LASTEXITCODE = 1
            return 'simulated missing distro'
        }
        if ($action -eq $global:scfWindowsRoot.Replace('\', '/')) { return "/mock/$distro/shared" }
        return "/mock/$distro/repo/scripts/install"
    }
    if (-not (Test-Path -LiteralPath $global:scfGatePath -PathType Leaf)) {
        throw "Missing upgrade gate during $action in $distro"
    }
    $gateToken = [IO.File]::ReadAllText($global:scfGatePath).Trim()
    if (@($tokens | Where-Object { $_ -like '*/install-scf-shared-package.sh' }).Count -and
        $tokens -notcontains "SCF_UPGRADE_TOKEN=$gateToken") {
        throw "Installer did not receive the upgrade gate token in $distro"
    }
    $expectedRoot = "SCF_SHARED_ROOT=/mock/$distro/shared"
    if ($tokens -contains 'env' -and $tokens -notcontains $expectedRoot) {
        throw "Wrong per-distro root for $distro`: $($tokens -join ' ')"
    }
    switch ($action) {
        'wait-install-lock' { return 'shared package installer idle' }
        'preflight' {
            if ($distro -eq $global:scfFailDistro -and $global:scfFailAt -eq 'preflight') {
                $global:LASTEXITCODE = 1
                return 'simulated active Codex task'
            }
            if ($distro -eq $global:scfFailDistro -and $global:scfFailAt -eq 'root-mismatch') {
                $global:LASTEXITCODE = 1
                return 'Distro launcher and upgrade transaction point at different SCF package roots.'
            }
            return 'idle'
        }
        'selected-version' { return $global:scfSelected }
        'install-daemon' {
            if ($distro -eq $global:scfFailDistro -and $global:scfFailAt -eq 'install') {
                $global:scfFailAt = ''
                $global:LASTEXITCODE = 1
                return 'simulated daemon install failure'
            }
            $global:scfManaged[$distro] = $global:scfSelected
            return 'daemon package matches shared SCF'
        }
        'start-verify' {
            if ($distro -eq $global:scfFailDistro -and $global:scfFailAt -eq 'start') {
                $global:scfFailAt = ''
                $global:LASTEXITCODE = 1
                return 'simulated daemon startup failure'
            }
            if ($global:scfManaged[$distro] -ne $global:scfSelected) {
                $global:LASTEXITCODE = 1
                return 'simulated version split'
            }
            return 'running daemon matches shared SCF'
        }
        'stop-daemon' { return 'daemon stopped' }
    }
    if ($tokens -contains '--select-release') {
        $global:scfSelected = $action
        return 'previous release selected'
    }
    if ($tokens -contains '--migrate-current-idle') { return 'already migrated' }
    if ($action -eq '/mock/package') {
        $global:scfSelected = '0.0.0-scf.next'
        return 'new shared release selected'
    }
    throw "Unexpected mock WSL invocation: $($tokens -join ' ')"
}

function Run-Scenario([string[]] $names, [string] $failure, [bool] $useRegistry = $false) {
    $global:scfSelected = '0.0.0-scf.previous'
    $global:scfManaged = @{}
    foreach ($name in $names) { $global:scfManaged[$name] = $global:scfSelected }
    $global:scfFailAt = $failure
    $global:scfFailDistro = $names[-1]
    $global:scfMissingDistro = ''
    $global:scfCalls = @()
    $testDir = Join-Path ([IO.Path]::GetTempPath()) ('scf-upgrade-' + [guid]::NewGuid().ToString('N'))
    New-Item -Path $testDir -ItemType Directory | Out-Null
    $global:scfWindowsRoot = (Resolve-Path -LiteralPath $testDir).Path
    $global:scfGatePath = Join-Path $global:scfWindowsRoot '.upgrade-in-progress'
    try {
        if ($failure -ne 'registry-missing') {
            $registryDir = Join-Path $testDir 'config'
            New-Item -Path $registryDir -ItemType Directory | Out-Null
            $registered = @($names)
            if ($failure -eq 'registry-subset') { $registered = @($names | Select-Object -SkipLast 1) }
            if ($failure -eq 'registry-extra') { $registered += 'ExtraDistro' }
            $registry = @{schema = 1; distros = $registered} | ConvertTo-Json -Depth 3
            [IO.File]::WriteAllText((Join-Path $registryDir 'managed-distros.json'), $registry)
        }
        $caught = $null
        try {
            $params = @{PackageDir = '/mock/package'; SharedWindowsRoot = $testDir}
            if (-not $useRegistry) { $params.Distros = $names }
            & $upgrade @params | Out-Null
        }
        catch { $caught = $_ }
        if ($failure -eq 'preflight' -and ($null -eq $caught -or "$caught" -notmatch 'active Codex task')) {
            throw 'The idle preflight did not reject an active task.'
        }
        if ($failure -eq 'root-mismatch' -and ($null -eq $caught -or "$caught" -notmatch 'different SCF package roots')) {
            throw 'The preflight did not reject a launcher pointing at another package root.'
        }
        if ($failure -in @('registry-subset', 'registry-extra') -and
            ($null -eq $caught -or "$caught" -notmatch 'differs from managed-distros registry')) {
            throw 'The upgrade did not reject a partial or expanded distro set.'
        }
        if ($failure -eq 'registry-missing' -and
            ($null -eq $caught -or "$caught" -notmatch 'Missing managed-distros registry')) {
            throw 'The upgrade did not reject a missing enrollment registry.'
        }
        if ($failure -in @('install', 'start') -and ($null -eq $caught -or "$caught" -notmatch 'restored')) {
            throw 'Upgrade failure did not report successful rollback.'
        }
        if (-not $failure -and $null -ne $caught) { throw $caught }
        $expected = if ($failure) { '0.0.0-scf.previous' } else { '0.0.0-scf.next' }
        if ($global:scfSelected -ne $expected) { throw "Wrong selected version: $($global:scfSelected)" }
        foreach ($name in $names) {
            if ($global:scfManaged[$name] -ne $expected) {
                throw "Distro $name ended inconsistent: expected $expected, got $($global:scfManaged[$name])"
            }
            if ($failure -notlike 'registry-*' -and
                -not (@($global:scfCalls | Where-Object { $_ -contains $name -and $_ -contains 'preflight' }).Count)) {
                throw "Missing preflight for $name"
            }
        }
        if ($failure -in @('preflight', 'root-mismatch', 'registry-missing', 'registry-subset', 'registry-extra') -and
            @($global:scfCalls | Where-Object { $_ -contains '/mock/package' }).Count) {
            throw 'Package selected despite a failed idle preflight.'
        }
        if ($failure -like 'registry-*' -and
            @($global:scfCalls | Where-Object { $_ -contains 'preflight' }).Count) {
            throw 'Distro preflight began before enrollment was validated.'
        }
        if ($failure -notlike 'registry-*') {
            $actions = @($global:scfCalls | ForEach-Object { $_[-1] })
            $lockWait = [array]::IndexOf($actions, 'wait-install-lock')
            $firstPreflight = [array]::IndexOf($actions, 'preflight')
            if ($lockWait -lt 0 -or $firstPreflight -le $lockWait) {
                throw 'The installer flock was not drained before distro preflight.'
            }
        }
        if (Test-Path -LiteralPath $global:scfGatePath) {
            throw 'Upgrade gate was left behind after the transaction.'
        }
    }
    finally {
        $resolved = [IO.Path]::GetFullPath($testDir)
        $tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
        if (-not $resolved.StartsWith($tempRoot, [StringComparison]::OrdinalIgnoreCase)) {
            throw 'Refusing to remove a test directory outside the system temp root.'
        }
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}

try {
    foreach ($badNames in @(@('Ubuntu', 'Ubuntu'), @('Ubuntu', 'Bad Name'))) {
        $caught = $null
        try { & $upgrade -PackageDir '/mock/package' -Distros $badNames | Out-Null }
        catch { $caught = $_ }
        if ($null -eq $caught -or "$caught" -notmatch 'Invalid or repeated WSL distro name') {
            throw "Invalid distro list was accepted: $($badNames -join ', ')"
        }
    }
    Run-Scenario @('Ubuntu') ''
    Run-Scenario @('Ubuntu') '' $true
    Run-Scenario @('Ubuntu-22.04', 'ubuntu') ''
    Run-Scenario @('Ubuntu', 'Debian', 'Fedora') ''
    Run-Scenario @('Ubuntu', 'Debian', 'Fedora') '' $true
    Run-Scenario @('Ubuntu') 'preflight'
    Run-Scenario @('Ubuntu', 'Debian', 'Fedora') 'preflight'
    Run-Scenario @('Ubuntu', 'Debian', 'Fedora') 'root-mismatch'
    Run-Scenario @('Ubuntu') 'registry-missing' $true
    Run-Scenario @('Ubuntu', 'Debian', 'Fedora') 'registry-subset'
    Run-Scenario @('Ubuntu') 'registry-extra'
    Run-Scenario @('Ubuntu', 'Debian', 'Fedora') 'install'
    Run-Scenario @('Ubuntu', 'Debian', 'Fedora') 'start'
    Write-Host 'Shared SCF upgrade orchestration tests passed'
}
finally {
    Remove-Item Function:\wsl.exe -ErrorAction SilentlyContinue
}
