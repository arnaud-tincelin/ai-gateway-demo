import ast
import io
import json
import re
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import nbformat
import requests

from test_utils import config_fixture, lab_fixture, utils

ROOT = Path(__file__).resolve().parents[1]
NOTEBOOKS = (
    "setup.ipynb",
    "load-balancing.ipynb",
    "token-rate-limiting.ipynb",
    "token-metrics-emitting.ipynb",
    "clean-up-resources.ipynb",
)


def notebook(name):
    return nbformat.read(ROOT / name, as_version=4)


def code_cells(name):
    return [cell.source for cell in notebook(name).cells if cell.cell_type == "code"]


def response(status=200):
    result = requests.Response()
    result.status_code = status
    result.reason = "OK" if status == 200 else "Too Many Requests"
    result._content = json.dumps({
        "choices": [{"message": {"content": "A test completion."}}],
        "usage": {"total_tokens": 100},
    }).encode()
    return result


def regional_response(region, status=200):
    result = response(status)
    if region:
        result.headers["x-ms-region"] = region
    return result


class NotebookTests(unittest.TestCase):
    def _run_routing_http(self, responses):
        namespace = {
            "utils": utils,
            "model_base_url": lab_fixture()["gateway"]["modelBaseUrl"],
            "model_alias": "load-balancing",
            "inference_api_key": "test-only-key",
        }
        with (
            patch.object(requests.Session, "send", side_effect=responses) as send,
            patch("time.sleep"),
            redirect_stdout(io.StringIO()),
        ):
            exec(code_cells("load-balancing.ipynb")[1], namespace)
        return namespace, send

    def test_only_supported_notebooks_remain_and_are_valid_python(self):
        self.assertEqual({p.name for p in ROOT.glob("*.ipynb")}, set(NOTEBOOKS))
        for name in NOTEBOOKS:
            with self.subTest(notebook=name):
                document = notebook(name)
                nbformat.validate(document)
                for cell in document.cells:
                    if cell.cell_type == "code":
                        compile(cell.source, name, "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
                        self.assertNotIn("terraform", cell.source.lower())
                        self.assertNotIn("AzureOpenAI", cell.source)

    def test_local_markdown_links_resolve(self):
        for name in NOTEBOOKS:
            for cell in notebook(name).cells:
                if cell.cell_type != "markdown":
                    continue
                for target in re.findall(r"\]\(([^)]+)\)", cell.source):
                    if "://" not in target and not target.startswith("#"):
                        with self.subTest(notebook=name, target=target):
                            self.assertTrue((ROOT / target.split("#")[0]).exists())

    def test_initialization_uses_native_aliases_and_never_prints_keys(self):
        expected = (
            ("load-balancing.ipynb", "load-balancing"),
            ("token-rate-limiting.ipynb", "token-rate-limiting"),
            ("token-metrics-emitting.ipynb", "token-metrics-emitting"),
        )
        for name, alias in expected:
            with self.subTest(notebook=name):
                capture = io.StringIO()
                namespace = {}
                with (
                    patch.object(utils, "get_lab_outputs", return_value=lab_fixture()),
                    patch.object(utils, "get_runtime_key", return_value="test-secret-never-print"),
                    redirect_stdout(capture),
                ):
                    exec(code_cells(name)[0], namespace)
                self.assertEqual(namespace["model_alias"], alias)
                self.assertTrue(namespace["model_base_url"].endswith("/default/models/openai/v1"))
                self.assertNotIn("test-secret-never-print", capture.getvalue())

    def test_routing_http_verifies_successful_secondary_responses_without_client_retries(self):
        namespace, send = self._run_routing_http(
            [regional_response("France Central") for _ in range(10)]
            + [regional_response("UK South") for _ in range(5)]
            + [regional_response("Sweden Central") for _ in range(5)]
        )
        self.assertEqual(send.call_count, 20)
        request = send.call_args.args[0]
        self.assertEqual(request.url, namespace["model_base_url"] + "/chat/completions")
        self.assertEqual(request.headers["Authorization"], "Bearer test-only-key")
        self.assertEqual(json.loads(request.body)["model"], "load-balancing")
        self.assertEqual(json.loads(request.body)["max_completion_tokens"], 100)
        self.assertEqual(send.call_args.kwargs["timeout"], 120)
        self.assertEqual(namespace["successful_regions"], {
            "France Central": 10, "UK South": 5, "Sweden Central": 5,
        })
        self.assertEqual(namespace["secondary_successes"], 10)
        self.assertTrue(all(status == 200 for _, _, status in namespace["api_runs"]))

    def test_routing_http_cannot_claim_failover_from_primary_or_failed_secondary_responses(self):
        for responses in (
            [regional_response("France Central") for _ in range(20)],
            [regional_response("France Central") for _ in range(10)]
            + [regional_response("UK South", 429) for _ in range(10)],
            [regional_response(None) for _ in range(20)],
        ):
            with self.subTest(regions=[item.headers.get("x-ms-region") for item in responses]):
                with self.assertRaisesRegex(RuntimeError, "Failover is not verified"):
                    self._run_routing_http(responses)

    def test_routing_http_surfaces_unexpected_errors(self):
        with self.assertRaises(requests.HTTPError):
            self._run_routing_http([regional_response("France Central", 401) for _ in range(20)])

    def test_routing_chart_distinguishes_failed_calls_from_successful_regions(self):
        import matplotlib.pyplot as plt

        namespace = {"api_runs": [
            (0.2, "France Central", 200),
            (0.3, "UK South", 200),
            (0.1, "Sweden Central", 429),
            (0.4, "Not reported", 503),
        ]}
        try:
            with patch.object(plt, "show"), redirect_stdout(io.StringIO()):
                exec(code_cells("load-balancing.ipynb")[2], namespace)
            self.assertEqual(list(namespace["df"]["Status"]), [200, 200, 429, 503])
            labels = [text.get_text() for text in namespace["ax"].get_legend().get_texts()]
            self.assertEqual(labels, ["France Central", "UK South", "Failed request"])
        finally:
            plt.close("all")

    def test_token_http_flow_uses_bearer_v1_and_requires_actual_429s(self):
        namespace = {
            "utils": utils,
            "model_base_url": lab_fixture()["gateway"]["modelBaseUrl"],
            "model_alias": "token-rate-limiting",
            "runtime_key": "test-only-key",
        }
        with (
            patch.object(requests, "post", side_effect=[response()] * 5 + [response(429)] * 25) as post,
            redirect_stdout(io.StringIO()),
        ):
            exec(code_cells("token-rate-limiting.ipynb")[1], namespace)
        args, kwargs = post.call_args
        self.assertEqual(args[0], namespace["model_base_url"] + "/chat/completions")
        self.assertEqual(kwargs["headers"], {"Authorization": "Bearer test-only-key"})
        self.assertEqual(kwargs["json"]["model"], "token-rate-limiting")
        self.assertEqual(kwargs["json"]["max_completion_tokens"], 100)
        self.assertEqual(sum(status == 429 for _, status in namespace["api_runs"]), 25)
        self.assertNotIn("api-version", args[0])

    def test_token_http_flow_cannot_claim_success_without_throttling(self):
        namespace = {
            "utils": utils, "model_base_url": "https://example/default/models/openai/v1",
            "model_alias": "token-rate-limiting", "runtime_key": "test-only-key",
        }
        with patch.object(requests, "post", return_value=response()), redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, "No gateway 429"):
                exec(code_cells("token-rate-limiting.ipynb")[1], namespace)

    def test_cleanup_notebook_checks_confirmation_without_deleting(self):
        with (
            patch.object(utils, "load_lab_config", return_value=config_fixture()),
            patch.object(utils, "get_lab_outputs", return_value=lab_fixture()),
            patch.object(utils, "run") as command,
            patch("builtins.input", return_value="cancel"),
            redirect_stdout(io.StringIO()),
        ):
            with self.assertRaisesRegex(ValueError, "cancelled"):
                exec(code_cells("clean-up-resources.ipynb")[0], {})
            command.assert_not_called()

    def test_request_logs_wait_until_they_cover_this_runs_tokens(self):
        import datetime

        columns = [{"name": name} for name in (
            "TimeGenerated", "TotalTokens", "InputTokens", "OutputTokens", "EstimatedCost", "ApiKeyId",
        )]
        rows = [
            ["2026-12-07T18:00:00Z", 100, 40, 60, 0.0001, f"metrics-{i}"] for i in range(1, 4)
        ]
        # Every key is present, but metrics-3 has not logged all of this run's tokens yet.
        partial_rows = rows[:2] + [["2026-12-07T18:00:00Z", 60, 20, 40, 0.0001, "metrics-3"]]
        responses = [
            {"tables": [{"columns": columns, "rows": partial_rows}]},
            {"tables": [{"columns": columns, "rows": rows}]},
        ]
        namespace = {
            "utils": utils, "model_alias": "token-metrics-emitting",
            "workspace_id": lab_fixture()["monitoring"]["logAnalyticsCustomerId"],
            "subscription_id": lab_fixture()["subscriptionId"],
            "run_started_at": datetime.datetime(2026, 12, 7, 18, 0, tzinfo=datetime.timezone.utc),
            "run_tokens": {f"metrics-{i}": 100 for i in range(1, 4)},
        }
        with (
            patch.object(utils, "query_log_analytics", side_effect=responses) as query,
            patch("time.sleep") as sleep,
            redirect_stdout(io.StringIO()),
        ):
            exec(code_cells("token-metrics-emitting.ipynb")[4], namespace)
        self.assertEqual(query.call_count, 2)
        sleep.assert_called_once_with(15)
        self.assertIn("datetime(2026-12-07T17:59:00Z)", query.call_args.args[1])
        self.assertEqual(namespace["df"]["TotalTokens"].sum(), 300)

    def test_native_token_metric_measures_the_increase_of_this_run(self):
        def series(key, token_type, value, instance="a"):
            return {"metric": {"azure.ai_gateway.api_key_id": key, "gen_ai.token.type": token_type,
                               "service.instance.id": instance},
                    "value": [1796666905.3, str(value)]}

        def usage(totals, instance="a"):
            return [
                series(key, token_type, value * total / 30, instance)
                for key, total in totals.items()
                for token_type, value in (("prompt_tokens", 20), ("completion_tokens", 10), ("total_tokens", 30))
            ]

        # An earlier run left cumulative counters behind, including a series of an instance that has since stopped.
        baseline = usage({"metrics-1": 30}) + usage({"metrics-2": 300}, instance="stopped")
        not_yet_exported = usage({"metrics-1": 30, "metrics-2": 15, "metrics-3": 30})
        exported = usage({"metrics-1": 60, "metrics-2": 30, "metrics-3": 30}) + usage({"metrics-1": 15}, "new")
        endpoint = "https://amw.swedencentral.prometheus.monitor.azure.com"
        namespace = {"utils": utils, "lab": lab_fixture(), "model_alias": "token-metrics-emitting"}
        with (
            patch.object(utils, "get_prometheus_endpoint", return_value=endpoint),
            patch.object(utils, "query_prometheus", side_effect=[baseline, not_yet_exported, exported]) as query,
            patch("time.sleep") as sleep,
            redirect_stdout(io.StringIO()),
        ):
            exec(code_cells("token-metrics-emitting.ipynb")[1], namespace)
            self.assertEqual(namespace["run_tokens"], {f"metrics-{i}": 0 for i in range(1, 4)})
            namespace["run_tokens"].update({"metrics-1": 45, "metrics-2": 30, "metrics-3": 30})
            exec(code_cells("token-metrics-emitting.ipynb")[5], namespace)
        sleep.assert_called_once_with(15)
        promql = query.call_args.args[1]
        self.assertIn('__name__="azure.ai_gateway.client.token.usage"', promql)
        self.assertIn('"gen_ai.request.model"="token-metrics-emitting"', promql)
        self.assertIn(lab_fixture()["monitoring"]["applicationInsightsId"].lower(), promql)
        metrics = namespace["metrics"]
        self.assertEqual(list(metrics.index), ["metrics-1", "metrics-2", "metrics-3"])
        self.assertEqual(list(metrics.columns), ["prompt_tokens", "completion_tokens", "total_tokens"])
        self.assertEqual(list(metrics["total_tokens"]), [45, 30, 30])
        self.assertEqual(list(metrics["prompt_tokens"]), [30, 20, 20])

    def test_routing_telemetry_requires_a_failover_attempt(self):
        import datetime

        columns = [{"name": name} for name in ("Backend", "Attempt", "Status", "Records")]
        without_failover = {"tables": [{"columns": columns, "rows": [["lb-frc/frc-chat", 1, 200, 3]]}]}
        with_failover = {"tables": [{"columns": columns, "rows": [
            ["lb-frc/frc-chat", 1, 200, 3],
            ["lb-frc/frc-chat", 1, 429, 1],
            ["lb-uks/uks-chat", 2, 200, 1],
        ]}]}
        namespace = {
            "utils": utils, "lab": lab_fixture(), "model_alias": "load-balancing",
            "routing_started_at": datetime.datetime(2026, 12, 7, 18, 0, tzinfo=datetime.timezone.utc),
            "api_runs": [(0.1, "France Central", 200)] * 3 + [(0.1, "UK South", 200)],
            "successful_sdk_calls": 0,
        }
        with (
            patch.object(utils, "query_log_analytics", side_effect=[without_failover, with_failover]) as query,
            patch("time.sleep") as sleep,
            redirect_stdout(io.StringIO()),
        ):
            exec(code_cells("load-balancing.ipynb")[4], namespace)
        sleep.assert_called_once_with(15)
        self.assertIn("datetime(2026-12-07T17:59:00Z)", query.call_args.args[1])
        self.assertEqual(namespace["routing"]["Attempt"].max(), 2)


if __name__ == "__main__":
    unittest.main()
