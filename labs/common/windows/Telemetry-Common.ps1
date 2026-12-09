# Each auditpol backup needs its own filename. Reusing an existing CSV makes
# later health checks fail even when the effective audit policy is unchanged.
function Get-LabAuditPolicy {
    param([Parameter(Mandatory=$true)][string]$Root, [string]$SnapshotPath = '')
    $temporary = Join-Path $Root ("audit-policy-{0}.csv" -f [Guid]::NewGuid().ToString('N'))
    try {
        $diagnostic = @(& auditpol.exe /backup "/file:$temporary" 2>&1)
        if ($LASTEXITCODE -ne 0) {
            throw "auditpol /backup failed with exit code $LASTEXITCODE. $($diagnostic -join ' ')"
        }
        $rows = @(Import-Csv $temporary | Where-Object { $_.'Subcategory GUID' })
        if ($rows.Count -eq 0) { throw 'auditpol returned no audit subcategories' }
        if ($SnapshotPath) { Copy-Item $temporary $SnapshotPath -Force }
        [pscustomobject]@{
            subcategories = $rows.Count
            fully_enabled = @($rows | Where-Object { $_.'Setting Value' -eq '3' }).Count
            all_enabled = $rows.Count -ge 50 -and @($rows | Where-Object { $_.'Setting Value' -ne '3' }).Count -eq 0
        }
    } finally {
        Remove-Item $temporary -Force -ErrorAction SilentlyContinue
    }
}

function Enable-LabFirewallLogging {
    # DC promotion can leave the default log directory without a writable
    # MpsSvc ACE. Grant the firewall service access to its log directory only.
    $directory = Join-Path $env:WINDIR 'System32\LogFiles\Firewall'
    New-Item -ItemType Directory -Path $directory -Force | Out-Null
    $service = [Security.Principal.NTAccount]::new('NT SERVICE\mpssvc').Translate([Security.Principal.SecurityIdentifier])
    $acl = Get-Acl $directory
    $acl.SetAccessRule([Security.AccessControl.FileSystemAccessRule]::new($service,[Security.AccessControl.FileSystemRights]::Modify,[Security.AccessControl.InheritanceFlags]'ContainerInherit,ObjectInherit',[Security.AccessControl.PropagationFlags]::None,[Security.AccessControl.AccessControlType]::Allow))
    Set-Acl $directory $acl
    Set-NetFirewallProfile -All -Enabled True -LogAllowed True -LogBlocked True -LogMaxSizeKilobytes 32767 -LogFileName (Join-Path $directory 'pfirewall.log')
}
