# TerraLabs

**Modular Terraform labs for Windows security telemetry, attack simulation, and detection engineering.**

TerraLabs brings lab configuration, cloud checks, Terraform execution, and cleanup verification into a Docker-hosted web UI. Choose a configuration from the catalog, fill in a form generated from its Terraform variables, review a plan, and deploy an environment with its investigation pipeline already configured.

The first lab creates **one standalone Windows endpoint, one deployment-owned AWS Dedicated Host, and one separate ELK collector**. Windows Defender, auditing, Sysmon, and Fluent Bit are configured during bootstrap. Kibana starts with dashboards for Windows security and common attack behaviors.

**AWS configurations: Standalone `0.4.6` · Active Directory `0.1.0`**

The new [Active Directory lab](docs/domain-lab.md) adds **one DC, one domain-joined Windows Server endpoint, 44 users (30 regular + 10 delegated + 3 Domain Admins + 1 forest administrator)** and the same ELK stack. Both Windows hosts send telemetry through Fluent Bit; four dashboards cover endpoint activity, domain identity and delivery health. Its three VMs use standard On-Demand tenancy, without a Dedicated Host.

> **Cost model:** Both standalone Windows image options allocate an entire On-Demand Dedicated Host for the Windows VM. AWS charges for the allocated host regardless of how many VMs it runs; the collector and other infrastructure add separate costs. Host charges continue until release. Review [AWS Dedicated Host billing](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/dedicated-hosts-billing.html) before applying a plan. TerraLabs does not purchase a host reservation.

## Contents

- [What TerraLabs provides](#what-terralabs-provides)
- [Supported labs](#supported-labs)
- [Architecture](#architecture)
- [Quick start](#quick-start)
- [Deploy your first lab](#deploy-your-first-lab)
- [Connect and investigate](#connect-and-investigate)
- [Destroy and verify cleanup](#destroy-and-verify-cleanup)
- [Operations and troubleshooting](#operations-and-troubleshooting)
- [Add labs and providers](#add-labs-and-providers)
- [Development and validation](#development-and-validation)
- [Documentation](#documentation)
- [References](#references)

## What TerraLabs provides

| Capability | What it does |
|---|---|
| Lab catalog | Lists deployable configurations with descriptions, prerequisites, sizing, telemetry coverage, and interactive architecture guides. |
| Generated configuration forms | Reads types, defaults, required fields, sensitive values, and validation from Terraform. Catalog metadata adds labels, groups, dropdowns, and capacity presets. |
| Account-aware AWS placement | Lists enabled regions and available standard zones, checks every selected VM type, and displays recent host-capacity failures and AWS-suggested alternatives. |
| Quota checks | Shows applied limits, usage, required totals, and request progress before saving or provisioning. Quota increases require an explicit action. |
| Persistent execution | A separate worker runs Terraform jobs. Closing the browser does not cancel a deployment. |
| Reviewable plans | Applies the saved plan with digest checks and Terraform locking. Every deployment retains its own configuration snapshot, state, and run history. |
| Observable runs | Shows steps, elapsed time, resource activity, diagnostic locations, errors, and downloadable redacted reports. |
| Telemetry readiness | Checks endpoint protection/services, fresh status reports, events reaching Elasticsearch, and baseline dashboard availability. |
| Redeploy after destruction | Reopens saved non-sensitive settings with fresh placement/quota checks and new passwords, then creates a separate deployment and plan. |
| Verified cleanup | Destroys managed resources, releases the lab-owned host, checks recorded AWS resources independently, and purges deployment files only after verification. |

The current application is a **single-administrator, single-host workspace**. AWS is the implemented provider. Azure, GCP, multi-DC forests, Entra identity profiles, multi-user RBAC, distributed workers, cost estimates, and scheduled expiry are future extension work.

## Supported labs

### Active Directory · DC + endpoint

Use this configuration for AD authentication, user/group administration, directory-change and endpoint detection testing. It provisions 44 distinct accounts with separate generated passwords, protected domain joining, broad auditing and per-host readiness. Read the [architecture, privilege tiers and telemetry contract](docs/domain-lab.md). The existing AWS domain lab was repaired and validated on 2026-12-09; the [validation record](docs/validation.md) distinguishes live evidence from clean-deployment and detection-efficacy limits.

### Windows endpoint · Standalone

Use this configuration to investigate Windows behavior, test event collection, practice Kibana queries, or run controlled exercises on your own endpoint. It has no domain controller or domain membership.

| Image option | Where the image comes from | Bootstrap |
|---|---|---|
| **Windows 11 BYOL** | Your licensed, prepared x86_64 AMI in the selected AWS region | A prepared SYSTEM startup task downloads and runs the shared configuration. |
| **Windows Server 2025** | The official Amazon-owned Full Base AMI, resolved through the regional AWS public SSM parameter | EC2Launch v2 installs the startup task and begins configuration. No custom AMI preparation is required. |

The Terraform default is **Windows 11 BYOL**. Select **Windows Server 2025** explicitly when using the AWS-provided image. Both profiles use the same telemetry components and a newly allocated Dedicated Host. Windows Server has a different feature set and attack surface from Windows 11, and its AWS licensing charges apply in addition to host/infrastructure costs. See [image preparation and requirements](docs/windows-image.md) and [AWS Microsoft licensing guidance](https://docs.aws.amazon.com/prescriptive-guidance/latest/migration-microsoft-workloads-aws/licensing-microsoft-workloads.html).

### Default resources and configuration

Defaults below come from the [Terraform variables](labs/windows-standalone/aws/variables.tf.json); capacity presets and custom values can change them.

| Component | Default / behavior |
|---|---|
| Dedicated Host | One new On-Demand host for the selected Windows instance type; auto-placement and host recovery disabled. |
| Windows endpoint | `m6i.large`, encrypted 100 GiB system disk, local administrator `labadmin`. |
| ELK collector | Amazon Linux 2023 on `m6i.xlarge`, standard tenancy, separate encrypted 200 GiB data disk. |
| ELK services | Elasticsearch, Logstash, and Kibana `9.5.7`, running in Docker Compose on the collector. |
| Network | A dedicated VPC, two subnets in the selected availability zone, internet gateway, routing, and endpoint/collector security groups. Default VPC CIDR: `10.50.0.0/16`. |
| Bootstrap and status | A private S3 artifact bucket, per-machine IAM roles and instance profiles, and SSM SecureString parameters for credentials. |
| Retention | Daily Windows event indices with a default seven-day lifecycle policy. |
| Investigation | A Windows telemetry data view and two automatically provisioned Kibana dashboards. |

An enabled region or supported instance type does not guarantee Dedicated Host capacity. Placement and quotas are checked against the selected account; AWS allocation remains the final capacity decision.

## Architecture

The diagrams describe the shipped standalone lab. They are reference views, not a live inventory.

### 1. Local management

```mermaid
flowchart LR
    Operator["Administrator browser"]
    subgraph Local["Local Docker Compose"]
        Web["FastAPI and UI<br/>localhost:8088"]
        DB[("PostgreSQL<br/>jobs and credentials")]
        Worker["Terraform worker"]
        State[("Worker volume<br/>snapshots, plans, state")]
        Catalog["Lab catalog<br/>Terraform and guides"]
    end
    AWS["AWS APIs"]
    Operator --> Web
    Web <--> DB
    Worker <--> DB
    Catalog --> Web
    Catalog --> Worker
    Worker <--> State
    Web -->|"Preflight reads"| AWS
    Worker -->|"Lab operations"| AWS
```

The web service accepts actions and displays progress; the worker executes long-running jobs. AWS credentials and sensitive form inputs are encrypted in PostgreSQL. Terraform plans and state live in the persistent worker volume and can contain secrets. The UI does not need the Docker socket.

### 2. Deployed AWS resources

```mermaid
flowchart TB
    Admin["Administrator public IPv4 /32"]
    subgraph AWS["Selected AWS account and region"]
        Assets["Private S3<br/>assets and status"]
        Secrets["SSM SecureString<br/>credentials"]
        Roles["Instance IAM roles"]
        subgraph VPC["Lab VPC - one availability zone"]
            subgraph Endpoint["Endpoint subnet"]
                Windows["Windows endpoint<br/>Dedicated Host"]
            end
            subgraph Telemetry["Collector subnet"]
                Collector["ELK collector<br/>Amazon Linux"]
                Disk[("Encrypted ELK data volume")]
            end
            Gateway["Internet gateway"]
        end
    end
    Admin -->|"RDP TCP 3389"| Windows
    Admin -->|"Kibana HTTPS TCP 443"| Collector
    Windows -->|"HTTPS TCP 5044<br/>private network"| Collector
    Collector --- Disk
    Windows -.->|"Bootstrap and status"| Assets
    Collector -.->|"Bootstrap and status"| Assets
    Windows -.->|"Read own credentials"| Secrets
    Collector -.->|"Read own credentials"| Secrets
    Roles -.-> Windows
    Roles -.-> Collector
    Windows -->|"Package and update traffic"| Gateway
    Collector -->|"Package and update traffic"| Gateway
```

Both VMs receive public IPv4 addresses. This topology uses an internet gateway rather than a NAT gateway; the two subnets are not private-only subnets. Log ingestion uses private addresses inside the VPC.

| Connection | Access rule |
|---|---|
| Administrator → Windows | RDP, TCP `3389`, restricted to your configured public IPv4 `/32`. |
| Administrator → Kibana | HTTPS, TCP `443`, restricted to the same `/32`. |
| Windows → Logstash | Authenticated, CA-verified HTTPS, TCP `5044`; collector ingress accepts the endpoint security group. This is an HTTP input, not the Beats protocol. |
| Elasticsearch | No public listener; its host port is bound to loopback. |
| Internet egress | TCP `80`/`443` for downloads and updates, plus endpoint-to-collector `5044`. |

This network profile permits outbound web traffic. It is not a containment environment for arbitrary malware.

### 3. Event pipeline

```mermaid
flowchart LR
    Events["Windows events<br/>Security, Defender, Sysmon<br/>PowerShell and others"]
    Fluent["Fluent Bit<br/>XML and bookmarks<br/>disk buffer"]
    Logstash["Logstash<br/>persistent queue<br/>XML to ECS"]
    Elastic[("Elasticsearch<br/>logs-windows-*<br/>retention policy")]
    Kibana["Kibana<br/>Discover and dashboards"]
    Events --> Fluent
    Fluent -->|"HTTPS TCP 5044"| Logstash
    Logstash --> Elastic
    Elastic --> Kibana
```

| Source / component | Configuration and boundaries |
|---|---|
| Microsoft Defender Antivirus | Real-time, behavior, IOAV, script scanning, and PUA protection enabled. No antivirus exclusions or tamper-protection bypasses. This does not onboard Microsoft Defender for Endpoint. |
| Windows auditing | Success/failure for available advanced audit subcategories, process command lines, and SACLs on selected lab file/registry locations. |
| PowerShell | Script-block, invocation, and module logging. Local transcripts are retained on Windows but are not forwarded by this profile. |
| Sysmon | Broad collection with SHA-256 hashes, including process, network, DNS, image load, registry, WMI, pipe, and file activity. High-volume categories can increase storage use. |
| Operational channels | Required channels plus available optional channels listed in [channels.json](labs/common/windows/channels.json). Missing optional channels and coverage failures are reported. |
| Fluent Bit | Persistent bookmarks, a bounded 1 GB filesystem buffer, retries, and authenticated TLS with CA verification. |
| Normalization | Selected ECS fields, original XML in `event.original`, named fields in `winlog.event_data`, and diagnostic tags for parsing failures. Deterministic document IDs deduplicate replayed XML events. |
| Readiness | Fresh guest/collector reports, protection and service status, Security/Sysmon/Defender event presence, a recent end-to-end health event, and both dashboards. |

Finite buffers and Windows log rollover can lose events during prolonged outages. Firewall text logs and PowerShell transcripts are not forwarded; corresponding configured event channels are. SACL coverage is limited to configured objects. See [telemetry coverage and limits](docs/telemetry.md).

## Quick start

### Prerequisites

- Git, Python 3, Docker Engine or Docker Desktop, and Docker Compose v2 for the local application.
- Network access to download application dependencies, Terraform providers, Windows packages, and Elastic container images.
- For deployment: AWS credentials with the provisioning, placement, quota-read, and cleanup permissions described in [AWS readiness](docs/aws-readiness.md) and [cleanup](docs/cleanup.md#aws-read-permissions). Those read-permission lists supplement a provisioning policy; they are not a complete IAM deployment policy.
- For Windows 11: a prepared, eligible BYOL AMI. For either profile: sufficient regional Dedicated Host quota and available capacity.

Terraform runs inside the worker image; a host Terraform installation is only needed for the direct development checks below. AWS CLI is optional for retrieving deployment credentials and certificates from your workstation.

### Start the application

```bash
git clone https://github.com/anpa1200/TerraLabs.git
cd TerraLabs
python3 scripts/setup.py
docker compose up -d --build
docker compose ps
```

Open **[http://localhost:8088](http://localhost:8088)**. The setup script creates `.env` with private permissions and preserves it if it already exists. Open that file locally and use `LAB_ADMIN_TOKEN` to sign in.

| Local setting | Purpose |
|---|---|
| `LAB_ADMIN_TOKEN` | The secret used to sign in to the TerraLabs UI and authorize its API. It is separate from AWS, Windows, and Kibana credentials. |
| `LAB_ENCRYPTION_KEY` | Encrypts stored cloud credentials and sensitive deployment inputs. Preserve it with database backups. |
| `POSTGRES_PASSWORD` | Password for the local application database. |
| `LAB_PORT` | Local UI port; defaults to `8088`. |

Keep `.env` out of Git. The application binds to loopback; for remote access, use an SSH tunnel or an authenticated TLS reverse proxy. Starting the UI does not create AWS lab resources.

## Deploy your first lab

1. **Add a cloud connection.** Enter AWS credentials under **Cloud connections**, then select **Test access**. STS verifies the account. Temporary credentials are supported; **Replace credentials** renews them on the same connection. Credentials stay on the server and are not returned by the API.
2. **Inspect the configuration.** Select **Lab details** on **Windows endpoint · Standalone**. The guide includes component descriptions, selectable architecture views, SVG export, sizing, input requirements, telemetry, and lifecycle details.
3. **Choose the image and capacity.** Select Windows 11 BYOL or Windows Server 2025, then a capacity preset or individual instance/disk values. Only BYOL requires your AMI ID and image-preparation confirmation.
4. **Choose account-backed placement.** Select the region and a returned availability zone. TerraLabs checks whether both VM types are offered and whether the Windows type supports Dedicated Hosts. Changing the account, region, or instance types resets the zone. **Refresh AWS placement** retries failed lookups; historical capacity hints are timestamped, not reservations.
5. **Set access and credentials.** Review your public IPv4 `/32` and choose a Windows local administrator password: **16–120 characters, with uppercase, lowercase, a number, and a symbol**. The browser can detect your IPv4 using `api.ipify.org`; no TerraLabs token or AWS credentials are sent to that service. Use **Use my public IP** to retry, or enter the address manually. Review it when using a VPN or proxy.
6. **Resolve quota checks.** The form shows the exact host-family quota and collector On-Demand vCPU quota, with applied limits and required totals. If necessary, explicitly select **Submit quota request to AWS**. Enter a total limit, not an increment. A pending request or approval without an increased applied limit remains blocked. Refresh after AWS applies the change.
7. **Save and generate a plan.** The worker reruns readiness checks and creates a saved Terraform plan. Review its proposed changes. Image metadata and quota checks do not establish licensing eligibility, private AMI contents, account validation, or available host capacity.
8. **Select Deploy saved plan.** The worker rechecks quotas and applies that exact plan. The Dedicated Host is allocated before all other managed AWS resources. If allocation fails, the remaining AWS creation does not proceed. Each deployment keeps its own immutable catalog snapshot and state.
9. **Wait for bootstrap, then select Check telemetry.** Windows and the collector download/configure their components and publish status. Infrastructure creation, guest configuration, and telemetry readiness are separate outcomes. Open dashboard links after the collector reports them available.

Quota requests are independent explicit actions and can create an AWS support case. They do not deploy a host. Failed or unknown readiness checks block provisioning and show the reason.

## Connect and investigate

### Windows and Kibana access

The deployment's **Connection details** shows the RDP address, Kibana URL, CA certificate location, SSM parameter names, and available dashboard links.

| Destination | Credentials |
|---|---|
| TerraLabs UI | `LAB_ADMIN_TOKEN` from your local `.env`. |
| Windows RDP | The local username and password you selected; default username `labadmin`. Use `.\labadmin` when the client needs an explicit local-account prefix. |
| Kibana | Username `elastic`; the generated password is in the deployment's collector SSM SecureString parameter. |

Retrieve the certificate and collector credentials with an authorized AWS CLI session. Replace the placeholders with the **exact outputs from your deployment**:

```bash
aws s3 cp s3://YOUR-ARTIFACT-BUCKET/public/ca.crt ./terralabs-ca.crt
aws ssm get-parameter --region YOUR-REGION \
  --name YOUR-COLLECTOR-CREDENTIALS-PARAMETER --with-decryption \
  --query Parameter.Value --output text
```

The second command displays credential JSON locally; do not paste it into issues or logs. Trust the retrieved lab CA in your investigation browser/OS before connecting. Certificates include the collector's private/public IP addresses and last one year. A changed collector public IP requires certificate regeneration through its bootstrap script.

### Included dashboards

| Dashboard | Investigation focus |
|---|---|
| **Windows security** | Log-source coverage, endpoint activity, Windows security events, Sysmon, Defender, and event investigation. |
| **Common attack behaviors** | Discovery, encoded PowerShell, certutil download/prevention, Run-key changes, tasks, services, account/administrator changes, failed logons, archive creation, and EICAR-related paths. |

Both dashboards are scoped to the deployment, use a rolling 24-hour range with one-minute refresh, and include endpoint/log-source controls and investigation tables. Bootstrap creates missing dashboards and verifies them by readback. Retries preserve existing dashboard and data-view edits. Shared definitions live in [labs/common/collector/dashboards](labs/common/collector/dashboards/).

These are behavior-oriented triage searches. Legitimate activity can match; a populated panel is not proof of an attack. A newly deployed lab may have zero matches.

### Starter Kibana queries

In Discover, select **TerraLabs · Windows telemetry** (`logs-windows-*`) and a relevant time range. Run each KQL query separately:

| Investigate | KQL |
|---|---|
| Windows Security events | `event.dataset: "windows.security"` |
| Sysmon process creation | `event.dataset: "windows.sysmon" and event.code: "1"` |
| Defender events | `event.dataset: "windows.defender"` |
| Failed Windows logons | `event.dataset: "windows.security" and event.code: "4625"` |
| PowerShell command lines | `process.command_line: *powershell*` |
| Normalization failures | `tags: "windows_normalization_failed" or tags: "_xmlparsefailure"` |

### Optional controlled exercises

The [ten-scenario Windows exercise](simulations/windows-common-10/README.md) includes a reusable PowerShell script with lab and EC2 instance identity checks. Run it explicitly on your authorized endpoint and investigate its unique run marker and time window. Defender remains enabled and may prevent actions.

Deployment does not execute exercises. Historical run results, raw evidence, and run-specific dashboard exports are excluded from Git; the reusable script and generalized dashboard definitions are included.

## Destroy and verify cleanup

Export any events or evidence you want to keep before destruction; the collector and its data disk belong to the lab.

1. Open the deployment and select **Destroy lab** to generate a saved destroy plan and capture the resource inventory.
2. Review the changes and retained resources, then select **Destroy lab & verify cleanup**.
3. The worker applies the plan. Windows terminates before the deployment-owned Dedicated Host is released.
4. TerraLabs checks the recorded AWS resources independently, verifies empty managed Terraform state, and removes the deployment's local files and stored inputs only after those checks pass.
5. Download the cleanup report. Use **Verify cleanup** to repeat the checks if deletion propagation or another issue left the result incomplete.

The checks cover recorded instances, the host, disks, networking, artifacts, credentials, and discoverable lab snapshots/images, including relevant Recycle Bin records. An empty state file alone is insufficient. Access denial, throttling, unknown resources, or an unreleased host keep cleanup incomplete.

**Retained:** the source AMI and its original snapshots, the shared cloud connection, local management services/volumes, encrypted non-sensitive settings for redeployment, and redacted operation history and cleanup inventory. Older snapshots that use an externally supplied host retain that host. Detailed ownership and exclusions are in [cleanup scope and recovery](docs/cleanup.md).

Verification establishes point-in-time logical cleanup of the recorded lab scope. It does not establish physical disk sanitization, deletion of external backups, or an account-wide wipe. Verification reads AWS; deletion retries require a new destroy plan. Recovery state remains when cloud cleanup is incomplete.

For a configuration that never reached apply, **Discard undeployed lab** removes local files only after the worker confirms there was no apply/destroy request, cloud inventory, or Terraform state. This is not a cloud cleanup result.

### Redeploy the same configuration

After cleanup is verified, select **Redeploy lab** on the original deployment. Review the prefilled settings, re-enter passwords, and check your current public IP allowlist. Region, zone compatibility and quotas are refreshed; the previous zone is restored only if it is still eligible.

**Save & generate plan** creates a new deployment with independent Terraform state, credentials and history. Review and apply the new plan explicitly. The original deployment remains closed with its cleanup evidence intact. The current catalog revision is used; a changed revision is disclosed before saving.

Non-sensitive settings are retained encrypted separately from the purged state and secret inputs. Labs destroyed before this feature can recover only the explicit region/image details still present in cleanup history; the form warns that other fields use current defaults. See [redeployment and retention details](docs/cleanup.md#redeploy-after-cleanup).

## Operations and troubleshooting

### Run progress and diagnostics

**Run flow** shows the selected operation's actual steps, status, timestamps, and duration. **Live activity** translates Terraform resource actions into plain language. Filter activity, warnings/errors, or all events, and use **Follow latest** to follow a running job.

Failures identify the stopped step; subsequent steps remain **Not run**. Delayed heartbeats and failed refreshes are visible and do not imply Terraform stopped. Select an earlier run in **Run history** to inspect its own evidence. Older runs show their recorded events without invented step history.

**Technical diagnostics**, **Download full debug report**, and **Download run diagnostics** retain redacted events, timing, exit codes, Terraform file/resource locations, and AWS error details. Raw state/plans, secret values, and diagnostic expression values are excluded. Review exports before sharing them.

| Symptom | What to check |
|---|---|
| Region/zone unavailable | Refresh placement for the selected connection and VM types. Disabled regions, unsupported offerings, and failed discovery cannot be bypassed with a manual zone. |
| Host quota blocks saving or planning | Compare the applied total with usage plus lab demand. Submit a sufficient total if needed, then refresh after AWS applies it. |
| Host allocation fails despite quota | Read the exact AWS error. Quota does not reserve capacity. Clean up the failed attempt and choose a supported alternative zone for a new deployment. |
| Terraform succeeds but the lab is not ready | Check guest/collector bootstrap failures and fresh telemetry reports; use [Windows troubleshooting](docs/windows-image.md#troubleshooting-on-windows). |
| RDP fails | Confirm bootstrap completed, use the current RDP output, verify your current public IP is allowed, and use the selected local Windows credentials. |
| Kibana refuses the connection | Use the deployment's HTTPS URL, confirm collector readiness and the `/32` rule, then check CA trust. |
| Cleanup remains incomplete | Review per-resource findings. Correct permissions or replace expired credentials; generate a new destroy plan for failed deletions, then verify again. |

### Local services, backups, and recovery

```bash
docker compose ps
docker compose logs --tail=100 web worker
docker compose stop
```

**Stopping the local application does not stop or destroy AWS resources.** Keep `.env`, the `database` volume, and the `terraform-data` volume together when backing up. Deleting local volumes with `docker compose down -v` discards management/recovery data; it is not a way to destroy a lab.

After an interrupted worker, stop it and confirm its Terraform process exited before using `POST /api/jobs/{id}/recover` with `{"runner_stopped":true}`. Restart the worker and generate a new plan, or verify cleanup if destruction already finished. A partial apply does not automatically roll back.

Protect the host, Docker access, worker state, and backups. Sensitive inputs and credentials are encrypted in PostgreSQL, but saved Terraform plans/state can contain secrets. Per-job `.tfvars` files are removed after use. The current persistent local-state design requires a remote state backend and shared artifact storage before scaling across hosts.

## Add labs and providers

TerraLabs separates deployable configurations from shared infrastructure and guest configuration:

```text
app/                         FastAPI API, catalog reader, worker, and static UI
labs/windows-standalone/     Lab manifest, architecture guide, and AWS Terraform root
labs/modules/aws/           Reusable network, instance, and Dedicated Host modules
labs/common/windows/        Defender, auditing, Sysmon, Fluent Bit, and guest status
labs/common/collector/      ELK, event normalization, dashboards, and collector status
image-preparation/          Windows 11 AMI preparation and first-boot task
simulations/                Explicit, optional exercises
tests/                      Application, Terraform, browser, PowerShell, and ELK checks
docs/                       Image, telemetry, readiness, cleanup, and extension guides
scripts/setup.py            One-time local secret generation
compose.yaml                Local web, database, and worker services
```

To register another configuration, create `labs/<configuration>/lab.json` with a unique ID and a `root` pointing to its Terraform root. Terraform owns input types/defaults/validation; the manifest supplies presentation metadata. Add a `guide.json` for component descriptions and architecture views. Registered roots appear in the catalog; reusable child modules do not appear as independent labs.

A new AWS configuration can reuse the generated form without new frontend routes. **Different topologies still need correct aggregate quota demand, readiness, and cleanup coverage.** The current quota adapter assumes one Windows host and one collector. Setting `host_first` in a manifest does not enforce Terraform dependency ordering; validate the actual graph.

For a new cloud provider, implement credential handling, preflight checks, worker environment injection, readiness, and cleanup verification alongside the Terraform modules. An Azure or GCP Terraform root alone does not make that provider supported.

Keep cloud resources, endpoint roles, identity profiles, machine groups, telemetry, and simulations independently composable. Future domain labs can then add AD or Entra-related identity dependencies without embedding them into the standalone profile. Simulation execution remains explicit and separate from Terraform apply.

Catalog changes produce a new revision. Existing deployments retain their immutable snapshots; updating the source does not upgrade running guests or replay exercises. See [adding configurations and providers](docs/extending.md).

## Development and validation

### Application checks

From the repository root:

```bash
docker build --target test -t terralabs-test .
docker run --rm terralabs-test
```

The test image includes the Python dependencies, application tests, and its catalog snapshot. Rebuild it after changing source. For application development outside Docker, use a Python 3.12 virtual environment and [requirements-dev.txt](requirements-dev.txt).

### Terraform checks

With Terraform installed locally:

```bash
terraform -chdir=labs/windows-standalone/aws init -backend=false
terraform -chdir=labs/windows-standalone/aws validate
terraform -chdir=labs/windows-standalone/aws test
python3 tests/check_host_dependencies.py
```

The Terraform tests use mock providers; they do not allocate AWS resources.

### PowerShell and telemetry integration

```bash
docker run --rm -v "$PWD:/workspace:ro" mcr.microsoft.com/powershell:7.4-ubuntu-22.04 \
  pwsh -NoProfile -File /workspace/tests/parse-powershell.ps1
python3 tests/integration_telemetry.py
```

The integration script needs Docker, Python 3, and OpenSSL on the host, plus sufficient resources for the local ELK stack. It starts dedicated test containers, sends synthetic event fixtures through authenticated TLS and Logstash, and checks indexing, replay deduplication, the data view, and dashboards. It removes its own test containers afterward. It does not execute Windows or contact AWS.

The [validation record](docs/validation.md) distinguishes the recorded 212 passing application tests, 14 Terraform mock tests, PowerShell regression tests, browser checks, real local ELK integration, and live Windows Server/Active Directory evidence. Live Server validation included guest repairs; it does not prove a clean first deployment of every fix or Windows 11 guest behavior. Parser checks establish syntax, and mock/synthetic tests establish only their tested paths. New regions, AMIs, and configurations need live validation.

No deployment state, credentials, raw execution reports, or live event exports belong in Git. Local evidence is kept in ignored directories.

## Documentation

| Guide | Contents |
|---|---|
| [Windows images](docs/windows-image.md) | Official Server image selection, Windows 11 BYOL preparation, bootstrap, and guest troubleshooting. |
| [AWS readiness](docs/aws-readiness.md) | Account placement, compatibility, quota permissions, allocation checks, and capacity failures. |
| [Telemetry](docs/telemetry.md) | Event sources, audit scope, buffers, normalization, dashboards, readiness, and coverage limits. |
| [Cleanup](docs/cleanup.md) | Destroy workflow, ownership, verification evidence, host release, retained resources, and recovery. |
| [Extending TerraLabs](docs/extending.md) | New manifests, guides, providers, topology adapters, and modular boundaries. |
| [Controlled exercises](simulations/windows-common-10/README.md) | Optional Windows simulation script, identity checks, investigation, and cleanup expectations. |
| [Validation record](docs/validation.md) | Recorded checks, live evidence, and remaining validation boundaries. |

The running UI also provides an [interactive Windows lab guide](http://localhost:8088/#lab/windows-standalone-aws), with selectable components and downloadable SVG architecture diagrams.

## References

- [Terraform input variables](https://developer.hashicorp.com/terraform/language/block/variable) and [structured operation output](https://developer.hashicorp.com/terraform/internals/machine-readable-ui).
- [AWS Dedicated Host billing](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/dedicated-hosts-billing.html) and [Microsoft licensing on AWS](https://docs.aws.amazon.com/prescriptive-guidance/latest/migration-microsoft-workloads-aws/licensing-microsoft-workloads.html).
- [AWS Systems Manager supported operating systems](https://docs.aws.amazon.com/systems-manager/latest/userguide/operating-systems-and-machine-types.html).
- [Microsoft audit policy guidance](https://learn.microsoft.com/en-us/windows-server/identity/ad-ds/plan/security-best-practices/audit-policy-recommendations) and [Sysmon](https://learn.microsoft.com/en-us/sysinternals/downloads/sysmon).
- [Fluent Bit Windows packages](https://docs.fluentbit.io/manual/installation/downloads/windows) and [Windows event input](https://docs.fluentbit.io/manual/data-pipeline/inputs/windows-event-log-winevtlog).
- [Logstash HTTP input](https://www.elastic.co/docs/reference/logstash/plugins/plugins-inputs-http).
