$ErrorActionPreference = 'Stop'
$failed = $false
Get-ChildItem /workspace/image-preparation,/workspace/labs/common/windows -Filter '*.ps1' -Recurse | ForEach-Object {
    $tokens = $null; $errors = $null
    [System.Management.Automation.Language.Parser]::ParseFile($_.FullName, [ref]$tokens, [ref]$errors) | Out-Null
    if ($errors.Count) { $errors | Format-List; $failed = $true }
    else { Write-Host "Parsed: $($_.Name)" }
}
if ($failed) { exit 1 }
$template = Get-Content /workspace/labs/windows-standalone/aws/windows-server-user-data.ps1.tftpl -Raw
$body = [regex]::Match($template, '(?s)<powershell>(.*?)</powershell>').Groups[1].Value
if (-not $body) { throw 'Server user data has no PowerShell block' }
$tokens = $null; $errors = $null
[System.Management.Automation.Language.Parser]::ParseInput($body, [ref]$tokens, [ref]$errors) | Out-Null
if ($errors.Count) { $errors | Format-List; exit 1 }
Write-Host 'Parsed: Windows Server EC2Launch user-data template'
