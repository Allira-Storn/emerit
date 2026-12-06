# SPDX-License-Identifier: GPL-3.0-or-later
# Exercise the release installers only on the fresh, hosted Windows runner.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Source,
    [Parameter(Mandatory)][string]$Downloads,
    [Parameter(Mandatory)][ValidatePattern('^v\d+\.\d+\.\d+$')][string]$Tag
)
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:EMERIT_RUNNER_ENVIRONMENT -ne 'github-hosted' -or
    $env:RUNNER_OS -ne 'Windows' -or $env:GITHUB_REPOSITORY -cne 'Allira-Storn/emerit') {
    throw 'The installation test requires the official disposable GitHub-hosted Windows runner.'
}
$uninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{8C1D5C0E-3D2B-4B6E-9C1F-EMERIT000001}_is1'
if ((Test-Path -LiteralPath $uninstallKey) -or (Test-Path -LiteralPath "$env:LOCALAPPDATA\Programs\Emerit") -or
    (Get-Process -Name Emerit -ErrorAction SilentlyContinue)) {
    throw 'The runner already has an Emerit installation.'
}
$sourcePath = (Resolve-Path -LiteralPath $Source).Path
$candidateFolder = (Resolve-Path -LiteralPath $Downloads).Path
$candidate = $Tag.Substring(1)
$tags = gh api --paginate 'repos/Allira-Storn/emerit/releases?per_page=100' --jq '.[] | select(.draft == false and .prerelease == false) | .tag_name'
if ($LASTEXITCODE -ne 0) { throw 'Could not list published stable releases.' }
$previous = $tags | Where-Object { $_ -cmatch '^v\d+\.\d+\.\d+$' } |
    ForEach-Object { [Version]$_.Substring(1) } | Where-Object { $_ -lt [Version]$candidate } |
    Sort-Object -Descending | Select-Object -First 1
if (!$previous) {
    if ($Tag -ceq 'v1.0.0') { Write-Host 'The first public release has no predecessor.'; return }
    throw "No previous public installer for $Tag."
}
Write-Host "Testing the upgrade from $previous to $candidate."
$root = Join-Path $env:RUNNER_TEMP ("Emerit upgrade " + [guid]::NewGuid().ToString('N'))
$baseline = Join-Path $root 'baseline'
$install = Join-Path $root 'Installed application'
$executable = Join-Path $install 'Emerit.exe'
$env:EMERIT_JOURNAL_DIR = Join-Path $root 'Empty journals'
$env:EMERIT_DATA_DIR = Join-Path $root 'Player data'
$env:EMERIT_OFFLINE_MODE = 'true'
$env:EMERIT_JOBS_ENABLED = 'false'
$env:EMERIT_EDDN_ENABLED = 'false'
$env:EMERIT_UPDATE_CHECK = 'false'
$env:EMERIT_JOURNAL_BACKFILL = 'false'
New-Item -ItemType Directory -Path $baseline,$env:EMERIT_JOURNAL_DIR | Out-Null
$previousTag = "v$previous"
$setupName = "Emerit-$previous-setup.exe"
gh release download $previousTag --repo Allira-Storn/emerit --pattern $setupName --pattern latest.json --dir $baseline
if ($LASTEXITCODE -ne 0) { throw "Could not download $previousTag." }
Remove-Item Env:\GH_TOKEN -ErrorAction SilentlyContinue
$previousSource = Join-Path $root 'Previous source'
git -C $sourcePath worktree add --detach $previousSource "refs/tags/$previousTag"
if ($LASTEXITCODE -ne 0) { throw "Cannot open the update client from $previousTag." }
$checks = @('--previous-src', (Join-Path $previousSource 'src'), '--previous', "$previous", '--candidate', $candidate)
$driver = Join-Path $PSScriptRoot 'check_windows_upgrade.py'
. (Join-Path $sourcePath 'tools\quiet.ps1')

function Wait-InstalledWindow([string]$Version, [int]$OldPid = 0) {
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $heartbeat = Join-Path $env:EMERIT_DATA_DIR 'collector.lock'
    while ($clock.Elapsed.TotalSeconds -lt 180) {
        if (Test-Path -LiteralPath $heartbeat) {
            $owner = Get-Content -Raw -LiteralPath $heartbeat | ConvertFrom-Json
            if ($owner.role -eq 'app' -and $owner.pid -ne $OldPid) {
                $window = Get-Process -Id $owner.pid -ErrorAction SilentlyContinue
                if ($window -and $window.Path -eq $executable -and $window.MainWindowTitle -ceq "Emerit $Version" -and $window.Responding) {
                    return $window
                }
            }
        }
        Start-Sleep -Milliseconds 250
    }
    $running = @(Get-Process -Name Emerit -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $executable })
    $titles = @($running | ForEach-Object { "$($_.Id) '$($_.MainWindowTitle)'" }) -join ', '
    $hasHeartbeat = Test-Path -LiteralPath $heartbeat
    throw "Emerit $Version did not open its main window. Installed processes: [$titles]. Synthetic profile heartbeat: $hasHeartbeat."
}

function Close-InstalledWindow($Window) {
    if (!$Window.CloseMainWindow() -or !$Window.WaitForExit(60000)) {
        throw 'The installed application did not shut down normally.'
    }
}

try {
    python -I $driver prepare @checks --folder $baseline
    if ($LASTEXITCODE -ne 0) { throw 'Could not prepare the previous installation.' }
    $setup = Join-Path $baseline $setupName
    $initial = Start-Process -FilePath $setup -ArgumentList "/CURRENTUSER /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /NOICONS /DIR=""$install""" -PassThru
    # Waiting for the installer process alone lets its postinstall application stay open.
    if (!$initial.WaitForExit(180000) -or $initial.ExitCode -ne 0) { throw 'The previous installer failed.' }
    $oldWindow = Wait-InstalledWindow "$previous"
    python -I $driver handoff @checks --folder $candidateFolder --installed $executable --pid $oldWindow.Id
    if ($LASTEXITCODE -ne 0) { throw 'The previous client refused the candidate or failed to start its update helper.' }
    Close-InstalledWindow $oldWindow
    $newWindow = Wait-InstalledWindow $candidate $oldWindow.Id
    if ((Get-ItemPropertyValue -LiteralPath $uninstallKey -Name DisplayVersion) -cne $candidate) {
        throw 'The upgraded installation is not registered at the candidate version.'
    }
    Close-InstalledWindow $newWindow
    python -I $driver check @checks --folder $candidateFolder
    if ($LASTEXITCODE -ne 0) { throw 'The updated installation lost a preference.' }
    Write-Host "Verified $previous -> $candidate, automatic relaunch, and saved preferences."
} finally {
    # Release the test files even after a timeout. The hosted runner discards its temporary profile.
    Get-Process -Name Emerit -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $executable } | Stop-Process -Force
}
