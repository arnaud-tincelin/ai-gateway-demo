import datetime
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import requests

type JsonValue = (
    None | bool | int | float | str | list[JsonValue] | dict[str, JsonValue]
)

ROOT = Path(__file__).resolve().parents[1]
GATEWAY_API_VERSION = "2026-11-01"
MONITORING_PUBLISHER_ROLE = "3913510d-42f4-4e42-8a64-420c390055eb"
TOKEN_USAGE_METRIC = "azure.ai_gateway.client.token.usage"

RESET_FORMATTING = "\x1b[0m"
BOLD_BLUE = "\x1b[1;34m"
BOLD_RED = "\x1b[1;31m"
BOLD_GREEN = "\x1b[1;32m"
BOLD_YELLOW = "\x1b[1;33m"

print_command = lambda command="": print(
    f"⚙️ {BOLD_BLUE}Running: {command} {RESET_FORMATTING}"
)
print_error = lambda message, output="", duration="": print(
    f"❌ {BOLD_RED}{message}{RESET_FORMATTING} ⌚ {datetime.datetime.now().time()} "
    f"{duration}{' ' if output else ''}{output}"
)
print_info = lambda message: print(f"👉🏽 {BOLD_BLUE}{message}{RESET_FORMATTING}")
print_ok = lambda message, output="", duration="": print(
    f"✅ {BOLD_GREEN}{message}{RESET_FORMATTING} ⌚ {datetime.datetime.now().time()} "
    f"{duration}{' ' if output else ''}{output}"
)
print_warning = lambda message, output="", duration="": print(
    f"⚠️ {BOLD_YELLOW}{message}{RESET_FORMATTING} ⌚ {datetime.datetime.now().time()} "
    f"{duration}{' ' if output else ''}{output}"
)


@dataclass(frozen=True)
class Output:
    success: bool
    text: str

    @property
    def json_data(self) -> JsonValue:
        try:
            return json.loads(self.text)
        except json.JSONDecodeError:
            print_error("The command did not return valid JSON.")
            raise


def run(
    command: list[str],
    ok_message: str = "",
    error_message: str = "",
    print_command_to_run: bool = True,
    stream_output: bool = False,
) -> Output:
    if print_command_to_run:
        print_command(shlex.join(command))
    # Resolve PATHEXT launchers such as Windows' az.cmd, which CreateProcess cannot find by bare name.
    executable = [shutil.which(command[0]) or command[0], *command[1:]]
    start_time = time.monotonic()
    try:
        if stream_output:
            lines = []
            with subprocess.Popen(
                executable, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
            ) as process:
                if process.stdout is None:
                    raise RuntimeError("Command output could not be captured.")
                for line in process.stdout:
                    print(line, end="", flush=True)
                    lines.append(line)
                process.wait()
                result = subprocess.CompletedProcess(
                    command, process.returncode, "".join(lines), ""
                )
        else:
            result = subprocess.run(
                executable, capture_output=True, text=True,
                encoding="utf-8", errors="replace", check=False,
            )
    except OSError as error:
        print_error(error_message or "Unable to start the command.", str(error))
        raise
    duration = f"[{time.monotonic() - start_time:.1f}s]"
    if result.returncode:
        print_error(
            error_message or "Command failed.",
            result.stderr + result.stdout,
            duration,
        )
        raise subprocess.CalledProcessError(
            result.returncode, command, output=result.stdout, stderr=result.stderr
        )
    if result.stderr:
        print_warning("Command diagnostics:", result.stderr)
    if ok_message:
        print_ok(ok_message, duration=duration)
    return Output(True, result.stdout)


def _run_json(command: list[str], **kwargs) -> dict[str, JsonValue]:
    data = run(command, **kwargs).json_data
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object from the Azure CLI.")
    return data


def _string(data: dict[str, JsonValue], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"Missing or invalid '{key}' in the configuration or Azure response.")
    return value


def _object(data: dict[str, JsonValue], key: str) -> dict[str, JsonValue]:
    value = data.get(key)
    if not isinstance(value, dict):
        raise ValueError(f"Missing or invalid '{key}' object in the Azure response.")
    return value


@dataclass(frozen=True)
class LabConfig:
    environment_name: str
    subscription_id: str
    location: str

    def __post_init__(self):
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,63}", self.environment_name):
            raise ValueError("Use an azd environment name of 1-64 letters, digits, or hyphens.")
        uuid.UUID(self.subscription_id)
        if not re.fullmatch(r"[a-z0-9]+", self.location):
            raise ValueError("Use an Azure region name such as swedencentral.")

def _azd_args(*args: str) -> list[str]:
    return ["azd", "--cwd", str(ROOT), *args]


def get_current_subscription(subscription_id: str | None = None) -> str:
    command = ["az", "account", "show", "--output", "json"]
    if subscription_id:
        command.extend(["--subscription", subscription_id])
    account = _run_json(
        command,
        ok_message="Retrieved the current Azure account.",
    )
    subscription_id = _string(account, "id")
    uuid.UUID(subscription_id)
    print_info(f"Using subscription: {subscription_id}")
    return subscription_id


def get_environment_values(environment_name: str | None = None) -> dict[str, JsonValue]:
    command = _azd_args("env", "get-values", "--output", "json")
    if environment_name:
        command.extend(["--environment", environment_name])
    return _run_json(command)


def load_lab_config(environment_name: str | None = None) -> LabConfig:
    data = get_environment_values(environment_name)
    return LabConfig(
        _string(data, "AZURE_ENV_NAME"),
        _string(data, "AZURE_SUBSCRIPTION_ID"),
        _string(data, "AZURE_LOCATION"),
    )


def initialize_lab(
    environment_name: str = "aigw-labs",
    location: str = "swedencentral",
    subscription_id: str | None = None,
) -> LabConfig:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,63}", environment_name):
        raise ValueError("Invalid azd environment name.")
    if (ROOT / ".azure" / environment_name / ".env").is_file():
        config = load_lab_config(environment_name)
        if subscription_id and config.subscription_id.lower() != subscription_id.lower():
            raise ValueError(
                "The azd environment belongs to another subscription. "
                "Choose another environment instead of overwriting it."
            )
        if config.location != location:
            raise ValueError(
                "The azd environment uses another region. Reuse that region or clean up "
                "the existing lab before creating a new one."
            )
    else:
        config = LabConfig(
            environment_name, get_current_subscription(subscription_id), location
        )
        run(
            _azd_args(
                "env", "new", environment_name, "--no-prompt",
                "--subscription", config.subscription_id, "--location", config.location,
            )
        )
        for name, value in (
            ("AZURE_SUBSCRIPTION_ID", config.subscription_id),
            ("AZURE_LOCATION", config.location),
        ):
            run(_azd_args("env", "set", name, value, "--environment", environment_name))
    get_current_subscription(config.subscription_id)
    run(_azd_args("env", "select", environment_name))
    print_ok(f"azd environment initialized: {config.environment_name}")
    return config


def _validate_lab(lab: dict[str, JsonValue], config: LabConfig) -> None:
    if (
        _string(lab, "subscriptionId").lower() != config.subscription_id.lower()
        or _string(lab, "environmentName") != config.environment_name
        or _string(lab, "location") != config.location
    ):
        raise ValueError("Deployment outputs do not match the saved lab configuration.")
    gateway = _object(lab, "gateway")
    unique_name = _string(lab, "uniqueName")
    if not re.fullmatch(r"[a-z0-9]{3,12}", unique_name):
        raise ValueError("Invalid resource suffix in deployment outputs.")
    resource_group_name = f"poc-ai-gateway-{unique_name}"
    if _string(lab, "resourceGroupName") != resource_group_name:
        raise ValueError("Deployment outputs do not identify this lab's resource group.")
    expected_id = (
        f"/subscriptions/{config.subscription_id}/resourceGroups/"
        f"{resource_group_name}/providers/Microsoft.ApiManagement/"
        f"aigateways/aigw-{unique_name}"
    )
    if _string(gateway, "id").lower() != expected_id.lower():
        raise ValueError("Deployment outputs do not identify this lab's AI Gateway.")
    _string(gateway, "modelBaseUrl")
    _object(lab, "monitoring")
    for name in ("loadBalancing", "tokenRateLimiting", "tokenMetrics"):
        _object(lab, name)


def get_lab_outputs(config: LabConfig | None = None) -> dict[str, JsonValue]:
    config = config or load_lab_config()
    values = get_environment_values(config.environment_name)
    encoded = values.get("AI_GATEWAY_CONFIG")
    if not isinstance(encoded, str) or not encoded:
        raise ValueError("Bicep deployment outputs are missing. Run setup.ipynb or azd up first.")
    lab = json.loads(encoded)
    if not isinstance(lab, dict):
        raise ValueError("AI_GATEWAY_CONFIG must contain a JSON object.")
    _validate_lab(lab, config)
    return lab


def register_providers(config: LabConfig) -> None:
    for provider in (
        "Microsoft.ApiManagement", "Microsoft.CognitiveServices",
        "Microsoft.Insights", "Microsoft.OperationalInsights", "Microsoft.Monitor",
    ):
        run(
            [
                "az", "provider", "register", "--namespace", provider,
                "--subscription", config.subscription_id, "--wait", "--output", "none",
            ],
            ok_message=f"Resource provider ready: {provider}",
        )

def deploy_lab(config: LabConfig) -> dict[str, JsonValue]:
    run(
        _azd_args("up", "--environment", config.environment_name, "--no-prompt"),
        ok_message="azd deployment and telemetry configuration succeeded.",
        error_message="azd deployment failed.",
        stream_output=True,
    )
    return get_lab_outputs(config)


def get_runtime_key(resource_id: str) -> str:
    if not re.fullmatch(
        r"/subscriptions/[0-9a-fA-F-]{36}/resourceGroups/[a-zA-Z0-9_.()-]+"
        r"/providers/Microsoft\.ApiManagement/aigateways/[a-z0-9-]+/apiKeys/[a-z0-9-]+",
        resource_id,
        flags=re.IGNORECASE,
    ):
        raise ValueError("Expected an AI Gateway apiKeys resource ID.")
    secrets = _run_json(
        [
            "az", "rest", "--method", "post",
            "--subscription", resource_id.split("/")[2],
            "--url", f"https://management.azure.com{resource_id}/listSecrets"
            f"?api-version={GATEWAY_API_VERSION}",
            "--output", "json",
        ],
        print_command_to_run=False,
    )
    return _string(secrets, "primaryKey")


def configure_telemetry(
    config: LabConfig, lab: dict[str, JsonValue], timeout_seconds: int = 600
) -> None:
    _validate_lab(lab, config)
    gateway = _object(lab, "gateway")
    insights_id = _string(_object(lab, "monitoring"), "applicationInsightsId")
    fields = (
        "DataCollectionRuleResourceId", "OTLPMetricsEndpoint",
        "OTLPLogsEndpoint", "OTLPTracesEndpoint",
    )
    deadline = time.monotonic() + timeout_seconds
    print_info("Waiting for Application Insights OTLP endpoints and its managed DCR.")
    while True:
        component = _run_json(
            [
                "az", "rest", "--method", "get",
                "--subscription", config.subscription_id,
                "--url", f"https://management.azure.com{insights_id}?api-version=2020-02-02",
                "--output", "json",
            ],
            print_command_to_run=False,
        )
        properties = _object(component, "properties")
        if all(isinstance(properties.get(field), str) and properties[field] for field in fields):
            break
        if time.monotonic() >= deadline:
            raise TimeoutError(
                "Application Insights did not publish its OTLP endpoints and DCR "
                "within the timeout. Verify ingestion support and rerun this setup cell."
            )
        time.sleep(10)

    dcr_id = _string(properties, "DataCollectionRuleResourceId")
    principal_id = _string(gateway, "principalId")
    assignment_name = str(
        uuid.uuid5(uuid.NAMESPACE_URL, f"{dcr_id}/{principal_id}/{MONITORING_PUBLISHER_ROLE}")
    )
    # The managed DCR's deny assignment blocks ARM deployments, but permits direct RBAC assignment.
    run(
        [
            "az", "role", "assignment", "create",
            "--subscription", config.subscription_id,
            "--name", assignment_name, "--assignee-object-id", principal_id,
            "--assignee-principal-type", "ServicePrincipal",
            "--role", MONITORING_PUBLISHER_ROLE, "--scope", dcr_id, "--output", "none",
        ],
        ok_message="Granted telemetry publishing access on the managed DCR.",
    )
    command = [
        "az", "deployment", "group", "create",
        "--subscription", config.subscription_id,
        "--resource-group", _string(lab, "resourceGroupName"), "--name", "ai-gateway-telemetry",
        "--template-file", str(ROOT / "infra" / "telemetry.bicep"),
        "--parameters", f"gatewayName={_string(gateway, 'name')}",
        f"metricsEndpoint={_string(properties, 'OTLPMetricsEndpoint')}",
        f"logsEndpoint={_string(properties, 'OTLPLogsEndpoint')}",
        f"tracesEndpoint={_string(properties, 'OTLPTracesEndpoint')}",
        "--only-show-errors", "--output", "none",
    ]
    # Like the official telemetry script, retry any failure while the new DCR role assignment propagates.
    for attempt in range(10):
        try:
            run(command, ok_message="AI Gateway telemetry exporter deployed.")
        except subprocess.CalledProcessError:
            if attempt == 9:
                raise
            print_warning(
                "The telemetry exporter deployment failed; the DCR role assignment may still be "
                "propagating. Retrying in 30 seconds."
            )
            time.sleep(30)
        else:
            return


def query_log_analytics(
    workspace_id: str, query: str, subscription_id: str
) -> dict[str, JsonValue]:
    uuid.UUID(workspace_id)
    uuid.UUID(subscription_id)
    if not query.strip():
        raise ValueError("A nonempty Log Analytics query is required.")
    # Pass the KQL through a file: Windows' az.cmd would let cmd.exe reinterpret pipes and quotes in arguments.
    with tempfile.TemporaryDirectory() as directory:
        body_path = Path(directory) / "query.json"
        body_path.write_text(json.dumps({"query": query, "timespan": "PT1H"}), encoding="utf-8")
        result = _run_json(
            [
                "az", "rest", "--method", "post", "--subscription", subscription_id,
                "--url", f"https://api.loganalytics.azure.com/v1/workspaces/{workspace_id}/query",
                "--resource", "https://api.loganalytics.io",
                "--body", f"@{body_path}", "--output", "json",
            ],
            ok_message="Log Analytics query succeeded.",
            print_command_to_run=False,
        )
    if "error" in result:
        raise RuntimeError(f"Log Analytics returned an error: {result['error']}")
    if not isinstance(result.get("tables"), list) or not result["tables"]:
        raise ValueError("Log Analytics did not return a results table.")
    return result


def get_prometheus_endpoint(lab: dict[str, JsonValue]) -> str:
    """Return the query endpoint of the managed Prometheus workspace that stores native token metrics."""
    subscription_id = _string(lab, "subscriptionId")
    insights_id = _string(_object(lab, "monitoring"), "applicationInsightsId")
    component = _run_json(
        [
            "az", "rest", "--method", "get", "--subscription", subscription_id,
            "--url", f"https://management.azure.com{insights_id}?api-version=2020-02-02",
            "--output", "json",
        ],
        print_command_to_run=False,
    )
    workspace_id = _string(_object(component, "properties"), "AzureMonitorWorkspaceResourceId")
    if not re.fullmatch(
        r"/subscriptions/[0-9a-fA-F-]{36}/resourceGroups/[^/]+/providers/Microsoft\.Monitor/accounts/[^/]+",
        workspace_id,
        flags=re.IGNORECASE,
    ):
        raise ValueError("Application Insights did not report an Azure Monitor workspace.")
    workspace = _run_json(
        [
            "az", "rest", "--method", "get", "--subscription", subscription_id,
            "--url", f"https://management.azure.com{workspace_id}?api-version=2023-04-03",
            "--output", "json",
        ],
        print_command_to_run=False,
    )
    endpoint = _string(_object(_object(workspace, "properties"), "metrics"), "prometheusQueryEndpoint")
    if not re.fullmatch(r"https://[a-z0-9.-]+\.prometheus\.monitor\.azure\.com/?", endpoint):
        raise ValueError("Unexpected Prometheus query endpoint.")
    return endpoint.rstrip("/")


def query_prometheus(endpoint: str, query: str) -> list[JsonValue]:
    """Run an instant PromQL query with the signed-in Azure CLI identity. The token is never printed."""
    if not re.fullmatch(r"https://[a-z0-9.-]+\.prometheus\.monitor\.azure\.com", endpoint):
        raise ValueError("Expected an Azure Monitor workspace Prometheus query endpoint.")
    if not query.strip():
        raise ValueError("A nonempty PromQL query is required.")
    token = _run_json(
        [
            "az", "account", "get-access-token",
            "--resource", "https://prometheus.monitor.azure.com", "--output", "json",
        ],
        print_command_to_run=False,
    )
    response = requests.get(
        f"{endpoint}/api/v1/query", params={"query": query}, timeout=60,
        headers={"Authorization": f"Bearer {_string(token, 'accessToken')}"},
    )
    if not response.ok:
        print_full_http_error(response)
        response.raise_for_status()
    data = response.json()
    if data.get("status") != "success" or not isinstance(data.get("data", {}).get("result"), list):
        raise RuntimeError(f"Prometheus query failed: {data.get('error', data)}")
    return data["data"]["result"]


def cleanup_lab(config: LabConfig, confirmation: str) -> None:
    lab = get_lab_outputs(config)
    resource_group_name = _string(lab, "resourceGroupName")
    if confirmation != resource_group_name:
        raise ValueError("Cleanup cancelled: the resource group name did not match.")
    exists_command = [
        "az", "group", "exists", "--subscription", config.subscription_id,
        "--name", resource_group_name, "--output", "json",
    ]
    exists = run(exists_command).json_data
    if not isinstance(exists, bool):
        raise ValueError("Azure did not return a boolean resource group existence result.")
    if exists:
        group = _run_json(
            [
                "az", "group", "show", "--subscription", config.subscription_id,
                "--name", resource_group_name, "--output", "json",
            ]
        )
        tags = _object(group, "tags")
        if (
            tags.get("project") != "ai-gateway-labs"
            or tags.get("lab-id") != lab["uniqueName"]
            or tags.get("azd-env-name") != config.environment_name
        ):
            raise ValueError("Refusing to delete a resource group without this lab's ownership tags.")
        groups = run(
            [
                "az", "group", "list", "--subscription", config.subscription_id,
                "--tag", f"azd-env-name={config.environment_name}",
                "--query", "[].{name:name,managedBy:managedBy}", "--output", "json",
            ]
        ).json_data
        if not isinstance(groups, list) or not all(isinstance(group, dict) for group in groups):
            raise ValueError("Azure did not return a resource group list.")
        # Application Insights copies its tags to the OTLP managed group, which Azure deletes with the component.
        insights_id = _string(_object(lab, "monitoring"), "applicationInsightsId").lower()
        owned_groups = [
            group.get("name") for group in groups
            if str(group.get("managedBy") or "").lower() != insights_id
        ]
        if owned_groups != [resource_group_name]:
            raise ValueError("Other groups share this azd environment tag. Refusing broad cleanup.")
        run(
            _azd_args(
                "down", "--environment", config.environment_name, "--force", "--purge",
            ),
            ok_message="azd environment resources deleted.",
        )
        if run(exists_command).json_data is not False:
            raise RuntimeError("The resource group still exists; lab configuration was retained.")
    else:
        print_warning("The lab resource group is already absent.")
    run(
        _azd_args(
            "env", "set", "AI_GATEWAY_CONFIG", "", "--environment", config.environment_name,
        )
    )
    print_ok("Cleanup verified. Rerun setup to provision this azd environment again.")


def print_response_code(response: requests.Response) -> None:
    color = BOLD_GREEN if response.ok else BOLD_RED
    print(f"Response status: {color}{response.status_code} - {response.reason}{RESET_FORMATTING}")


def print_full_http_error(response: requests.Response) -> None:
    try:
        body = json.dumps(response.json(), indent=2)
    except requests.exceptions.JSONDecodeError:
        body = response.text
    print_error("Request failed.", body)


if __name__ == "__main__":
    # azd captures hook output through a pipe, which uses a legacy code page on Windows.
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) != 2 or sys.argv[1] not in ("preprovision", "postprovision"):
        raise ValueError("Usage: python shared/utils.py preprovision|postprovision")
    config = load_lab_config(os.environ.get("AZURE_ENV_NAME"))
    if sys.argv[1] == "preprovision":
        register_providers(config)
    else:
        configure_telemetry(config, get_lab_outputs(config))
