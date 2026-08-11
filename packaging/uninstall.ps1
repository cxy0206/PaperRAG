$ErrorActionPreference = 'SilentlyContinue'
$InstallRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$resolvedTarget = [IO.Path]::GetFullPath($InstallRoot)
$driveRoot = [IO.Path]::GetPathRoot($resolvedTarget).TrimEnd('\')
$trimmedTarget = $resolvedTarget.TrimEnd('\')
$userProfile = [IO.Path]::GetFullPath([Environment]::GetFolderPath('UserProfile')).TrimEnd('\')
if (
    $trimmedTarget -eq $driveRoot -or
    $trimmedTarget -eq $userProfile -or
    -not (Test-Path -LiteralPath (Join-Path $resolvedTarget 'PaperRAG.exe')) -or
    -not (Test-Path -LiteralPath (Join-Path $resolvedTarget 'uninstall.ps1'))
) {
    throw "Unsafe uninstall target: $resolvedTarget"
}

Get-Process -Name 'PaperRAG' | ForEach-Object {
    if ($_.Path -and [IO.Path]::GetFullPath($_.Path).StartsWith($resolvedTarget, [StringComparison]::OrdinalIgnoreCase)) {
        Stop-Process -Id $_.Id -Force
    }
}
Remove-Item -LiteralPath (Join-Path ([Environment]::GetFolderPath('Desktop')) 'PaperRAG.lnk') -Force
Remove-Item -LiteralPath (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\PaperRAG.lnk') -Force
Remove-Item -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\PaperRAG' -Recurse -Force

$escapedTarget = $resolvedTarget.Replace("'", "''")
$Cleanup = "Start-Sleep -Seconds 2; Remove-Item -LiteralPath '$escapedTarget' -Recurse -Force"
Start-Process -WindowStyle Hidden -FilePath 'powershell.exe' -ArgumentList '-NoProfile', '-WindowStyle', 'Hidden', '-Command', $Cleanup
