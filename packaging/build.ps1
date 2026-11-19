param([string]$Python = 'python')
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $root
try {
    $sumFile = Join-Path $root 'dist/SHA256SUMS.txt'
    if (Test-Path -LiteralPath $sumFile) { Remove-Item -LiteralPath $sumFile }
    $version = & $Python -c 'import sys, synco_core; assert sys.version_info[:2] == (3,11) and sys.maxsize > 2**32; print(synco_core.__version__)'
    if ($LASTEXITCODE) { throw 'Build requires 64-bit Python 3.11 and the Synco requirements.' }
    & $Python packaging/make_icon.py --panels
    if ($LASTEXITCODE) { throw 'Panel icon generation failed.' }
    & $Python packaging/sign_premiere.py --version $version
    if ($LASTEXITCODE) { throw 'Premiere panel signing failed.' }
    & $Python -m PyInstaller --clean --noconfirm --distpath dist --workpath build packaging/synco.spec
    if ($LASTEXITCODE) { throw 'PyInstaller build failed.' }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $folder = Join-Path $root 'dist/Synco'
    Set-Content -LiteralPath (Join-Path $folder 'VERSION.txt') -Value $version -Encoding ascii
    foreach ($payload in 'plugins/premiere/Synco.zxp','plugins/shared/index.html','plugins/resolve/com.synco.resolve/manifest.xml') {
        if (!(Test-Path -LiteralPath (Join-Path $folder $payload))) { throw "Missing editor payload: $payload" }
    }
    $zip = Join-Path $root "dist/Synco-$version-win64.zip"
    $staged = Join-Path $root ("dist/" + [guid]::NewGuid() + ".zip")
    try {
        [IO.Compression.ZipFile]::CreateFromDirectory($folder, $staged, 'Optimal', $true)
        Move-Item -LiteralPath $staged -Destination $zip -Force
    } finally {
        if (Test-Path -LiteralPath $staged) { Remove-Item -LiteralPath $staged }
    }
    $bytes = (Get-ChildItem -LiteralPath $folder -File -Recurse | Measure-Object Length -Sum).Sum
    Write-Host ("Synco folder {0:N1} MiB. Archive {1}" -f ($bytes / 1MB), $zip)
    & (Join-Path $PSScriptRoot 'build_installer.ps1') -Python $Python
    $setup = Join-Path $root "dist/Synco-$version-Setup.exe"
    $checksums = foreach ($artifact in $zip, $setup) {
        $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $artifact).Hash.ToLowerInvariant()
        "$hash  $([IO.Path]::GetFileName($artifact))"
    }
    Set-Content -LiteralPath $sumFile -Value $checksums -Encoding ascii
} finally {
    Pop-Location
}
