# Add a configuration or provider

Create `labs/<configuration>/lab.json` with a unique `id`, display metadata and a `root` pointing to a Terraform root inside the catalog. Only registered roots are deployable; reusable child modules are not displayed as independent labs.

The catalog reads variables across `.tf` and `.tf.json` files. Terraform remains authoritative for types and validation expressions. Metadata may add labels, groups and prerequisites; it must not redefine variable types/defaults. Unknown metadata fields fail discovery rather than creating a misleading form.

The frontend creates controls for scalar variables and JSON editors for structured inputs. Account credentials are separate from lab variables. To add an AWS lab, no frontend changes are needed. A new provider also needs its own credential adapter, preflight checks, worker environment injection and readiness adapter. The current worker is AWS-only.

The quota adapter in `app/capacity.py` supports the standalone Dedicated Host + collector and the AD lab's three shared-tenancy VMs. The domain path aggregates DC, member and collector vCPUs and accounts for existing/replaced instances. Other topologies must explicitly add their aggregate demand and resource reuse; do not reuse these fixed counts for more endpoints. The manifest's `host_first` flag describes Terraform dependencies; setting the flag alone does not enforce ordering. Validate the actual graph when introducing resources. See [AWS readiness](aws-readiness.md).

## Lab descriptions and architecture

Add `"guide": "guide.json"` to a lab manifest to enable a full guide. The file must be inside that configuration's directory and declare `"schema_version": 1`. Older configurations without a guide still show their basic description and prerequisites. The API resolves the guide as part of catalog discovery; the UI renders text through DOM APIs rather than accepting arbitrary HTML.

Use `labs/windows-standalone/guide.json` as the complete example. Optional sections include `summary`, `facts`, `overview`, `use_cases`, `components`, `sizing`, `network`, `telemetry`, `lifecycle`, `readiness`, `exercises`, `storage` and `limits`. Sizing entries refer to a Terraform variable by `variable`; the renderer reads its current default from the catalog. Do not duplicate sensitive values in guide content.

The `architecture` object contains a caption and `views`. Each view defines a unique ID, title, summary, canvas width/height, groups, nodes and edges. Nodes declare their bounds, title, short text lines, tone, description and explanatory bullets. Edges connect node IDs and declare an SVG path plus a label position. Available tones are `management`, `telemetry`, `bootstrap` and `neutral`. This declarative format supports selectable components, keyboard navigation, a mobile component selector, and standalone SVG export without a third-party diagram service.

Write diagrams from the actual Terraform modules and bootstrap configuration. Identify reference/default addresses explicitly, distinguish existing resources from resources Terraform owns, and show the relevant ports and trust boundaries. Keep local test evidence separate from cloud validation. A guide change alters the catalog revision, just like other configuration assets; existing deployments retain their saved snapshots.

The catalog snapshot includes shared assets and modules. Changes to any catalog content alter its revision. Existing deployments use their original snapshot; the first release intentionally does not migrate a deployment to a new catalog revision. Create a new deployment or implement an explicit revision-upgrade workflow with a fresh plan.

Keep these boundaries when growing the project:

- Cloud modules provide networks, compute, storage and identities.
- Endpoint roles own OS configuration, telemetry and join operations.
- Identity profiles provide standalone, AD, Entra or managed-domain dependencies.
- Each machine group declares its identity/role, allowing mixed topology.
- Telemetry profiles provide a consistent ingestion endpoint and schemas at different capacities.
- Simulations are separate explicit jobs. Terraform apply must not automatically attack targets.

The current UI is purposefully single-administrator and single-host. Multi-user RBAC, distributed workers, remote state, managed secret backends, richer nested form widgets, cost estimation and scheduled expiry are future work. Do not mark those capabilities as available until implemented and verified.

For AWS placement dropdowns, declare `source: "aws_regions"` and `source: "aws_availability_zones"` in the corresponding manifest field metadata. The UI discovers account-enabled placement through the authenticated connection API and resets dependent selections on account/region changes. Credentials remain on the server; failed discovery never falls back to static or manual values.

The domain example is `labs/windows-domain`: shared network/instance modules, role-driven Windows bootstrap, per-role S3 readiness and SSM permissions, offline join material, a domain telemetry profile and conditional dashboard templates. Existing standalone snapshots retain their previous behavior. Keep `telemetry_hosts` explicit and add every host to both collector and worker readiness checks.
