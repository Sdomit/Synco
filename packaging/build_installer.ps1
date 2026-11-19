param([string]$Python = 'python', [switch]$IfAvailable)
$ErrorActionPreference = 'Stop'
$compiler = $env:SYNCO_ISCC
if (!$compiler) { $compiler = Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe' }
if (!(Test-Path -LiteralPath $compiler -PathType Leaf)) {
    if ($IfAvailable -and !$env:SYNCO_ISCC) {
        Write-Host 'Skipping Windows installer (Inno Setup 6 was not found).'
        return
    }
    throw "Inno Setup compiler not found: $compiler"
}
$compiler = (Resolve-Path -LiteralPath $compiler).Path
Push-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
try {
    $version = & $Python -c 'from synco_core import __version__; print(__version__)'
    if ($LASTEXITCODE) { throw 'Could not read synco_core.__version__.' }
    foreach ($name in 'Synco.exe','synco-cli.exe','ffmpeg.exe','ffprobe.exe','LICENSE','THIRD_PARTY_NOTICES.txt','plugins/premiere/Synco.zxp') {
        if (!(Test-Path -LiteralPath "dist/Synco/$name" -PathType Leaf)) { throw "Missing built payload: $name" }
    }
    $pluginHelp = & './dist/Synco/synco-cli.exe' plugins --help
    if ($LASTEXITCODE -or !($pluginHelp -match '--install-detected')) {
        throw 'The built CLI lacks plugin support. Run packaging/build.ps1.'
    }
    $assets = New-Item -Type Directory -Force 'build/synco'
    $icon = Join-Path $assets.FullName 'Synco.ico'
    if (!(Test-Path -LiteralPath $icon)) {
        & $Python packaging/make_icon.py $icon
        if ($LASTEXITCODE) { throw 'Could not render the Synco icon.' }
    }
    & $Python packaging/make_icon.py --wizard $assets.FullName
    if ($LASTEXITCODE) { throw 'Could not render the wizard images.' }
    & $compiler "/DSyncoVersion=$version" 'packaging/synco.iss'
    if ($LASTEXITCODE) { throw 'Inno Setup compilation failed.' }
} finally {
    Pop-Location
}
