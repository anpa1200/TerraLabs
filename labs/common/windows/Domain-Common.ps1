# Avoid plaintext cmdlet arguments: PowerShell module logging records parameter binding.
function Read-LabSecret([string]$Name) {
    $raw = & $aws ssm get-parameter --name $Name --with-decryption --query Parameter.Value --output text
    if ($LASTEXITCODE -ne 0) { throw 'Unable to read a required encrypted lab parameter' }
    Add-Type -AssemblyName System.Web.Extensions
    return [System.Web.Script.Serialization.JavaScriptSerializer]::new().DeserializeObject($raw)
}
