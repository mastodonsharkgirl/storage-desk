# Creates reversible, per-user shortcuts. No admin privileges or machine-wide changes.
[CmdletBinding()]
param(
    [switch]$Remove,
    [switch]$Overview,
    [ValidatePattern('^[A-Za-z]+$')][string]$Drives = 'CD'
)
$ErrorActionPreference = 'Stop'
$scriptFile = Join-Path $PSScriptRoot 'monitor.py'
$label = 'Storage Desk Monitor'
$links = [ordered]@{
    Startup = [Environment]::GetFolderPath('Startup')
    Desktop = [Environment]::GetFolderPath('Desktop')
}
$shell = New-Object -ComObject WScript.Shell
if (-not $Remove) {
    $interpreter = (Get-Command pythonw.exe -CommandType Application | Select-Object -First 1).Source
    if (-not $interpreter -or -not (Test-Path -LiteralPath $scriptFile -PathType Leaf)) {
        throw 'Install Python and keep this script alongside monitor.py.'
    }
}
foreach ($role in $links.Keys) {
    $linkFile = Join-Path $links[$role] "$label.lnk"
    $link = $shell.CreateShortcut($linkFile)
    if (Test-Path -LiteralPath $linkFile) {
        if (-not $link.Arguments.StartsWith(('"' + $scriptFile + '" '))) {
            throw "An unrelated shortcut already exists at $linkFile"
        }
    }
    if ($Remove) {
        if (Test-Path -LiteralPath $linkFile) {
            Remove-Item -LiteralPath $linkFile
            Write-Output "Removed $linkFile"
        }
        continue
    }
    $arguments = '"' + $scriptFile + '" --drives ' + $Drives.ToUpperInvariant()
    if ($role -eq 'Startup') { $arguments += ' --background' }
    if ($Overview) { $arguments += ' --overview' }
    $link.TargetPath = $interpreter
    $link.Arguments = $arguments
    $link.WorkingDirectory = $PSScriptRoot
    $link.IconLocation = "$env:SystemRoot\System32\shell32.dll,8"
    $link.Description = "Storage Desk local history and low space alerts for $Drives"
    $link.Save()
    $check = $shell.CreateShortcut($linkFile)
    if ($check.TargetPath -ne $interpreter -or $check.Arguments -ne $arguments) {
        throw "Could not verify $role shortcut."
    }
    Write-Output "Verified $linkFile"
}
