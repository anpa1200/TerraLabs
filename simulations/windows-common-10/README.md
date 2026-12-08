# Controlled Windows exercise

`Invoke-Simulations.ps1` is an optional manual exercise for an authorized TerraLabs Windows endpoint. It is not run during deployment. Defender stays enabled and can prevent individual actions; prevention is a result to investigate.

Run it from an elevated PowerShell session on the intended lab endpoint, using the lab and Windows instance identifiers from that deployment:

```powershell
$runId = (Get-Date).ToUniversalTime().ToString("'TLAB'yyyyMMdd'T'HHmm'Z'")
.\Invoke-Simulations.ps1 -RunId $runId -ExpectedLabId '<lab_id>' -ExpectedInstanceId '<windows_instance_id>'
```

The script checks the local lab configuration and EC2 instance identity before starting. Review the script and confirm the selected endpoint before execution.

It exercises ten behavior categories: discovery, encoded PowerShell, a loopback-only download, Run-key changes, a scheduled task, a service, a disposable local account, wrong-password attempts, an archive of synthetic files, and the harmless EICAR antivirus test. It attempts to remove temporary persistence and account changes after the exercise. Review the resulting report and verify cleanup on the guest; a script exit alone does not establish cleanup or telemetry delivery.

Use the deployment's [baseline dashboards](../../labs/common/collector/dashboards/) to investigate, then narrow searches to the exercise marker and exact time window. Broad behavior matches can include legitimate activity and are not proof that every exercise succeeded.

Run-specific queries, raw event references, reports and exported dashboards stay local and are excluded from Git. This repository includes the reusable script and shared dashboard definitions, without historical exercise data.
