# Windows image options

Select an option from **Windows image option** in the deployment form. Both profiles create a standalone workgroup endpoint, keep Defender active, enable auditing/Sysmon/Fluent Bit, and use a deployment-owned Dedicated Host.

| Option | Image selection | Startup |
|---|---|---|
| Windows 11 BYOL | Your prepared, licensed AMI ID in the selected region | Prepared SYSTEM startup task reads JSON user data |
| Windows Server 2025 | Official Amazon-owned `Windows_Server-2025-English-Full-Base` image selected automatically | EC2Launch v2 runs PowerShell user data to install a SYSTEM retry task |

## Official AWS Windows Server 2025

No custom image preparation or AMI ID is needed. Terraform reads `/aws/service/ami-windows-latest/Windows_Server-2025-English-Full-Base` from AWS Systems Manager Parameter Store in the deployment region, then checks the AMI owner, name, architecture and platform. The saved plan pins the resolved AMI; a new plan can select a newer AWS release. The chosen AMI ID/name and bootstrap mode appear in deployment outputs. AWS image availability and permissions can vary by region. Windows Server licensing charges apply in addition to host/infrastructure costs.

EC2Launch writes non-secret settings and a bootstrap script to a protected local directory and registers `RangeLab-FirstBoot`. The task verifies the AWS CLI installer's Authenticode signature before installing it when needed, downloads deployment assets using the instance role, and invokes the shared Windows telemetry configuration. It retries every five minutes and at startup. Completed instance/revision markers prevent unnecessary reconfiguration. The guest must be a standalone Server 2025 machine, without domain membership or the domain controller role.

The AWS Full Base Server image uses UEFI; the Windows 11-specific NitroTPM image requirement is not imposed on it. See [AWS Windows AMI changes](https://docs.aws.amazon.com/ec2/latest/windows-ami-reference/winserver-ami-changes.html). Defender and event coverage still require live guest/readiness verification. Windows Server differs from the Windows 11 client in installed features, event channels and attack surface.

Sources: [AWS public AMI parameters](https://docs.aws.amazon.com/systems-manager/latest/userguide/parameter-store-public-parameters-ami.html), [EC2Launch v2](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/ec2launch-v2.html), [Windows user data](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/user-data.html), [Defender on Windows Server](https://learn.microsoft.com/en-us/defender-endpoint/microsoft-defender-antivirus-windows-server-configure).

## Prepare a Windows 11 BYOL image

This configuration expects a Windows 11 x86_64 client AMI that you are entitled to run on AWS dedicated infrastructure. Terraform creates a new Dedicated Host per deployment. The configuration does not supply a Windows license, bypass Windows hardware requirements, or convert a Windows Server image into Windows 11.

AWS's EC2Launch and Systems Manager support lists focus on Windows Server. This project therefore supplies its own explicit Windows startup task instead of claiming those agents support the Windows 11 bootstrap path.

1. Start from your licensed Windows 11 source VM. Install the required EC2 storage/network drivers and prepare the image for your selected Nitro hardware. Configure UEFI, Secure Boot and NitroTPM as required by Windows 11 and your import process. The app checks AMI UEFI/TPM metadata, but cannot infer Secure Boot enrollment or OS contents from it.
2. Put `Prepare-LabImage.ps1` and `FirstBoot.ps1` from `image-preparation/` in the same directory on the source VM.
3. Run an elevated Windows PowerShell session:

   ```powershell
   Set-ExecutionPolicy -Scope Process Bypass
   .\Prepare-LabImage.ps1
   Get-ScheduledTask -TaskName RangeLab-FirstBoot
   Test-Path 'C:\Program Files\Amazon\AWSCLIV2\aws.exe'
   ```

4. The preparation script installs the official Authenticode-verified AWS CLI if needed and registers a SYSTEM startup task. It stores no AWS credentials. It does not generalize, shut down, export, license, or capture your source VM automatically.
5. Complete your existing generalized Windows BYOL image capture/import workflow. Ensure the task, AWS CLI, drivers and `C:\ProgramData\RangeLab\FirstBoot.ps1` remain present after first boot/OOBE. Use a source VM that has **not already been initialized as a deployed TerraLabs lab**, so no old passwords, certificates or telemetry are baked into the AMI.
6. Supply the AMI ID, region and desired availability zone to the deployment form. Choose a Windows instance type that supports Dedicated Hosts, UEFI and NitroTPM. Terraform allocates a host configured for that type; account quota and AWS capacity are required. The Windows root disk cannot be smaller than the AMI root disk.

At boot, the task obtains an IMDSv2 token, reads the non-secret `range-lab/v1` JSON user-data, and downloads the configuration from the deployment's private S3 bucket using the instance role. It reads only its own SecureString parameter, waits for the collector CA, and configures the endpoint. It retries every five minutes until complete, then skips unchanged instance/revision combinations.

The AMI must be a standalone workgroup image with working networking, IMDSv2 reachability, Windows PowerShell 5.1 and an edition supporting Remote Desktop hosting. A domain-joined image is rejected. Bootstrap performs package downloads over HTTPS. Defender must be installed and capable of active antivirus operation; third-party antivirus or image policies that force passive mode must be resolved in the image.

## Troubleshooting on Windows

```powershell
Get-ScheduledTaskInfo -TaskName RangeLab-FirstBoot
Get-Content C:\ProgramData\RangeLab\bootstrap-error.txt
Get-Content C:\ProgramData\RangeLab\coverage.json
Get-Content C:\ProgramData\RangeLab\status.json
Get-Service Sysmon64,Sysmon,fluent-bit -ErrorAction SilentlyContinue
Get-MpComputerStatus
auditpol /get /category:*
Get-Content C:\ProgramData\RangeLab\fluent-bit.log -Tail 50
```

For transient network/certificate issues, the startup task retries. For package checksum changes, review the new official release and update `labs/common/windows/packages.json`; never remove checksum verification to make a changed download succeed.

Image preparation and Windows runtime behavior still require validation on your actual AMI. PowerShell parser checks only establish syntax correctness.
