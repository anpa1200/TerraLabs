"""Quota checks and explicit requests before a deployment workspace exists."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.capacity import check_capacity, request_increase
from app.placement import ENABLED, SDK_CONFIG, account_session

REGION_PATTERN = r"^[a-z]{2}(?:-[a-z]+)+-\d+$"
TYPE_PATTERN = r"^[a-z][a-z0-9-]{1,31}\.[a-z0-9]{1,32}$"


class CapacitySelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lab_id: Literal["windows-standalone-aws", "windows-domain-aws"] = "windows-standalone-aws"
    aws_region: str = Field(pattern=REGION_PATTERN, max_length=40)
    windows_instance_type: str = Field(pattern=TYPE_PATTERN)
    collector_instance_type: str = Field(pattern=TYPE_PATTERN)
    dc_instance_type: str | None = Field(default=None, pattern=TYPE_PATTERN)

    @model_validator(mode="after")
    def domain_capacity(self):
        if (self.lab_id == "windows-domain-aws") != bool(self.dc_instance_type):
            raise ValueError("Specify a DC instance type only for the Active Directory lab")
        return self


class ConfigurationQuotaRequest(CapacitySelection):
    quota_key: Literal["dedicated_hosts", "collector_vcpus"]
    desired_value: int = Field(strict=True, ge=1, le=100000)


class RegionalSession:
    def __init__(self, session, region):
        self.session, self.region, self.clients = session, region, {}

    def client(self, service):
        if service not in self.clients:
            self.clients[service] = self.session.client(service, region_name=self.region, config=SDK_CONFIG)
        return self.clients[service]


def configuration_capacity(credentials, bound_account, selection, request=None):
    session, account = account_session(credentials, bound_account)
    regions = session.client("ec2", config=SDK_CONFIG).describe_regions(AllRegions=True)["Regions"]
    if not any(
        r.get("RegionName") == selection.aws_region and r.get("OptInStatus") in ENABLED for r in regions
    ):
        raise ValueError("The selected region is not enabled for this AWS account. Refresh placement.")
    regional = RegionalSession(session, selection.aws_region)
    values = selection.model_dump(include=set(CapacitySelection.model_fields), exclude_none=True)
    report = check_capacity(regional, values, account)
    report["selection"] = values
    if request:
        # Recompute limits and usage on the server; never trust a client-provided quota code/report.
        result = request_increase(regional, report, request.quota_key, request.desired_value)
        report["quota_result"] = result
        for quota in report["quotas"]:
            if quota["key"] == request.quota_key:
                quota["requests"] = [result["request"]] + [
                    previous
                    for previous in quota.get("requests", [])
                    if previous.get("Id") != result["request"].get("Id")
                ]
    return report
