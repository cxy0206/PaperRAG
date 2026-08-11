$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$FastEmbedCache = Join-Path $env:TEMP 'fastembed_cache'
$OutputRoot = Join-Path $ProjectRoot 'release'
$BuildRoot = Join-Path $ProjectRoot 'build'
$DistRoot = Join-Path $ProjectRoot 'dist'

if (-not (Test-Path -LiteralPath $Python)) { throw 'Run the project dependency installation first.' }
if (-not (Test-Path -LiteralPath $FastEmbedCache)) { throw 'The verified FastEmbed model cache is missing.' }

& $Python -m PyInstaller --noconfirm --clean --onedir --windowed `
    --name PaperRAG `
    --paths $ProjectRoot `
    --add-data "$ProjectRoot\app\static;app\static" `
    --add-data "$ProjectRoot\skills;skills" `
    --add-data "$FastEmbedCache;fastembed_cache" `
    --collect-all fastembed `
    --collect-all onnxruntime `
    --collect-all qdrant_client `
    --collect-submodules uvicorn `
    --hidden-import app.main `
    --hidden-import app.retrieval `
    --hidden-import app.indexer `
    "$ProjectRoot\app\launcher.py"

Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'uninstall.ps1') -Destination (Join-Path $DistRoot 'PaperRAG\uninstall.ps1') -Force
Copy-Item -LiteralPath (Join-Path $ProjectRoot 'LICENSE') -Destination (Join-Path $DistRoot 'PaperRAG\LICENSE') -Force
Copy-Item -LiteralPath (Join-Path $ProjectRoot 'CHANGELOG.md') -Destination (Join-Path $DistRoot 'PaperRAG\CHANGELOG.md') -Force

New-Item -ItemType Directory -Path $OutputRoot -Force | Out-Null
$Payload = Join-Path $OutputRoot 'payload.zip'
if (Test-Path -LiteralPath $Payload) { Remove-Item -LiteralPath $Payload -Force }
Compress-Archive -LiteralPath (Join-Path $DistRoot 'PaperRAG') -DestinationPath $Payload -CompressionLevel Optimal
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'install.ps1') -Destination $OutputRoot -Force
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'launch.cmd') -Destination (Join-Path $OutputRoot 'Install-PaperRAG.cmd') -Force
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'README.txt') -Destination $OutputRoot -Force
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'USER-GUIDE.zh-CN.md') -Destination $OutputRoot -Force
Copy-Item -LiteralPath (Join-Path $ProjectRoot 'LICENSE') -Destination $OutputRoot -Force
Copy-Item -LiteralPath (Join-Path $ProjectRoot 'CHANGELOG.md') -Destination $OutputRoot -Force

$Version = '0.9.0-alpha'
$Package = Join-Path $OutputRoot "PaperRAG-$Version-Windows-x64.zip"
if (Test-Path -LiteralPath $Package) { Remove-Item -LiteralPath $Package -Force }
$PackageFiles = @(
    (Join-Path $OutputRoot 'Install-PaperRAG.cmd'),
    (Join-Path $OutputRoot 'install.ps1'),
    (Join-Path $OutputRoot 'payload.zip'),
    (Join-Path $OutputRoot 'README.txt'),
    (Join-Path $OutputRoot 'USER-GUIDE.zh-CN.md')
    (Join-Path $OutputRoot 'LICENSE')
    (Join-Path $OutputRoot 'CHANGELOG.md')
)
Compress-Archive -LiteralPath $PackageFiles -DestinationPath $Package -CompressionLevel NoCompression

$Hash = Get-FileHash -LiteralPath $Package -Algorithm SHA256
$ChecksumPath = "$Package.sha256"
Set-Content -LiteralPath $ChecksumPath -Value ("{0}  {1}" -f $Hash.Hash.ToLowerInvariant(), (Split-Path $Package -Leaf)) -Encoding ascii
[pscustomobject]@{
    Package = $Package
    SizeMB = [math]::Round((Get-Item -LiteralPath $Package).Length / 1MB, 1)
    SHA256 = $Hash.Hash
    ChecksumFile = $ChecksumPath
} | ConvertTo-Json
