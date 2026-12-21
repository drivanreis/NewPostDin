$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$BuildRoot = Join-Path $ProjectRoot '.aws-build\newpostdin-lambda-v6'
$PackageRoot = Join-Path $BuildRoot 'package'
$ZipPath = Join-Path $BuildRoot 'newpostdin-lambda.zip'

if (Test-Path -LiteralPath $BuildRoot) {
    throw "Build folder already exists: $BuildRoot. Move it aside or remove only this generated folder before rebuilding."
}

New-Item -ItemType Directory -Path $PackageRoot -Force | Out-Null
Push-Location $ProjectRoot
try {
    uv pip install --target $PackageRoot --python-version 3.12 --python-platform x86_64-manylinux2014 --only-binary=:all: -r requirements.txt
    if ($LASTEXITCODE -ne 0) {
        throw "uv failed to install the Lambda dependencies (exit code $LASTEXITCODE)."
    }
    Copy-Item -LiteralPath (Join-Path $ProjectRoot 'src') -Destination $PackageRoot -Recurse
    Copy-Item -LiteralPath (Join-Path $ProjectRoot 'config') -Destination $PackageRoot -Recurse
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
}
