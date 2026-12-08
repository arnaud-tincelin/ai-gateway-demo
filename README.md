# Azure AI Gateway notebook labs

Notebook labs using the standalone, generally available
[`Microsoft.ApiManagement/aigateways`](https://learn.microsoft.com/azure/templates/microsoft.apimanagement/aigateways?pivots=deployment-language-bicep)
resource (management API `2026-11-01`), deployed with **Bicep and Azure Developer
CLI (`azd`)**. No API Management service, API, product, or XML policy is deployed.
Inspired by [Azure AI Gateway labs](https://github.com/Azure/aigateway/tree/main/labs).

## Prerequisites

- Python 3.13+, [uv](https://docs.astral.sh/uv/), and a Jupyter-capable editor.
- [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli),
  [azd](https://learn.microsoft.com/azure/developer/azure-developer-cli/install-azd),
  and Bicep (`az bicep install`).
- An Azure subscription with Contributor and Role Based Access Control
  Administrator permissions, or Owner.
- Model quota in Sweden Central, France Central, and UK South. The gateway,
  shared chat model, and monitoring default to Sweden Central. To use another
  AI Gateway region, list them with
  `az provider show --namespace Microsoft.ApiManagement --query "resourceTypes[?resourceType=='aigateways'].locations | [0]"`.

Azure CLI and azd are external tools, not Python packages. The dev container
(Debian 12) installs both, Python 3.13, uv, and the Bicep editor extension. It
installs the locked Python packages into a `.venv` container volume, so a host
virtual environment such as a Windows one is neither used nor overwritten; on
Microsoft-managed devices the packages come through the Central Feed Services
proxy. The azd hooks run with `sh` on Linux and macOS and with PowerShell 7
(`pwsh`) on Windows; the shared helpers resolve Windows launchers such as `az.cmd`.

## Deploy and run

```bash
az login --tenant <tenant-id>
az account set --subscription <subscription-id>
azd auth login --tenant-id <tenant-id>
uv sync
```

1. Run [setup.ipynb](./setup.ipynb). It creates or reuses the `aigw-labs` azd
   environment, pins its subscription and region, and executes `azd up`.
2. Run the supported labs in any order:
   - [load-balancing.ipynb](./load-balancing.ipynb): built-in model-alias routing,
     priority/weights, native failover rules, HTTP calls, SDK calls, timing plots,
     and the routing attempts recorded in native telemetry.
   - [token-rate-limiting.ipynb](./token-rate-limiting.ipynb): the built-in
     `tokenLimit` policy, 500 tokens/minute per runtime identity, visible HTTP 429s
     with `Retry-After`, and SDK retries.
   - [token-metrics-emitting.ipynb](./token-metrics-emitting.ipynb): traffic from
     three runtime keys, built-in token telemetry without any metric policy,
     request logs (KQL), the native token usage metric (PromQL), and plots.
3. When finished, run [clean-up-resources.ipynb](./clean-up-resources.ipynb).
   It requires an exact-name confirmation before `azd down`.

Alternatively, provision from the terminal:

```bash
azd env new aigw-labs --subscription <subscription-id> --location swedencentral
azd up
```

Do not initialize this existing repository from a different azd template.
Use `azd env select <name>` to choose another environment. Notebook helpers read
the selected environment; setup rejects subscription/region changes to an
existing environment instead of silently creating a different stack.

## Infrastructure

| File | Responsibility |
|------|----------------|
| [azure.yaml](./azure.yaml) | Infrastructure-only azd project and provisioning hooks |
| [infra/main.parameters.json](./infra/main.parameters.json) | azd environment substitutions, no credentials |
| [infra/main.bicep](./infra/main.bicep) | Subscription entry point, tagged resource group, stable resource names and non-secret azd outputs |
| [infra/lab.bicep](./infra/lab.bicep) | Standalone AI Gateway, registered models, aliases, policies, runtime keys and monitoring |
| [infra/foundry.bicep](./infra/foundry.bicep) | Foundry account/deployment, gateway managed-identity role and native provider |
| [infra/telemetry.bicep](./infra/telemetry.bicep) | Native OpenTelemetry exporter |
| [shared/utils.py](./shared/utils.py) | azd orchestration, runtime-key retrieval, telemetry readiness, KQL/PromQL and guarded cleanup |

The stack creates one gateway, one shared chat model account, three regional
routing accounts, Application Insights and Log Analytics. Models use
pay-as-you-go `GlobalStandard` capacity; the routing example does not buy PTUs.
Change model names, versions and capacities in the Bicep entry point; change
regional priorities/weights in the Bicep lab.

The gateway is a standalone resource with the `Standard` AI Gateway SKU, **not**
a classic API Management service. Every gateway resource (gateway, model
providers, models, aliases, runtime keys and telemetry exporter) and the
`listSecrets` call use the generally available `2026-11-01` management API, following the
[ARM REST specification](https://github.com/Azure/azure-rest-api-specs/blob/main/specification/apimanagement/resource-manager/Microsoft.ApiManagement/AIGateway/stable/2026-11-01/openapi.json).
On that contract, providers set `modelProviderType`, `foundry.endpoint.url` and a
top-level managed-identity `authentication` block; a model's `supportedEndpoints`
decide its API format (there is no `apiFormat`); and the exporter sets
`telemetryExporterType`, `{url}` signal endpoints and top-level `authentication`.
Narrow `BCP081` suppressions remain because the Bicep compiler does not bundle
these resource types yet.

Native Foundry providers use the account's canonical `properties.endpoint`
(`https://<account-name>.cognitiveservices.azure.com/`), following the
[upstream registration sample](https://github.com/Azure/aigateway/blob/main/labs/02-first-model-call/infra/publish-model.bicep).
Do not substitute an `openai.azure.com` endpoint or the specialized
`AI Foundry API` entry from `properties.endpoints`.

### Built-in capabilities that replace APIM policies

| Original APIM lab | AI Gateway built-in replacement |
|-------------------|---------------------------------|
| Backend pool, `set-backend-service` and `retry` XML | Alias `backendModels` priority/weight with native `failures` rules and `maxRetryAttempts` |
| `azure-openai-token-limit` per product subscription | Alias `tokenLimit` policy per runtime identity |
| `azure-openai-emit-token-metric` with custom dimensions | Native token usage/cost metrics, request logs and traces; no policy |
| APIs, OpenAPI imports, products and subscription keys | Native providers, registered models, aliases and runtime API keys |
| `azure-openai-semantic-cache-*` with Azure Managed Redis | None: the standalone gateway has no response cache, so that lab was removed |

- All clients use the OpenAI v1 models endpoint reported by the gateway,
  `.../default/models/openai/v1`, with a callable alias in the `model` field and
  Bearer authentication. No Azure OpenAI deployment path or `api-version` query
  parameter is used on the client side.
- Priority chooses the preferred backend tier; it does not enable retries.
  The load-balancing alias has explicit native
  [failure rules](https://ai.gateway.azure.com/docs/models/failover):
  HTTP 429, transient HTTP 408/500/502/503/504, and connection failures exclude
  the failed backend for 60 seconds. Two additional backend attempts allow the
  request to try both secondary models without retrying the failed model.
  Without matching `failures` and a positive `maxRetryAttempts` (default: zero),
  errors reach the client even when secondary capacity is available.
  Exhausting all eligible backends can still return errors; keep SDK retries.
- The routing notebook sends a bounded, four-worker burst of 20 short requests
  against the lab's 10-request/minute regional deployments. It requires a
  **successful** UK South or Sweden Central response to verify failover, reports
  HTTP status counts separately, and distinguishes failed requests in its plot.
  Slow sequential calls or increased deployment capacity might never exhaust
  France Central's quota and therefore do not demonstrate failover. It then reads
  `azure.ai_gateway.routing.backend` and `azure.ai_gateway.routing.attempt` from
  the request logs to show the failover attempts that the client never sees.
- Native token/cost metrics (`azure.ai_gateway.client.token.usage` and
  `azure.ai_gateway.client.token.cost`) go to the managed Azure Monitor workspace
  (Prometheus) and are labeled by alias, token type and runtime key. Request logs
  and traces go to Log Analytics (`OTelLogs`/`OTelSpans`), not the old APIM
  `customMetrics` schema or arbitrary header dimensions.

### Telemetry deployment

The pre-provision hook registers the needed Azure providers. Application Insights
creates OTLP endpoints and a managed data collection rule asynchronously. The
post-provision hook waits for those endpoints, assigns **Monitoring Metrics
Publisher** to the gateway identity on that rule, and deploys the Bicep exporter:
the same OpenTelemetry exporter that the AI Gateway portal's **Configure
telemetry** wizard creates, which also enables the portal's built-in
**Monitoring** dashboard. The DCR's managed resource group blocks ARM
deployments, so that one RBAC grant must use the direct Azure CLI
role-assignment operation. This follows the
[official telemetry deployment pattern](https://github.com/Azure/aigateway/tree/main/labs/13-monitoring/infra).

Provisioning may take several minutes. Inference permissions and telemetry
ingestion can also take time to propagate. Hook failures stop deployment and
surface the Azure error; rerunning `azd up` safely retries the same environment.
Payload capture is disabled. The notebooks query logs and the Prometheus metric
with your Azure CLI identity, which needs read access to the Log Analytics
workspace and the managed Azure Monitor workspace (for example **Monitoring Data
Reader**).

### Credentials, costs and cleanup

Runtime keys grant **gateway-wide access**. Bicep outputs contain key resource
IDs only; notebooks retrieve `listSecrets` into memory and never print or
persist the values. Keep the ignored local azd environment private.

Model calls, monitoring and gateway usage can incur charges; pricing and limits
may change. Cleanup verifies resource group ownership and refuses to run if
another group shares the azd environment tag. Application Insights copies the
lab's tags to its OTLP managed resource group (`ai_insights-*_managed`, managed by
the component); Azure deletes that group after the component, so cleanup does
not count it.

The previous APIM and Terraform implementation, including its semantic caching
Redis cache, is no longer part of this repository. Replacing it did **not**
migrate or delete existing Azure deployments: if a `poc-genai-gateway-*` resource
group from it still exists, delete it separately to avoid duplicate charges.
Any legacy state files remain ignored and untouched.

## Validate locally

```bash
uv sync --locked
az bicep build --file infra/main.bicep
az bicep build --file infra/telemetry.bicep
uv run python -m unittest discover -s tests
```

Local tests do not provision or delete Azure resources. Run the notebooks for live
verification of gateway behavior and telemetry; cleanup is deliberately
interactive so a full deployment is not accidentally destroyed.

## Current live deployment status

Verified on **2026-12-07** against the generally available service (management
API `2026-11-01`) in the `aigw-labs` environment in Sweden Central, from Windows:

- [setup.ipynb](./setup.ipynb) ran `azd up` with both hooks. The post-provision
  hook created the GA OpenTelemetry exporter, which the preview service had
  rejected with `InternalServerError`.
- Obsolete deployments were removed from the lab resource group: an unused
  `gpt-4.1-mini` Foundry deployment and two gateway models (`gpt-4.1-mini` and
  `gpt-5.4-nano`) that were not managed by the Bicep templates. No API Management
  service from the original labs remains in the subscription.
- [load-balancing.ipynb](./load-balancing.ipynb): the 20-request HTTP burst
  returned **20 HTTP 200s** (11 France Central, 5 Sweden Central, 4 UK South)
  and the 20 SDK calls succeeded (10 UK South, 10 Sweden Central). The request
  logs show the France Central 429 recovered by a second attempt on a priority-2
  model.
- [token-rate-limiting.ipynb](./token-rate-limiting.ipynb): 7 calls succeeded,
  the first gateway 429 arrived on call 7, and 23 calls received HTTP 429 with a
  `Retry-After` of 1–11 seconds; all 6 SDK calls succeeded after retries.
- [token-metrics-emitting.ipynb](./token-metrics-emitting.ipynb): the request
  logs and the native `azure.ai_gateway.client.token.usage` metric both reported
  exactly the tokens of the run for each runtime key (1,809, 871 and 939 total
  tokens).

The results and plots are saved in the notebooks; no runtime key value is saved.
Clean-up was validated without deleting the deployment: a wrong confirmation
cancels it, and the ownership and tag checks pass up to `azd down`. The
deployment remains running.
