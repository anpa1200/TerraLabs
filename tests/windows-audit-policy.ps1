$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/../labs/common/windows/Telemetry-Common.ps1"
$root = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory $root | Out-Null
$script:fail = $false
$script:calls = 0
function auditpol.exe {
    $script:calls++
    $path = ($args | Where-Object { $_ -like '/file:*' }).Substring(6)
    if ($script:fail -or (Test-Path $path)) {
        $global:LASTEXITCODE = 183
        'An existing backup must not be reused'
        return
    }
    @('Subcategory GUID,Setting Value') + @(1..59 | ForEach-Object { "{fixture-$_},3" }) | Set-Content $path
    $global:LASTEXITCODE = 0
}
try {
    $first = Get-LabAuditPolicy -Root $root -SnapshotPath (Join-Path $root 'saved.csv')
    $second = Get-LabAuditPolicy -Root $root -SnapshotPath (Join-Path $root 'saved.csv')
    if (-not $first.all_enabled -or -not $second.all_enabled -or $second.subcategories -ne 59) { throw 'Repeated audit checks failed' }
    if (@(Get-ChildItem $root -Filter 'audit-policy-*').Count) { throw 'Temporary snapshots leaked' }
    $script:fail = $true
    $caught = $false
    try { Get-LabAuditPolicy -Root $root | Out-Null } catch { $caught = $_.Exception.Message -match 'exit code 183' }
    if (-not $caught) { throw 'Native errors must preserve the exit code' }
    if ($script:calls -ne 3) { throw 'Unexpected number of native calls' }
    'Audit backup repeatability and error handling passed'
} finally { Remove-Item $root -Recurse -Force }
