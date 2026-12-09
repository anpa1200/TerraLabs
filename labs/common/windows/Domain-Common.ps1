# Avoid plaintext cmdlet arguments: PowerShell module logging records parameter binding.
function Read-LabSecret([string]$Name) {
    $raw = & $aws ssm get-parameter --name $Name --with-decryption --query Parameter.Value --output text
    if ($LASTEXITCODE -ne 0) { throw 'Unable to read a required encrypted lab parameter' }
    Add-Type -AssemblyName System.Web.Extensions
    return [System.Web.Script.Serialization.JavaScriptSerializer]::new().DeserializeObject($raw)
}

function Receive-LabOfflineJoin {
    $join = Read-LabSecret $settings.join_parameter
    if ($join.schema -ne 'terralabs/offline-join-v1' -or $join.lab_id -ne $settings.lab_id -or $join.bucket -ne $settings.bucket -or $join.key -ne 'private/offline-join/WIN01.txt' -or $join.sha256 -notmatch '^[0-9a-f]{64}$' -or $join.size -le 0 -or $join.size -gt 262144) { throw 'Invalid offline join reference' }
    $file = Join-Path $root 'join.txt'
    try {
        & $aws s3 cp "s3://$($join.bucket)/$($join.key)" $file --only-show-errors
        if ($LASTEXITCODE -ne 0) { throw 'Cannot download the encrypted offline join object' }
        if ((Get-Item $file).Length -ne $join.size -or (Get-FileHash $file -Algorithm SHA256).Hash.ToLowerInvariant() -ne $join.sha256) { throw 'Offline join integrity verification failed' }
        & djoin.exe /requestODJ /loadfile $file /windowspath $env:WINDIR /localos | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "Offline domain join failed: $LASTEXITCODE" }
    } finally { Remove-Item $file -Force -ErrorAction SilentlyContinue; $join=$null }
}
