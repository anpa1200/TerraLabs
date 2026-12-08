"""Check the actual Terraform graph without calling AWS (requires terraform init)."""

import re
import subprocess
from pathlib import Path

root = Path(__file__).resolve().parents[1] / "labs/windows-standalone/aws"
result = subprocess.run(
    ["terraform", f"-chdir={root}", "graph", "-type=plan"],
    check=True,
    capture_output=True,
    text=True,
)
edges = {}
for source, target in re.findall(r'"([^"]+)" -> "([^"]+)"', result.stdout):
    edges.setdefault(source, set()).add(target)
host = "[root] module.dedicated_host.aws_ec2_host.lab (expand)"
resources = {
    node
    for node in re.findall(r'"([^"]+)" \[label = ', result.stdout)
    if re.search(r"(?:^\[root\] |\.)aws_\w+\.", node)
    and ".data.aws_" not in node
    and "[root] data." not in node
}
assert host in resources and len(resources) > 20, "Graph did not include the lab's managed AWS resources"


def reaches_host(node, seen=None):
    seen = set() if seen is None else seen
    if node == host:
        return True
    if node in seen:
        return False
    seen.add(node)
    return any(reaches_host(dependency, seen) for dependency in edges.get(node, set()))


missing = sorted(node for node in resources - {host} if not reaches_host(node))
assert not missing, f"AWS resources could be created before host allocation: {missing}"
print(f"PASS: all {len(resources) - 1} other managed AWS graph nodes depend on the Dedicated Host")
