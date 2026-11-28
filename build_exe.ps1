# Construit l'exécutable Emerit avec PyInstaller, sans installation ni dépendance Python côté utilisateur.
#
#   .\build_exe.ps1            -> dist\Emerit\Emerit.exe (dossier autonome, démarrage rapide)
#   .\build_exe.ps1 -OneFile   -> dist\Emerit.exe (fichier unique, extraction temporaire à chaque lancement)
#
# Prérequis : .venv avec `pip install -e .[build]` (PySide6 et PyInstaller).
# Ne jamais reconstruire pendant qu'un Emerit.exe tourne depuis dist : Windows verrouille ses fichiers et le
# dossier ressort à moitié remplacé. Le script refuse dans ce cas. Lancer l'application depuis une copie du
# dossier dist\Emerit (par exemple D:\Emerit) évite le problème.
param(
    [switch]$OneFile,
    [switch]$Console
)

$ErrorActionPreference = "Stop"
$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { throw "environnement .venv introuvable : créer le venv et installer .[build]" }

$distDir = Join-Path $PSScriptRoot "dist"
$running = Get-Process -Name "Emerit" -ErrorAction SilentlyContinue | Where-Object { $_.Path -and $_.Path.StartsWith($distDir) }
if ($running) {
    throw "Emerit.exe tourne depuis dist (PID $($running.Id -join ', ')) : fermer l'application avant de reconstruire"
}

# Greffon d'affichage hors écran : permet de tester l'exécutable sans fenêtre (QT_QPA_PLATFORM=offscreen).
$offscreen = Join-Path $PSScriptRoot ".venv\Lib\site-packages\PySide6\plugins\platforms\qoffscreen.dll"

$args = @(
    "--noconfirm", "--clean",
    "--name", "Emerit",
    "--collect-data", "emerit",
    "--collect-submodules", "emerit",
    "--hidden-import", "zmq",
    "--icon", "$PSScriptRoot\src\emerit\data\emerit.ico",
    # licences et notices distribuées avec l'exécutable (GPL-3 pour Emerit, LGPL-3 pour Qt)
    "--add-data", "$PSScriptRoot\LICENSE;.",
    "--add-data", "$PSScriptRoot\THIRD_PARTY_NOTICES.md;.",
    "--add-data", "$PSScriptRoot\DATA_SOURCES.md;.",
    "--add-data", "$PSScriptRoot\licenses;licenses",
    "--exclude-module", "PySide6.QtNetwork",
    "--exclude-module", "PySide6.QtQml",
    "--exclude-module", "PySide6.QtQuick",
    "--exclude-module", "PySide6.QtWebEngineCore",
    "--exclude-module", "PySide6.QtMultimedia",
    "--exclude-module", "PySide6.QtPdf",
    "--exclude-module", "PySide6.QtSql",
    "--exclude-module", "PySide6.QtTest",
    "--exclude-module", "PySide6.QtXml",
    "--exclude-module", "PySide6.QtSvg",
    "--exclude-module", "PySide6.QtOpenGL",
    "--exclude-module", "PySide6.Qt3DCore",
    "--exclude-module", "tkinter",
    "--exclude-module", "pytest"
)
if (Test-Path $offscreen) { $args += @("--add-binary", "$offscreen;PySide6/plugins/platforms") }
if ($OneFile) { $args += "--onefile" }
if (-not $Console) { $args += "--windowed" }
$args += (Join-Path $PSScriptRoot "run_app.py")

# Set the DLL search path in the build process itself: some launchers replace the shell's PATH.
# Windows ICU must take precedence over incompatible copies provided by unrelated tools such as Poppler.
$buildCommand = @'
import os
import sys
os.environ['PATH'] = sys.argv.pop(1) + os.pathsep + os.environ.get('PATH', '')
from PyInstaller.__main__ import run
run()
'@
$temporaryRoot = (Resolve-Path -LiteralPath ([IO.Path]::GetTempPath())).Path
$buildTemporary = Join-Path $temporaryRoot ("emerit-build-" + [Guid]::NewGuid().ToString("N"))
$previousPyInstallerConfig = [Environment]::GetEnvironmentVariable("PYINSTALLER_CONFIG_DIR", "Process")
$locationPushed = $false
New-Item -ItemType Directory -Path $buildTemporary | Out-Null
try {
    # Embed the identity with the Python code in the executable's archive.
    # Replacing or mixing the adjacent data folder cannot relabel that code.
    $buildIdentity = Join-Path $buildTemporary "emerit_build_identity.py"
    $builtAt = [DateTime]::UtcNow.ToString("yyyy-MM-dd'T'HH:mm:ss.ffffff'Z'", [Globalization.CultureInfo]::InvariantCulture)
    $buildId = [Guid]::NewGuid().ToString("N")
    [IO.File]::WriteAllText($buildIdentity, ("BUILT_AT_UTC = '" + $builtAt + "'`nBUILD_ID = '" + $buildId + "'`n"), [Text.UTF8Encoding]::new($false))
    $args += @("--paths", $buildTemporary, "--hidden-import", "emerit_build_identity")
    $env:PYINSTALLER_CONFIG_DIR = Join-Path $buildTemporary "cache"
    $args += @("--workpath", (Join-Path $buildTemporary "work"), "--specpath", $buildTemporary)
    Push-Location $PSScriptRoot
    $locationPushed = $true
    & $python -c $buildCommand ([System.Environment]::SystemDirectory) @args
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller a échoué ($LASTEXITCODE)" }
    $exe = if ($OneFile) { "dist\Emerit.exe" } else { "dist\Emerit\Emerit.exe" }
    if (-not (Test-Path (Join-Path $PSScriptRoot $exe))) { throw "exécutable absent après construction : $exe" }
    if (-not $OneFile) {
        $plugin = Join-Path $PSScriptRoot "dist\Emerit\_internal\PySide6\plugins\platforms\qwindows.dll"
        if (-not (Test-Path $plugin)) { throw "greffon d'affichage Qt absent : construction incomplète" }
    }
    if (-not $OneFile) {
        # licence et notices visibles à la racine du dossier distribué (PyInstaller les range sous _internal)
        Copy-Item (Join-Path $PSScriptRoot "LICENSE"), (Join-Path $PSScriptRoot "THIRD_PARTY_NOTICES.md"), (Join-Path $PSScriptRoot "DATA_SOURCES.md") (Join-Path $PSScriptRoot "dist\Emerit") -Force
    }
    Write-Host "Exécutable : $exe"
} finally {
    if ($locationPushed) { Pop-Location }
    [Environment]::SetEnvironmentVariable("PYINSTALLER_CONFIG_DIR", $previousPyInstallerConfig, "Process")
    if (Test-Path -LiteralPath $buildTemporary) {
        $resolvedTemporary = (Resolve-Path -LiteralPath $buildTemporary).Path
        $allowedRoot = $temporaryRoot.TrimEnd('\') + '\'
        if (-not $resolvedTemporary.StartsWith($allowedRoot, [StringComparison]::OrdinalIgnoreCase) -or
            ((Get-Item -LiteralPath $resolvedTemporary).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Le dossier temporaire de construction n'est plus dans le dossier attendu"
        }
        Remove-Item -LiteralPath $resolvedTemporary -Recurse -Force
    }
}
