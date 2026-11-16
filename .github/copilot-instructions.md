# Project conventions

- Use azd to provision and clean up environments, with Bicep infrastructure rooted at `infra/main.bicep` and hooks in `azure.yaml`.
- Use the standalone `Microsoft.ApiManagement/aigateways` resource and its native model providers, models, aliases, runtime keys, and telemetry exporters.
- Check new AI Gateway properties against the published ARM REST specification; resource types can lag in the Bicep compiler.
- Keep the Jupyter notebooks as the lab interface. Share Azure CLI orchestration in `shared/utils.py`.
- Never print, persist, or output runtime key values. Read them into memory with the gateway `listSecrets` operation.
- Preserve the saved lab identity across setup reruns. Cleanup must check the resource group name, subscription, and ownership tags.
- See [README.md](../README.md) for deployment, native capability differences, and validation commands.
