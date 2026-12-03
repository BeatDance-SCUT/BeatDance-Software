param(
    [Parameter(Mandatory = $true)][string]$InnoCompiler,
    [string]$Python = ".studio-build\Scripts\python.exe",
    [string]$OutputDirectory = "dist\studio-release"
)
$ErrorActionPreference = "Stop"
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$Version = "1.0.0"
$InnoCompiler = (Resolve-Path $InnoCompiler).Path
Push-Location $repo
try {
    $Python = (Resolve-Path $Python).Path
    $buildRoot = (New-Item -ItemType Directory -Force $OutputDirectory).FullName
    $web = Join-Path $repo "beatdance\studio\web"
    $package = Join-Path $buildRoot "bundle"
    $bundle = Join-Path $package "BeatDanceStudio"
    $release = Join-Path $buildRoot "release"
    New-Item -ItemType Directory -Force $package, $release | Out-Null

    npm --prefix $web ci
    if ($LASTEXITCODE -ne 0) { throw "Frontend dependency install failed." }
    npm --prefix $web run build
    if ($LASTEXITCODE -ne 0) { throw "Frontend build failed." }

    $assets = @()
    foreach ($asset in Get-ChildItem $web -File | Where-Object Extension -In ".html", ".css") {
        $assets += "--add-data", ($asset.FullName + ":beatdance/studio/web")
    }
    $assets += "--add-data", ((Join-Path $web "dist") + ":beatdance/studio/web/dist")
    $options = @("--noconfirm", "--clean", "--name", "BeatDanceStudio", "--onedir", "--console",
        "--distpath", $package, "--workpath", (Join-Path $buildRoot "work"), "--specpath", (Join-Path $buildRoot "spec"),
        "--paths", $repo, "--exclude-module", "streamlit", "--exclude-module", "matplotlib",
        "--exclude-module", "IPython", "--exclude-module", "pytest", "--exclude-module", "tkinter",
        "--exclude-module", "pyarrow", "--exclude-module", "jinja2", "--exclude-module", "setuptools")
    & $Python -m PyInstaller @options @assets (Join-Path $PSScriptRoot "studio_entry.py")
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller bundling failed." }

    & $Python (Join-Path $PSScriptRoot "notices.py") $bundle
    if ($LASTEXITCODE -ne 0) { throw "Could not collect bundle notices." }
    Copy-Item -LiteralPath (Join-Path $repo "docs\iterations\Studio发行与验收.md") -Destination (Join-Path $bundle "README-zh-CN.md")
    Copy-Item -LiteralPath (Join-Path $repo "docs\iterations\Studio音源清单.md") -Destination (Join-Path $bundle "AudioSources-zh-CN.md")

    & $InnoCompiler /Qp "/DBundleDir=$bundle" "/DOutputFolder=$release" "/DAppVersion=$Version" (Join-Path $PSScriptRoot "installer.iss")
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup build failed." }
    $installer = Join-Path $release "BeatDance-Studio-$Version-Windows-x64-Setup.exe"
    $hash = Get-FileHash -Algorithm SHA256 -LiteralPath $installer
    "$($hash.Hash.ToLower())  $(Split-Path -Leaf $installer)" |
        Set-Content -Encoding ascii (Join-Path $release "SHA256SUMS.txt")
    Get-Item -LiteralPath $installer
} finally {
    Pop-Location
}
