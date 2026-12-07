import copy
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "shared"))
import utils

SUBSCRIPTION = "00000000-0000-0000-0000-000000000001"
PRINCIPAL = "00000000-0000-0000-0000-000000000002"
WORKSPACE = "00000000-0000-0000-0000-000000000003"


def config_fixture():
    return utils.LabConfig("aigw-labs", SUBSCRIPTION, "swedencentral")


def lab_fixture():
    group = "poc-ai-gateway-abcdefgh"
    prefix = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{group}/providers"
    gateway = f"{prefix}/Microsoft.ApiManagement/aigateways/aigw-abcdefgh"
    return {
        "environmentName": "aigw-labs",
        "uniqueName": "abcdefgh",
        "location": "swedencentral",
        "subscriptionId": SUBSCRIPTION,
        "resourceGroupName": group,
        "gateway": {
            "id": gateway,
            "name": "aigw-abcdefgh",
            "principalId": PRINCIPAL,
            "url": "https://example.swedencentral-01.ai.gateway.azure.com",
            "modelBaseUrl": "https://example.swedencentral-01.ai.gateway.azure.com/default/models/openai/v1",
        },
        "monitoring": {
            "applicationInsightsId": f"{prefix}/Microsoft.Insights/components/insights-abcdefgh",
            "applicationInsightsName": "insights-abcdefgh",
            "logAnalyticsWorkspaceId": f"{prefix}/Microsoft.OperationalInsights/workspaces/law-abcdefgh",
            "logAnalyticsCustomerId": WORKSPACE,
        },
        "loadBalancing": {
            "alias": "load-balancing",
            "apiKeyId": f"{gateway}/apiKeys/load-balancing",
        },
        "tokenRateLimiting": {
            "alias": "token-rate-limiting",
            "apiKeyId": f"{gateway}/apiKeys/token-rate-limiting",
            "tokensPerMinute": 500,
        },
        "tokenMetrics": {
            "alias": "token-metrics-emitting",
            "apiKeyIds": [f"{gateway}/apiKeys/metrics-{i}" for i in range(1, 4)],
        },
    }


def environment_fixture():
    config = config_fixture()
    return {
        "AZURE_ENV_NAME": config.environment_name,
        "AZURE_SUBSCRIPTION_ID": config.subscription_id,
        "AZURE_LOCATION": config.location,
        "AI_GATEWAY_CONFIG": json.dumps(lab_fixture()),
    }


class UtilsTests(unittest.TestCase):
    def setUp(self):
        self.config = config_fixture()
        self.lab = lab_fixture()
        self.output = io.StringIO()
        self.capture = redirect_stdout(self.output)
        self.capture.__enter__()
        self.addCleanup(self.capture.__exit__, None, None, None)

    def test_command_uses_argv_and_keeps_diagnostics_out_of_json(self):
        result = subprocess.CompletedProcess(["az"], 0, '{"ok": true}', "warning")
        with patch.object(utils.subprocess, "run", return_value=result) as process:
            output = utils.run(["az", "rest", "--body", '{"query": "a b"}'])
        self.assertEqual(output.json_data, {"ok": True})
        self.assertNotIn("shell", process.call_args.kwargs)
        self.assertIn("warning", self.output.getvalue())

    def test_failed_command_raises_with_azure_error(self):
        result = subprocess.CompletedProcess(["az"], 1, "", "AuthorizationFailed")
        with patch.object(utils.subprocess, "run", return_value=result):
            with self.assertRaises(subprocess.CalledProcessError):
                utils.run(["az", "rest"])
        self.assertIn("AuthorizationFailed", self.output.getvalue())

    def test_streamed_commands_show_progress_and_preserve_output(self):
        output = utils.run(
            [sys.executable, "-c", "print('deployment progress')"],
            stream_output=True,
        )
        self.assertEqual(output.text, "deployment progress\n")
        self.assertIn("deployment progress", self.output.getvalue())

    def test_invalid_json_is_not_a_success_shaped_fallback(self):
        with self.assertRaises(json.JSONDecodeError):
            utils.Output(True, "not json").json_data

    def test_environment_outputs_round_trip_without_secrets(self):
        with patch.object(utils, "get_environment_values", return_value=environment_fixture()):
            self.assertEqual(utils.get_lab_outputs(), self.lab)
        self.assertNotIn("primaryKey", json.dumps(self.lab))

    def test_missing_outputs_require_setup(self):
        with patch.object(utils, "get_environment_values", return_value={}):
            with self.assertRaisesRegex(ValueError, "Run setup"):
                utils.get_lab_outputs(self.config)

    def test_outputs_cannot_target_another_subscription_or_gateway(self):
        for section, field, value in (
            (None, "subscriptionId", PRINCIPAL),
            (None, "environmentName", "other-lab"),
            (None, "resourceGroupName", "an-unrelated-group"),
            ("gateway", "id", "/subscriptions/other/gateway"),
        ):
            with self.subTest(field=field):
                lab = copy.deepcopy(self.lab)
                (lab if section is None else lab[section])[field] = value
                with self.assertRaises(ValueError):
                    utils._validate_lab(lab, self.config)

    def test_setup_reuses_environment_without_overwriting_its_context(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env_path = root / ".azure" / "aigw-labs" / ".env"
            env_path.parent.mkdir(parents=True)
            env_path.write_text("AZURE_ENV_NAME=aigw-labs\n")
            with (
                patch.object(utils, "ROOT", root),
                patch.object(utils, "load_lab_config", return_value=self.config),
                patch.object(utils, "get_current_subscription", return_value=SUBSCRIPTION),
                patch.object(utils, "run") as command,
            ):
                self.assertEqual(utils.initialize_lab(), self.config)
        self.assertEqual(command.call_count, 1)
        self.assertIn("select", command.call_args.args[0])

    def test_setup_rejects_repointing_existing_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env_path = root / ".azure" / "aigw-labs" / ".env"
            env_path.parent.mkdir(parents=True)
            env_path.touch()
            with (
                patch.object(utils, "ROOT", root),
                patch.object(utils, "load_lab_config", return_value=self.config),
                patch.object(utils, "run") as command,
            ):
                with self.assertRaisesRegex(ValueError, "another subscription"):
                    utils.initialize_lab(subscription_id=PRINCIPAL)
                with self.assertRaisesRegex(ValueError, "another region"):
                    utils.initialize_lab(location="eastus2")
                command.assert_not_called()

    def test_deployment_uses_azd_up_and_persisted_environment(self):
        with (
            patch.object(utils, "run") as command,
            patch.object(utils, "get_lab_outputs", return_value=self.lab),
        ):
            self.assertEqual(utils.deploy_lab(self.config), self.lab)
        args = command.call_args.args[0]
        self.assertEqual(args[0], "azd")
        self.assertIn("up", args)
        self.assertIn(self.config.environment_name, args)
        self.assertIn("--no-prompt", args)
        self.assertIs(command.call_args.kwargs["stream_output"], True)

    def test_runtime_secret_is_read_only_from_list_secrets_and_not_logged(self):
        secret = "unit-test-secret-not-a-real-key"
        result = subprocess.CompletedProcess(["az"], 0, json.dumps({"primaryKey": secret}), "")
        with patch.object(utils.subprocess, "run", return_value=result) as process:
            self.assertEqual(utils.get_runtime_key(self.lab["loadBalancing"]["apiKeyId"]), secret)
        args = process.call_args.args[0]
        self.assertIn("post", args)
        self.assertTrue(any("/listSecrets?api-version=2026-11-01" in arg for arg in args))
        self.assertNotIn(secret, self.output.getvalue())

    def test_commands_resolve_windows_launchers_but_log_the_logical_command(self):
        result = subprocess.CompletedProcess(["az"], 0, "{}", "")
        launcher = r"C:\Program Files\Azure CLI\wbin\az.cmd"
        with (
            patch.object(utils.shutil, "which", return_value=launcher) as which,
            patch.object(utils.subprocess, "run", return_value=result) as process,
        ):
            utils.run(["az", "account", "show"])
        which.assert_called_once_with("az")
        self.assertEqual(process.call_args.args[0], [launcher, "account", "show"])
        self.assertEqual(process.call_args.kwargs["encoding"], "utf-8")
        self.assertIn("Running: az account show", self.output.getvalue())

    def test_location_accepts_any_region_name_but_not_display_names(self):
        self.assertEqual(utils.LabConfig("aigw-labs", SUBSCRIPTION, "westeurope").location, "westeurope")
        with self.assertRaises(ValueError):
            utils.LabConfig("aigw-labs", SUBSCRIPTION, "West Europe")

    def test_runtime_key_rejects_classic_apim_and_arbitrary_urls(self):
        with patch.object(utils, "run") as command:
            for resource_id in (
                "https://untrusted.example/apiKeys/key",
                self.lab["loadBalancing"]["apiKeyId"].replace("/aigateways/", "/service/"),
            ):
                with self.assertRaises(ValueError):
                    utils.get_runtime_key(resource_id)
            command.assert_not_called()

    def test_telemetry_waits_for_endpoints_and_uses_dcr_scoped_role(self):
        dcr = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/managed/providers/Microsoft.Insights/dataCollectionRules/dcr"
        properties = {
            "DataCollectionRuleResourceId": dcr,
            "OTLPMetricsEndpoint": "https://monitor.example/metrics",
            "OTLPLogsEndpoint": "https://monitor.example/logs",
            "OTLPTracesEndpoint": "https://monitor.example/traces",
        }
        with (
            patch.object(utils, "_run_json", side_effect=[{"properties": {}}, {"properties": properties}]),
            patch.object(utils, "run") as command,
            patch.object(utils.time, "sleep") as sleep,
        ):
            utils.configure_telemetry(self.config, self.lab)
        sleep.assert_called_once_with(10)
        role_args, deployment_args = [call.args[0] for call in command.call_args_list]
        self.assertIn(dcr, role_args)
        self.assertIn(PRINCIPAL, role_args)
        self.assertIn(utils.MONITORING_PUBLISHER_ROLE, role_args)
        self.assertIn(str(utils.ROOT / "infra" / "telemetry.bicep"), deployment_args)
        self.assertIn("metricsEndpoint=https://monitor.example/metrics", deployment_args)
        self.assertFalse(any(arg.startswith("applicationInsightsId=") for arg in deployment_args))

    def test_telemetry_timeout_never_creates_a_broken_exporter(self):
        with (
            patch.object(utils, "_run_json", return_value={"properties": {}}),
            patch.object(utils, "run") as command,
        ):
            with self.assertRaises(TimeoutError):
                utils.configure_telemetry(self.config, self.lab, timeout_seconds=0)
            command.assert_not_called()

    def test_telemetry_exporter_deployment_retries_while_rbac_propagates(self):
        properties = {
            "DataCollectionRuleResourceId": f"/subscriptions/{SUBSCRIPTION}/resourceGroups/m/providers/"
            "Microsoft.Insights/dataCollectionRules/dcr",
            "OTLPMetricsEndpoint": "https://monitor.example/metrics",
            "OTLPLogsEndpoint": "https://monitor.example/logs",
            "OTLPTracesEndpoint": "https://monitor.example/traces",
        }
        failure = subprocess.CalledProcessError(1, ["az"], output="", stderr="BadRequest: not authorized yet")
        with (
            patch.object(utils, "_run_json", return_value={"properties": properties}),
            patch.object(utils, "run", side_effect=[utils.Output(True, ""), failure, utils.Output(True, "")]) as command,
            patch.object(utils.time, "sleep") as sleep,
        ):
            utils.configure_telemetry(self.config, self.lab)
        self.assertEqual(command.call_count, 3)
        sleep.assert_called_once_with(30)

    def test_query_uses_log_analytics_audience_and_preserves_table_shape(self):
        result = {"tables": [{"columns": [{"name": "TotalTokens"}], "rows": [[42]]}]}
        bodies = []

        def read_body(args, **_):
            body = args[args.index("--body") + 1]
            self.assertTrue(body.startswith("@"))
            bodies.append(json.loads(Path(body[1:]).read_text(encoding="utf-8")))
            return result

        query = "OTelLogs | where Attributes['a'] == \"b\" | take 1"
        with patch.object(utils, "_run_json", side_effect=read_body) as command:
            self.assertEqual(utils.query_log_analytics(WORKSPACE, query, SUBSCRIPTION), result)
        args = command.call_args.args[0]
        self.assertIn("https://api.loganalytics.io", args)
        self.assertEqual(bodies, [{"query": query, "timespan": "PT1H"}])
        self.assertFalse(Path(args[args.index("--body") + 1][1:]).exists())

    def test_prometheus_endpoint_comes_from_the_linked_monitor_workspace(self):
        amw = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/managed/providers/Microsoft.Monitor/accounts/amw"
        endpoint = "https://amw-abc.swedencentral.prometheus.monitor.azure.com/"
        with patch.object(utils, "_run_json", side_effect=[
            {"properties": {"AzureMonitorWorkspaceResourceId": amw}},
            {"properties": {"metrics": {"prometheusQueryEndpoint": endpoint}}},
        ]) as command:
            self.assertEqual(utils.get_prometheus_endpoint(self.lab), endpoint.rstrip("/"))
        urls = [call.args[0][call.args[0].index("--url") + 1] for call in command.call_args_list]
        self.assertTrue(urls[0].endswith(self.lab["monitoring"]["applicationInsightsId"] + "?api-version=2020-02-02"))
        self.assertTrue(urls[1].endswith(amw + "?api-version=2023-04-03"))

    def test_prometheus_query_uses_cli_token_without_logging_it(self):
        token = "unit-test-token-not-real"
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps({"status": "success", "data": {"result": [{"value": [1, "7"]}]}}).encode()
        endpoint = "https://amw-abc.swedencentral.prometheus.monitor.azure.com"
        with (
            patch.object(utils, "_run_json", return_value={"accessToken": token}) as command,
            patch.object(utils.requests, "get", return_value=response) as get,
        ):
            self.assertEqual(utils.query_prometheus(endpoint, "up"), [{"value": [1, "7"]}])
        self.assertIn("https://prometheus.monitor.azure.com", command.call_args.args[0])
        self.assertEqual(get.call_args.args[0], f"{endpoint}/api/v1/query")
        self.assertEqual(get.call_args.kwargs["params"], {"query": "up"})
        self.assertEqual(get.call_args.kwargs["headers"], {"Authorization": f"Bearer {token}"})
        self.assertNotIn(token, self.output.getvalue())

    def test_prometheus_query_rejects_other_hosts_before_getting_a_token(self):
        with patch.object(utils, "_run_json") as command:
            with self.assertRaises(ValueError):
                utils.query_prometheus("https://untrusted.example", "up")
        command.assert_not_called()

    def test_query_partial_errors_and_missing_tables_are_not_hidden(self):
        for response in ({"error": {"code": "PartialError"}}, {"tables": []}):
            with self.subTest(response=response):
                with patch.object(utils, "_run_json", return_value=response):
                    with self.assertRaises((RuntimeError, ValueError)):
                        utils.query_log_analytics(WORKSPACE, "OTelLogs", SUBSCRIPTION)

    def test_cleanup_wrong_confirmation_is_non_destructive(self):
        with (
            patch.object(utils, "get_lab_outputs", return_value=self.lab),
            patch.object(utils, "run") as command,
        ):
            with self.assertRaisesRegex(ValueError, "cancelled"):
                utils.cleanup_lab(self.config, "wrong")
            command.assert_not_called()

    def test_cleanup_refuses_missing_ownership_tags(self):
        with (
            patch.object(utils, "get_lab_outputs", return_value=self.lab),
            patch.object(utils, "run", return_value=utils.Output(True, "true")) as command,
            patch.object(utils, "_run_json", return_value={"tags": {"project": "another-project"}}),
        ):
            with self.assertRaisesRegex(ValueError, "ownership tags"):
                utils.cleanup_lab(self.config, self.lab["resourceGroupName"])
        self.assertEqual(command.call_count, 1)

    def test_cleanup_refuses_other_groups_with_same_azd_tag(self):
        group = self.lab["resourceGroupName"]
        tags = {"project": "ai-gateway-labs", "lab-id": "abcdefgh", "azd-env-name": "aigw-labs"}
        other_component = self.lab["monitoring"]["applicationInsightsId"].replace("insights-abcdefgh", "other")
        for other in (
            {"name": "unrelated", "managedBy": None},
            {"name": "other_managed", "managedBy": other_component},
        ):
            with self.subTest(other=other["name"]):
                with (
                    patch.object(utils, "get_lab_outputs", return_value=self.lab),
                    patch.object(utils, "_run_json", return_value={"tags": tags}),
                    patch.object(utils, "run", side_effect=[
                        utils.Output(True, "true"),
                        utils.Output(True, json.dumps([{"name": group, "managedBy": None}, other])),
                    ]) as command,
                ):
                    with self.assertRaisesRegex(ValueError, "Other groups"):
                        utils.cleanup_lab(self.config, group)
                self.assertFalse(any("down" in call.args[0] for call in command.call_args_list))

    def test_cleanup_checks_deletion_before_clearing_saved_outputs(self):
        group = self.lab["resourceGroupName"]
        tags = {"project": "ai-gateway-labs", "lab-id": "abcdefgh", "azd-env-name": "aigw-labs"}
        # Application Insights copies the lab tags to its OTLP managed group; Azure deletes that group itself.
        otlp_group = {
            "name": "ai_insights-abcdefgh_00000000_managed",
            "managedBy": self.lab["monitoring"]["applicationInsightsId"].upper(),
        }
        with (
            patch.object(utils, "get_lab_outputs", return_value=self.lab),
            patch.object(utils, "_run_json", return_value={"tags": tags}),
            patch.object(utils, "run", side_effect=[
                utils.Output(True, "true"),
                utils.Output(True, json.dumps([{"name": group, "managedBy": None}, otlp_group])),
                utils.Output(True, ""),
                utils.Output(True, "false"),
                utils.Output(True, ""),
            ]) as command,
        ):
            utils.cleanup_lab(self.config, group)
        commands = [call.args[0] for call in command.call_args_list]
        self.assertIn("down", commands[2])
        self.assertIn("--purge", commands[2])
        self.assertEqual(commands[-1][-4:], ["AI_GATEWAY_CONFIG", "", "--environment", "aigw-labs"])


if __name__ == "__main__":
    unittest.main()
