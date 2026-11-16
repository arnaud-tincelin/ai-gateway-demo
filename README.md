# Azure AI Gateway notebook labs

Notebook labs using the standalone
[`Microsoft.ApiManagement/aigateways`](https://learn.microsoft.com/azure/templates/microsoft.apimanagement/aigateways?pivots=deployment-language-bicep)
resource, deployed with **Bicep and Azure Developer CLI (`azd`)**.
Inspired by [Azure AI Gateway labs](https://github.com/Azure/aigateway/tree/main/labs).

## Prerequisites

- Python 3.13+, [uv](https://docs.astral.sh/uv/), and a Jupyter-capable editor.
- [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli),
  [azd](https://learn.microsoft.com/azure/developer/azure-developer-cli/install-azd),
  and Bicep (`az bicep install`).
- An Azure subscription with Contributor and Role Based Access Control
  Administrator permissions, or Owner.
- Model quota in Sweden Central, France Central, and UK South. AI Gateway public
  preview is available in Sweden Central and East US 2.

Azure CLI and azd are external tools, not Python packages. The dev container
installs both and the Bicep editor extension.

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
   - [load-balancing.ipynb](./load-balancing.ipynb): native model-alias routing,
     priority/weights, quota failover, HTTP calls, SDK calls, and timing plots.
   - [token-rate-limiting.ipynb](./token-rate-limiting.ipynb): a 500-token/minute
     native allowance per runtime identity, visible HTTP 429s, and SDK retries.
   - [token-metrics-emitting.ipynb](./token-metrics-emitting.ipynb): traffic from
     three runtime keys, native token usage telemetry, KQL analysis, and plots.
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
| [infra/telemetry.bicep](./infra/telemetry.bicep) | Native OTLP exporter |
| [shared/utils.py](./shared/utils.py) | azd orchestration, runtime-key retrieval, telemetry readiness, KQL and guarded cleanup |

The stack creates one gateway, one shared chat model account, three regional
routing accounts, Application Insights and Log Analytics. Models use
pay-as-you-go `GlobalStandard` capacity; the routing example does not buy PTUs.
Change model names, versions and capacities in the Bicep entry point; change
regional priorities/weights in the Bicep lab.

The gateway is a standalone resource with the `Standard` AI Gateway SKU, **not**
a classic API Management service. Gateway creation and the load-balancing alias
use the published `2026-11-01` contract. The alias explicitly configures
`failures` and `maxRetryAttempts` for native backend failover, following the
[ARM REST specification](https://github.com/Azure/azure-rest-api-specs/blob/main/specification/apimanagement/resource-manager/Microsoft.ApiManagement/AIGateway/stable/2026-11-01/openapi.json).
Other model/provider/alias/key and telemetry management uses the working
`2025-09-01-preview` contract verified against the
[official public CLI](https://github.com/Azure/aigateway/tree/main/cli) and live
Azure responses, including `displayName`, `apiFormat`, and full supported endpoint
paths. The provider endpoint comes from the account's `properties.endpoint`.
Published newer specifications differ from the currently deployed service.
Narrow Bicep diagnostic suppressions cover resource types not yet bundled with
the compiler.

Native Foundry providers use the account's canonical `properties.endpoint`
(`https://<account-name>.cognitiveservices.azure.com/`), following the
[upstream registration sample](https://github.com/Azure/aigateway/blob/main/labs/02-first-model-call/infra/publish-model.bicep).
Do not substitute an `openai.azure.com` endpoint or the specialized
`AI Foundry API` entry from `properties.endpoints`: the deployed gateway rejects
both for `foundry.endpoint`.

### Native capability differences

- **Semantic caching was removed**, including its notebook and Redis
  infrastructure, because it is not a supported standalone AI Gateway policy.
- Native providers, registered models and aliases replace APIM APIs, OpenAPI
  imports, products and subscription-scoped credentials.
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
  A model-local fallback policy alone did not provide this alias failover.
  Exhausting all eligible backends can still return errors; keep SDK retries.
- The routing notebook sends a bounded, four-worker burst of 20 short requests
  against the lab's 10-request/minute regional deployments. It requires a
  **successful** UK South or Sweden Central response to verify failover, reports
  HTTP status counts separately, and distinguishes failed requests in its plot.
  Slow sequential calls or increased deployment capacity might never exhaust
  France Central's quota and therefore do not demonstrate failover.
- Native OTLP token/cost metrics go to the managed Azure Monitor workspace.
  Request usage logs and traces go to Log Analytics (`OTelLogs`/`OTelSpans`),
  not the old APIM `customMetrics` schema or arbitrary header dimensions.

### Telemetry deployment

The pre-provision hook registers the needed Azure providers. Application Insights
creates OTLP endpoints and a managed data collection rule asynchronously. The
post-provision hook waits for those endpoints, assigns **Monitoring Metrics
Publisher** to the gateway identity on that rule, and deploys the Bicep exporter.
The DCR's managed resource group blocks ARM deployments, so that one RBAC grant
must use the direct Azure CLI role-assignment operation. This follows the
[official telemetry deployment pattern](https://github.com/Azure/aigateway/tree/main/labs/13-monitoring/infra).

Provisioning may take several minutes. Inference permissions and telemetry
ingestion can also take time to propagate. Hook failures stop deployment and
surface the Azure error; rerunning `azd up` safely retries the same environment.
Payload capture is disabled.

### Credentials, costs and cleanup

Runtime keys grant **gateway-wide access**. Bicep outputs contain key resource
IDs only; notebooks retrieve `listSecrets` into memory and never print or
persist the values. Keep the ignored local azd environment private.

Model calls, monitoring and gateway usage can incur charges; preview pricing and
limits may change. Cleanup verifies resource group ownership and refuses to run
if another group shares the azd environment tag.

Replacing the repository's previous infrastructure implementation does **not**
migrate or delete existing Azure deployments. Any legacy state files remain
ignored and untouched. Retire old resources separately using their original
configuration or the Azure portal to avoid duplicate charges.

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

The `aigw-labs` environment in Sweden Central is deployed: the standalone
gateway, four Foundry accounts, three model aliases, five runtime keys, and
monitoring resources exist. The routing and token-rate-limiting notebooks have
been executed successfully, including their SDK calls and plots.

Quota failover was reverified on **2026-11-16** without changing priorities:
the routing notebook's 20-request HTTP burst returned **20 HTTP 200s**:
11 from France Central, 4 from UK South, and 5 from Sweden Central.
The following 20 SDK calls succeeded through the secondary tier
(10 UK South, 10 Sweden Central). These results and the timing plot are saved
in the notebook; no runtime key value is saved.

**Native telemetry is blocked by the Azure preview service.** Creation of the
native telemetry exporter currently returns `InternalServerError` through the
official CLI and the documented management APIs. The newer API additionally
rejects the OTLP URLs returned by Application Insights. The required DCR and its
publishing role exist, but no exporter was created.

Consequently the post-provision telemetry hook and the token telemetry notebook's
KQL/plot stage are not verified or fully working. This is deliberately reported
as a failure, not replaced with fabricated/client-generated gateway metrics.
The user chose to keep Sweden Central rather than create another regional
gateway. The deployment remains running for the working labs.
