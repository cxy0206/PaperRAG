param(
    [string]$InstallRootOverride = '',
    [switch]$NoShortcuts,
    [switch]$NoLaunch
)

$ErrorActionPreference = 'Stop'

$ProductName = 'PaperRAG'
$DefaultInstallRoot = Join-Path $env:LOCALAPPDATA 'Programs\PaperRAG'
$InstallRoot = if ($InstallRootOverride) {
    [IO.Path]::GetFullPath($InstallRootOverride)
} else {
    Add-Type -AssemblyName Microsoft.VisualBasic
    $InstallPrompt = 'Choose the PaperRAG installation folder. Keep the default or enter another drive and folder.'
    $InstallTitle = 'PaperRAG installation folder'
    $SelectedRoot = [Microsoft.VisualBasic.Interaction]::InputBox($InstallPrompt, $InstallTitle, $DefaultInstallRoot)
    if ([string]::IsNullOrWhiteSpace($SelectedRoot)) {
        Write-Host 'Installation cancelled.'
        exit 1
    }
    [IO.Path]::GetFullPath([Environment]::ExpandEnvironmentVariables($SelectedRoot.Trim()))
}
$Payload = Join-Path $PSScriptRoot 'payload.zip'
$TempRoot = Join-Path $env:TEMP ("PaperRAGInstall-" + [guid]::NewGuid().ToString('N'))
$OldInstallBackup = ''

if (-not (Test-Path -LiteralPath $Payload)) {
    throw "Installer payload is missing: $Payload"
}

$resolvedTarget = [IO.Path]::GetFullPath($InstallRoot)
$driveRoot = [IO.Path]::GetPathRoot($resolvedTarget).TrimEnd('\')
$trimmedTarget = $resolvedTarget.TrimEnd('\')
$userProfile = [IO.Path]::GetFullPath([Environment]::GetFolderPath('UserProfile')).TrimEnd('\')
if ($trimmedTarget -eq $driveRoot -or $trimmedTarget -eq $userProfile) {
    throw "Unsafe installation target: $resolvedTarget"
}

$StoppedProcessIds = @()
Get-Process -Name 'PaperRAG' -ErrorAction SilentlyContinue | ForEach-Object {
    if ($_.Path -and [IO.Path]::GetFullPath($_.Path).StartsWith($resolvedTarget, [StringComparison]::OrdinalIgnoreCase)) {
        $StoppedProcessIds += $_.Id
        Stop-Process -Id $_.Id -Force
    }
}
foreach ($ProcessId in $StoppedProcessIds) {
    Wait-Process -Id $ProcessId -Timeout 15 -ErrorAction SilentlyContinue
}

New-Item -ItemType Directory -Path $TempRoot -Force | Out-Null
try {
    Expand-Archive -LiteralPath $Payload -DestinationPath $TempRoot -Force
    if (Test-Path -LiteralPath $InstallRoot) {
        $Removed = $false
        for ($Attempt = 1; $Attempt -le 5 -and -not $Removed; $Attempt++) {
            try {
                Remove-Item -LiteralPath $InstallRoot -Recurse -Force -ErrorAction Stop
                $Removed = $true
            } catch {
                if ($Attempt -eq 5) {
                    $OldInstallBackup = "$resolvedTarget.old-" + [guid]::NewGuid().ToString('N')
                    Move-Item -LiteralPath $InstallRoot -Destination $OldInstallBackup -Force
                    $Removed = $true
                    break
                }
                Start-Sleep -Milliseconds (400 * $Attempt)
            }
        }
    }
    New-Item -ItemType Directory -Path $InstallRoot -Force | Out-Null
    Copy-Item -Path (Join-Path $TempRoot 'PaperRAG\*') -Destination $InstallRoot -Recurse -Force
} finally {
    if (Test-Path -LiteralPath $TempRoot) {
        Remove-Item -LiteralPath $TempRoot -Recurse -Force
    }
}

$Exe = Join-Path $InstallRoot 'PaperRAG.exe'
if (-not (Test-Path -LiteralPath $Exe)) {
    throw "Installation failed: PaperRAG.exe was not installed"
}

if (-not $NoShortcuts) {
    $Shell = New-Object -ComObject WScript.Shell
    $DesktopShortcut = $Shell.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'PaperRAG.lnk'))
    $DesktopShortcut.TargetPath = $Exe
    $DesktopShortcut.WorkingDirectory = $InstallRoot
    $DesktopShortcut.Description = 'Local retrieval-grounded literature assistant'
    $DesktopShortcut.Save()

    $StartMenu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
    $MenuShortcut = $Shell.CreateShortcut((Join-Path $StartMenu 'PaperRAG.lnk'))
    $MenuShortcut.TargetPath = $Exe
    $MenuShortcut.WorkingDirectory = $InstallRoot
    $MenuShortcut.Description = 'Local retrieval-grounded literature assistant'
    $MenuShortcut.Save()

    $UninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\PaperRAG'
    New-Item -Path $UninstallKey -Force | Out-Null
    Set-ItemProperty -Path $UninstallKey -Name DisplayName -Value 'PaperRAG'
    Set-ItemProperty -Path $UninstallKey -Name DisplayVersion -Value '0.9.0-alpha'
    Set-ItemProperty -Path $UninstallKey -Name Publisher -Value 'Local PaperRAG'
    Set-ItemProperty -Path $UninstallKey -Name InstallLocation -Value $InstallRoot
    Set-ItemProperty -Path $UninstallKey -Name DisplayIcon -Value $Exe
    Set-ItemProperty -Path $UninstallKey -Name UninstallString -Value ("powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"" + (Join-Path $InstallRoot 'uninstall.ps1') + "`"")
}

if (-not $NoLaunch) {
    Start-Process -FilePath $Exe -WindowStyle Hidden
}

if ($OldInstallBackup -and (Test-Path -LiteralPath $OldInstallBackup)) {
    Remove-Item -LiteralPath $OldInstallBackup -Recurse -Force -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $OldInstallBackup) {
        Write-Warning "The stopped previous version remains at $OldInstallBackup because Windows still holds a file lock. It can be deleted after restart."
    }
}
