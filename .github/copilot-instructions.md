# Project conventions

- Use azd to provision and clean up environments, with Bicep infrastructure rooted at `infra/main.bicep` and hooks in `azure.yaml`.
- Use the standalone, generally available `Microsoft.ApiManagement/aigateways` resource on management API `2026-11-01` and its native model providers, models, aliases, runtime keys, and telemetry exporters. Prefer built-in gateway features (alias routing and failover, `tokenLimit`, native telemetry) over custom logic; never add API Management services or XML policies.
- Check new AI Gateway properties against the published ARM REST specification; resource types can lag in the Bicep compiler.
- Keep the Jupyter notebooks as the lab interface. Share Azure CLI orchestration in `shared/utils.py`, and run CLI tools through its `run()` helper so Windows launchers such as `az.cmd` resolve.
- Never print, persist, or output runtime key values. Read them into memory with the gateway `listSecrets` operation.
- Preserve the saved lab identity across setup reruns. Cleanup must check the resource group name, subscription, and ownership tags.
- See [README.md](../README.md) for deployment, native capability differences, and validation commands.
