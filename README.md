# TerraLabs

A Docker-hosted catalog and deployment UI for modular Terraform attack-simulation labs.

The first configuration provisions **one standalone Windows endpoint, its own Dedicated Host, and one ELK collector on AWS**. Choose **Windows 11 BYOL** or **Windows Server 2025 from an official AWS image**. Terraform allocates a new On-Demand host for each deployment and releases it during destruction. Azure, GCP, AD domains and Entra identity profiles are extension points, **not implemented deployment targets** in this version.

## Start the UI

```bash
python3 scripts/setup.py
docker compose up -d --build
```

Open **http://localhost:8088**. Sign in with `LAB_ADMIN_TOKEN` from your local `.env` file. The setup script generates the administrator token, database password and encryption key once; it preserves an existing file. Keep `.env` private and back it up with the database.

The app binds to loopback. For access from another machine, use an SSH tunnel or deploy an authenticated TLS reverse proxy. The app is currently a single-administrator workspace, not a multi-tenant service.

Three local services run: a FastAPI web application, PostgreSQL, and a Terraform worker. The UI does not need access to the Docker socket. Browser closure does not cancel jobs. Cloud resources are created only when you apply a saved plan. Quota increase requests are separate, explicit actions that may open an AWS support case.

## Explore a lab before deployment

Select **Lab details** on a configuration card, or open the [Windows endpoint lab guide](http://localhost:8088/#lab/windows-standalone-aws). It includes:

- Selectable architecture diagrams for AWS infrastructure, the event pipeline and local deployment control. Each component has an explanation; each view can be downloaded as an SVG.
- Component responsibilities, network ports and restrictions, Terraform-derived sizing defaults and the full input reference.
- Per-source telemetry configuration, investigation fields, coverage limits and copyable Kibana queries.
- Prerequisites, deployment/investigation/destruction workflow, readiness evidence, retention and extension boundaries.

These are reference diagrams, not a live inventory. Private addresses illustrate the default VPC; actual connection details appear after deployment. Guides are stored beside each lab in `guide.json`, so future configurations can supply their own documentation and diagrams without adding frontend routes.

## Deploy the Windows lab

1. Choose an image option. **Windows Server 2025** automatically uses AWS's regional, Amazon-owned Full Base AMI and configures the lab through EC2Launch v2. **Windows 11 BYOL** requires a licensed, prepared x86_64 AMI; follow [the image guide](docs/windows-image.md). An unprepared Windows 11 AMI cannot bootstrap this lab.
2. Choose an availability zone and ensure your account has Dedicated Host quota for the Windows instance family. Allocation also depends on AWS capacity. **Each deployment is billed for a whole Dedicated Host, even with only one Windows VM.** See [AWS host billing](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/dedicated-hosts-billing.html).
3. Add AWS credentials under **Cloud connections**. Temporary credentials are supported; use **Replace credentials** when they expire. **Test access** calls STS. Credentials are encrypted in the application database and never returned by the API.
4. Select **Windows endpoint · Standalone**, then choose the **Windows image option**. Choose the region and availability zone from the account-backed dropdowns, then supply the local Windows administrator password. TerraLabs lists account-enabled regions, then checks that both the Windows and ELK instance types are offered in each standard zone and that the Windows type supports Dedicated Hosts. Unsupported choices are disabled. Changing the connection, region or VM types clears the zone and reruns the checks. Recent AWS host-capacity failures are highlighted; AWS-suggested alternatives appear first, with their observation time. These are historical hints, not a live capacity guarantee. **Refresh AWS placement** retries lookup. Loading/errors/empty results block submission. Only BYOL shows the custom AMI and preparation fields. Choose a capacity preset, individual instance/disk dropdowns, or Custom values. No existing host ID is needed; it appears in outputs.
   Your browser automatically detects its public IPv4 through `https://api.ipify.org` and fills a `/32` management allowlist. Review or edit it when using a VPN/proxy, and use **Use my public IP** to retry. Detection sends no TerraLabs token or AWS credentials; it never overwrites an edit made while lookup is pending. On failure, enter the address manually. The VMs' own public IPv4 addresses are already assigned automatically by AWS.
5. In the configuration form, **Dedicated Host & service quotas** checks the selected region and instance types automatically. If the host limit is zero, the requested total defaults to **1** for one unused host. Select **Submit quota request to AWS**, then **Refresh quotas** after approval. Pending/approved-but-unapplied quotas and unknown reads block saving; form inputs stay in place and no lab is saved by the quota request. After saving, select **Check AWS readiness**, or **Generate plan** to check again. The worker checks the bound account, exact regional host-family quota, collector On-Demand vCPU quota, estimated usage, zone, instance/image compatibility and sizing. Blocked or unknown results stop provisioning. If needed, choose the new **total** limit and explicitly **Submit quota request to AWS**. Refresh readiness after AWS approval; the applied quota must actually increase. Read checks do not reserve capacity or establish regional account verification, allocation authorization, licensing eligibility or private AMI contents.
6. Review the resource changes and select **Deploy saved plan**. Quotas are rechecked, then the exact saved plan is applied with checksum and state-lock checks. New configurations allocate the Dedicated Host **before any other managed AWS resource**. Allocation failure stops the remaining creation. AWS API retries are bounded so an exhausted zone reports its capacity error promptly; choose a supported alternative zone in a new deployment after cleaning up the failed attempt. After allocation, the UI tracks lab creation and retains a safe resource inventory for recovery if a later step fails.
7. Use **Check telemetry** after bootstrap. Infrastructure creation and telemetry readiness are separate states. Initialization downloads packages and container images and can take several minutes.

The Windows administrator password requires **16–120 characters, uppercase, lowercase, a number and a symbol**. The form shows a live checklist and blocks invalid submission; the API enforces the same rules before storing a deployment.

The **Run flow** panel shows the selected operation's actual steps, status, start/finish times and duration. **Live activity** translates Terraform resource actions into plain language (for example, allocating the Dedicated Host or creating the Windows endpoint). Filter activity, warnings/errors or all events; **Follow latest** keeps the newest entry visible. Refreshing preserves the filter, follow setting and expanded diagnostics. Delayed heartbeats and failed refreshes are shown explicitly; they do not imply that Terraform stopped.

Plan completion, infrastructure completion, telemetry readiness and verified cleanup have distinct outcomes. Failed or blocked runs show the step that stopped and leave later steps as **Not run**. **Technical diagnostics** retains the full redacted log and JSON download. Select an earlier run in **Run history** to inspect its own evidence. Runs from older workers show their recorded phase/events without inventing missing step history; detailed step history begins with the updated worker.

Each deployment gets an immutable catalog snapshot, a separate working directory and Terraform state, plus run history. Multiple deployments can use the same lab definition. Adding a catalog definition does not require changing frontend code.

## What is deployed

| Component | Configuration |
|---|---|
| Network | Dedicated VPC, separate endpoint/collector subnets, internet routing for package downloads and updates |
| Dedicated Host | One On-Demand host per deployment, configured for the selected Windows instance type; auto-placement and host recovery disabled; no reservation purchased |
| Windows | Windows 11 BYOL or official AWS Server 2025 Full Base; workgroup/local account, Dedicated Host placement, encrypted system disk |
| Defender | Antivirus, real-time, behavior, IOAV and script scanning enabled; PUA protection enabled; signature update and a benign custom scan |
| Auditing | Success and failure for all available advanced audit subcategories; process command lines; PowerShell script-block, invocation, module logging and local transcripts |
| Sysmon | SHA-256 hashing and broad event collection, including process, network, DNS, image load, access, registry, WMI, pipe and file activity |
| Fluent Bit | Windows event XML, persistent bookmarks, filesystem buffering, bounded 1 GB queue, retries, CA-verified HTTPS and authentication |
| Collector | Amazon Linux 2023, Docker Compose, Elasticsearch/Logstash/Kibana 9.5.7, encrypted separate data volume |
| Investigation | ECS mappings, original XML, deterministic event IDs, Kibana data view, Windows security and Common attack behaviors dashboards, daily indices and ILM retention |
| Readiness | Fresh Windows service/protection report, observed Security/Sysmon/Defender events, fresh health events through Fluent Bit, and both baseline dashboards available |

See [telemetry coverage and limits](docs/telemetry.md). No finite audit configuration guarantees every security-relevant action creates an event. Object access also requires appropriate SACLs, and several channels depend on installed features or policy.

The small AWS topology uses public IPv4 addresses to avoid a NAT gateway. RDP is restricted to your `/32`; Kibana HTTPS is restricted to the same address. Logstash port 5044 is allowed only from the endpoint security group over the private network. Elasticsearch has no externally exposed port. Endpoint/collector internet egress is limited to TCP 80/443 plus endpoint-to-collector 5044; this is not a malware-containment sandbox.

## Connect and investigate

The deployment details show the RDP address, Kibana URL, CA certificate S3 URI, and SSM parameter names. Use the Windows username/password you selected. The Kibana administrator is `elastic`; its generated password is in the collector's SecureString parameter.

Retrieve those values using an authorized AWS CLI session, replacing the identifiers with the deployment outputs:

```bash
aws s3 cp s3://YOUR-ARTIFACT-BUCKET/public/ca.crt ./range-lab-ca.crt
aws ssm get-parameter --region YOUR-REGION \
  --name /range-lab/YOUR-LAB/collector --with-decryption \
  --query Parameter.Value --output text
```

The latter command reveals collector credentials locally. Do not copy its output into tickets or logs. Trust the retrieved lab CA in your investigation browser/OS before connecting; the server certificate includes the collector's private/public IP addresses. The first release's certificates last one year. A changed public IP after stopping/starting the collector requires certificate regeneration using the collector bootstrap script.

New deployments automatically include **Windows security** and **Common attack behaviors** dashboards. Each is scoped to that deployment, opens on the last 24 hours, refreshes every minute, and has endpoint/log-source filters. Dashboard links appear in Connection details after a fresh collector readiness check. The behavior dashboard includes searches for the ten common behavior categories and links into Discover. These are triage views; deployment does not execute attacks or copy historical exercise results. Bootstrap retries preserve existing dashboard edits.

In Kibana Discover, select **TerraLabs · Windows telemetry**:

```text
event.dataset: "windows.security"
event.dataset: "windows.sysmon" and event.code: "1"
event.dataset: "windows.defender"
process.command_line: *powershell*
tags: "windows_normalization_failed" or tags: "_xmlparsefailure"
```

## Lifecycle and recovery

- **Check AWS readiness / Submit quota request to AWS:** inspect quota limits, usage and request status, then submit an increase only when explicitly selected. See [AWS readiness, quota permissions and recovery](docs/aws-readiness.md).
- **Plan / Deploy saved plan:** reconcile the deployment against its pinned configuration snapshot.
- **Check telemetry:** read S3 readiness reports; it does not launch simulations or change Windows configuration.
- **Destroy lab → Destroy lab & verify cleanup:** generate and review a saved destroy plan, then apply it. Terraform terminates Windows before releasing the deployment's Dedicated Host. TerraLabs captures resource IDs before deletion, verifies host release, other AWS resources and empty Terraform state afterward, and removes local deployment files and stored inputs only when those checks pass. **Export evidence first.** Your source Windows image remains. A failed host release leaves cleanup incomplete and can continue charges.
- **Verify cleanup / Download cleanup report:** rerun AWS checks and export the timestamped evidence, leftovers, unknown checks and retained resources. Missing permissions or remaining disks/snapshots prevent a verified result. See [cleanup scope, permissions and recovery](docs/cleanup.md).
- **Stop the local app:** `docker compose stop`. This does not stop or destroy AWS resources.
- **Backups:** preserve `.env`, the `database` volume and the `terraform-data` volume together. Do not use `docker compose down -v` unless you intend to discard local management state.
- **Interrupted worker:** stop the worker and confirm its Terraform process exited before recovering the job using `POST /api/jobs/{id}/recover` with `{"runner_stopped":true}`. Restart the worker and create a new plan. Never assume a partial apply automatically rolled back.

Failed runs show the recorded error and recovery guidance above the action buttons. **Download full debug report** and **Download run diagnostics** export every recorded event, timestamps, job/configuration identity and safe deployment context. New runs include command arguments, elapsed time, exit codes, Terraform locations and exception traces without local variables. AWS failures include operation/request details when available. Credentials, sensitive inputs, raw state/plans and diagnostic expression values are excluded. Older events cannot recover details that were never recorded.

If a plan failed before any apply, cloud cleanup verification is not applicable. Use **Discard undeployed lab** to remove local files and stored inputs. The worker blocks discard if any apply/destroy was requested, cloud resources were recorded, or a Terraform state/backup exists. The result is local discard, never verified AWS cleanup.

The current backend uses persistent local Terraform state in the worker volume. The per-deployment database constraint and Terraform file lock prevent concurrent operations on the same state. This is a **single-host** deployment design. A future distributed runner requires a remote state backend and shared artifact storage before scaling across hosts.

Sensitive form inputs and AWS credentials are encrypted in PostgreSQL. Terraform state and saved plans can still contain secrets: protect the worker volume, Docker access, host disk and backups. `.tfvars` files are private and removed after each job. The API exposes sanitized plan summaries and non-sensitive outputs only.

Older deployments pinned to the supplied-host configuration retain that ownership model: their external hosts are not released or imported automatically. Create a new deployment to use the per-deployment host configuration. Host allocation, tagging, modification and release require appropriate EC2 IAM permissions; see [host lifecycle and cleanup permissions](docs/cleanup.md#aws-read-permissions).

## Project layout

```text
app/                         API, worker, catalog reader and static UI
labs/windows-standalone/     Catalog manifest and AWS Terraform root
labs/modules/aws/           Reusable network and EC2 modules
labs/common/windows/        Defender, auditing, Sysmon and Fluent Bit configuration
labs/common/collector/      ELK, normalization, retention and readiness
image-preparation/          Windows 11 AMI startup-task preparation
tests/                      API/job tests, PowerShell parser and real ELK integration
docs/                       Image preparation, telemetry and extension guidance
```

## Validation

```bash
terraform -chdir=labs/windows-standalone/aws init -backend=false
terraform -chdir=labs/windows-standalone/aws validate
terraform -chdir=labs/windows-standalone/aws test
python3 tests/check_host_dependencies.py
docker build --target test -t range-lab-test .
docker run --rm range-lab-test
docker run --rm -v "$PWD:/workspace:ro" mcr.microsoft.com/powershell:7.4-ubuntu-22.04 \
  pwsh -NoProfile -File /workspace/tests/parse-powershell.ps1
python3 tests/integration_telemetry.py
```

The integration test uses synthetic Windows event fixtures through real local TLS, Logstash, Elasticsearch and Kibana. It removes only its own test containers. It is **not proof of Windows execution or AWS deployment**. See [validation status](docs/validation.md) for the recorded results and remaining live checks.

## References

- [Terraform input variables](https://developer.hashicorp.com/terraform/language/block/variable)
- [Terraform structured operation output](https://developer.hashicorp.com/terraform/internals/machine-readable-ui)
- [AWS Windows Desktop BYOL guidance](https://docs.aws.amazon.com/prescriptive-guidance/latest/migration-microsoft-workloads-aws/licensing-microsoft-workloads.html)
- [AWS Systems Manager supported operating systems](https://docs.aws.amazon.com/systems-manager/latest/userguide/operating-systems-and-machine-types.html)
- [Microsoft audit policy guidance](https://learn.microsoft.com/en-us/windows-server/identity/ad-ds/plan/security-best-practices/audit-policy-recommendations)
- [Sysmon](https://learn.microsoft.com/en-us/sysinternals/downloads/sysmon)
- [Fluent Bit Windows packages](https://docs.fluentbit.io/manual/installation/downloads/windows)
- [Fluent Bit Windows event input](https://docs.fluentbit.io/manual/data-pipeline/inputs/windows-event-log-winevtlog)
- [Logstash HTTP input](https://www.elastic.co/docs/reference/logstash/plugins/plugins-inputs-http)
