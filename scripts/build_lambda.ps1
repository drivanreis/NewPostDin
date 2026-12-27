param(
    [string]$BuildName = 'newpostdin-lambda-v9'
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$BuildName = $BuildName.Trim()
if ($BuildName -notmatch '^newpostdin-lambda-[A-Za-z0-9._-]+$') {
    throw 'BuildName must start with newpostdin-lambda- and contain only letters, numbers, dots, underscores or hyphens.'
}
$BuildRoot = Join-Path (Join-Path $ProjectRoot '.aws-build') $BuildName
$PackageRoot = Join-Path $BuildRoot 'package'
$ZipPath = Join-Path $BuildRoot 'newpostdin-lambda.zip'
$PreviousUvCacheDir = $env:UV_CACHE_DIR

if (Test-Path -LiteralPath $BuildRoot) {
    throw "Build folder already exists: $BuildRoot. Move it aside or remove only this generated folder before rebuilding."
}

New-Item -ItemType Directory -Path $PackageRoot -Force | Out-Null
if ([string]::IsNullOrWhiteSpace($env:UV_CACHE_DIR)) {
    $env:UV_CACHE_DIR = Join-Path $BuildRoot 'uv-cache'
}
Push-Location $ProjectRoot
try {
    uv pip install --target $PackageRoot --python-version 3.12 --python-platform x86_64-manylinux2014 --only-binary=:all: -r requirements-lambda.txt
    if ($LASTEXITCODE -ne 0) {
        throw "uv failed to install the Lambda dependencies (exit code $LASTEXITCODE)."
    }
    Copy-Item -LiteralPath (Join-Path $ProjectRoot 'src') -Destination $PackageRoot -Recurse
    Copy-Item -LiteralPath (Join-Path $ProjectRoot 'config') -Destination $PackageRoot -Recurse
    Copy-Item -LiteralPath (Join-Path $ProjectRoot '.gitignore') -Destination $PackageRoot
    Get-ChildItem -LiteralPath $PackageRoot -Directory -Filter '__pycache__' -Recurse | Remove-Item -Recurse -Force
    Get-ChildItem -LiteralPath $PackageRoot -File -Filter '*.pyc' -Recurse | Remove-Item -Force
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::CreateFromDirectory(
        $PackageRoot,
        $ZipPath,
        [System.IO.Compression.CompressionLevel]::Fastest,
        $false
    )
    Get-Item -LiteralPath $ZipPath | Select-Object FullName, Length
}
finally {
    Pop-Location
    if ([string]::IsNullOrWhiteSpace($PreviousUvCacheDir)) {
        Remove-Item Env:UV_CACHE_DIR -ErrorAction SilentlyContinue
    }
    else {
        $env:UV_CACHE_DIR = $PreviousUvCacheDir
    }
}
