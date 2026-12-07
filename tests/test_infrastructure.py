import json
import shutil
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
GA_API_VERSION = "2026-11-01"


def build(file):
    result = subprocess.run(
        [shutil.which("az") or "az", "bicep", "build", "--file", str(file), "--stdout"],
        capture_output=True, text=True, check=True,
    )
    return json.loads(result.stdout)


def resources(template):
    for resource in template.get("resources", []):
        yield resource
        nested = resource.get("properties", {}).get("template")
        if nested:
            yield from resources(nested)


class InfrastructureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main = build(ROOT / "infra" / "main.bicep")
        cls.telemetry = build(ROOT / "infra" / "telemetry.bicep")
        cls.lab = next(
            resource["properties"]["template"]
            for resource in cls.main["resources"]
            if resource["type"] == "Microsoft.Resources/deployments"
        )

    def test_standalone_gateway_and_managed_identity(self):
        gateway = next(r for r in resources(self.main) if r["type"] == "Microsoft.ApiManagement/aigateways")
        self.assertEqual(gateway["apiVersion"], "2026-11-01")
        self.assertEqual(gateway["sku"]["name"], "Standard")
        self.assertEqual(gateway["identity"]["type"], "SystemAssigned")
        self.assertFalse(any(r["type"] == "Microsoft.ApiManagement/service" for r in resources(self.main)))
        self.assertFalse(any("Redis" in r["type"] for r in resources(self.main)))

    def test_default_workspace_is_referenced_not_created(self):
        self.assertFalse(any(r["type"].endswith("/workspaces") and r["type"].startswith("Microsoft.ApiManagement") for r in resources(self.main)))

    def test_every_gateway_resource_uses_the_ga_api(self):
        gateway_resources = [
            r for template in (self.main, self.telemetry) for r in resources(template)
            if r["type"].startswith("Microsoft.ApiManagement/aigateways")
        ]
        self.assertEqual(len(gateway_resources), 11)
        for resource in gateway_resources:
            with self.subTest(type=resource["type"], name=resource["name"]):
                self.assertEqual(resource["apiVersion"], GA_API_VERSION)

    def test_provider_and_model_payloads_follow_ga_contract(self):
        all_resources = list(resources(self.main))
        providers = [r for r in all_resources if r["type"].endswith("/modelProviders")]
        self.assertEqual(len(providers), 2)
        for provider in providers:
            properties = provider["properties"]
            self.assertEqual(properties["modelProviderType"], "Foundry")
            self.assertIn("displayName", properties)
            self.assertNotIn("kind", properties)
            self.assertNotIn("authentication", properties["foundry"])
            self.assertEqual(
                properties["authentication"],
                {"managedIdentity": {"resource": "https://cognitiveservices.azure.com/"}},
            )
        models = [r for r in all_resources if r["type"].endswith("/modelProviders/models")]
        self.assertEqual(len(models), 3)
        for model in models:
            properties = model["properties"]
            self.assertTrue({"displayName", "deployment", "supportedEndpoints"} <= properties.keys())
            self.assertNotIn("apiFormat", properties)
            self.assertEqual(properties["supportedEndpoints"], ["/openai/v1/chat/completions"])
            self.assertIn("resourceId", properties["deployment"])

    def test_foundry_providers_use_account_foundry_endpoint(self):
        providers = [r for r in resources(self.main) if r["type"].endswith("/modelProviders")]
        self.assertTrue(providers)
        for provider in providers:
            with self.subTest(provider=provider["name"]):
                self.assertEqual(
                    provider["properties"]["foundry"]["endpoint"],
                    {"url": "[reference(resourceId('Microsoft.CognitiveServices/accounts', "
                     "parameters('accountName')), '2025-06-01').endpoint]"},
                )

    def test_routing_retries_and_excludes_failed_backends_without_changing_priorities(self):
        backends = self.lab["variables"]["routingBackends"]
        self.assertEqual([(b["priority"], b["weight"]) for b in backends], [(1, 100), (2, 50), (2, 50)])
        alias = next(
            r for r in resources(self.main)
            if r["type"].endswith("/aliases") and "load-balancing" in r["name"]
        )
        self.assertEqual(alias["apiVersion"], "2026-11-01")
        self.assertEqual(len(alias["properties"]["backendModels"]), 3)
        self.assertEqual(alias["properties"]["selectionOrder"], ["priority"])
        self.assertEqual(alias["properties"]["maxRetryAttempts"], len(backends) - 1)
        self.assertEqual(alias["properties"]["failures"], [{
            "when": "@cel(response == null || response.status_code in [408, 429, 500, 502, 503, 504])",
            "retryAttempts": 0,
            "excludeFor": "PT1M",
        }])
        for model in (r for r in resources(self.main) if r["type"].endswith("/models")):
            self.assertFalse(any(
                policy["type"] == "fallback"
                for policy in model["properties"].get("policies", [])
            ))

    def test_token_allowance_is_500_per_minute_per_identity(self):
        self.assertEqual(self.main["parameters"]["tokensPerMinute"]["defaultValue"], 500)
        alias = next(
            r for r in resources(self.main)
            if r["type"].endswith("/aliases") and "token-rate-limiting" in r["name"]
        )
        policy = alias["properties"]["policies"][0]
        self.assertEqual(policy["type"], "tokenLimit")
        self.assertEqual(policy["period"], "minute")
        self.assertEqual(policy["scope"], "resource")
        self.assertEqual(policy["counterKey"], ["identity"])
        self.assertIn("tokensPerMinute", policy["count"])

    def test_foundry_data_access_is_scoped_to_each_account(self):
        roles = [r for r in resources(self.main) if r["type"] == "Microsoft.Authorization/roleAssignments"]
        self.assertTrue(roles)
        for role in roles:
            self.assertIn("Microsoft.CognitiveServices/accounts", role["scope"])
            self.assertEqual(role["properties"]["principalType"], "ServicePrincipal")
            self.assertIn("gatewayPrincipalId", role["properties"]["principalId"])
        templates = [
            r["properties"]["template"] for r in resources(self.main)
            if r["type"] == "Microsoft.Resources/deployments"
            and "foundryUserRoleId" in r["properties"]["template"].get("variables", {})
        ]
        self.assertTrue(templates)
        for template in templates:
            self.assertEqual(template["variables"]["foundryUserRoleId"], "53ca6127-db72-4b80-b1b0-d745d6d5456d")

    def test_five_runtime_keys_and_no_secret_deployment_outputs(self):
        self.assertEqual(self.lab["variables"]["keyNames"], [
            "load-balancing", "token-rate-limiting", "metrics-1", "metrics-2", "metrics-3",
        ])
        keys = next(r for r in resources(self.main) if r["type"].endswith("/apiKeys"))
        self.assertEqual(keys["properties"]["state"], "active")
        encoded = json.dumps(self.main)
        self.assertNotIn("primaryKey", encoded)
        self.assertNotIn("listSecrets", encoded)
        self.assertEqual(self.main["outputs"]["AI_GATEWAY_CONFIG"]["type"], "string")
        self.assertIn("AZURE_RESOURCE_GROUP", self.main["outputs"])

    def test_telemetry_exports_all_signals_without_payload_capture(self):
        exporter = next(r for r in resources(self.telemetry) if r["type"].endswith("/telemetryExporters"))
        properties = exporter["properties"]
        self.assertEqual(properties["telemetryExporterType"], "OpenTelemetry")
        self.assertNotIn("kind", properties)
        self.assertNotIn("applicationInsights", properties)
        self.assertIs(properties["payloadCapture"], False)
        otlp = properties["openTelemetry"]
        self.assertEqual(otlp.keys(), {"metricsEndpoint", "logsEndpoint", "tracesEndpoint"})
        for endpoint in otlp.values():
            self.assertEqual(endpoint.keys(), {"url"})
        self.assertEqual(
            properties["authentication"],
            {"managedIdentity": {"resource": "https://monitor.azure.com"}},
        )

    def test_azd_parameters_and_hooks_are_wired(self):
        parameters = json.loads((ROOT / "infra" / "main.parameters.json").read_text())["parameters"]
        self.assertEqual(parameters["environmentName"]["value"], "${AZURE_ENV_NAME}")
        self.assertEqual(parameters["location"]["value"], "${AZURE_LOCATION}")
        project = yaml.safe_load((ROOT / "azure.yaml").read_text())
        self.assertEqual(project["infra"]["provider"], "bicep")
        for hook in ("preprovision", "postprovision"):
            for platform, shell in (("posix", "sh"), ("windows", "pwsh")):
                with self.subTest(hook=hook, platform=platform):
                    self.assertEqual(project["hooks"][hook][platform]["shell"], shell)
                    self.assertIn(f"shared/utils.py {hook}", project["hooks"][hook][platform]["run"])


if __name__ == "__main__":
    unittest.main()
