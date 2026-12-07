targetScope = 'resourceGroup'

@description('Name of the existing AI Gateway in this resource group.')
param gatewayName string

@description('Complete OTLP metrics URL reported by Application Insights after ingestion is enabled.')
@minLength(1)
param metricsEndpoint string

@description('Complete OTLP logs URL reported by Application Insights after ingestion is enabled.')
@minLength(1)
param logsEndpoint string

@description('Complete OTLP traces URL reported by Application Insights after ingestion is enabled.')
@minLength(1)
param tracesEndpoint string

// The generally available 2026-11-01 AI Gateway types are not yet bundled with the Bicep compiler.
#disable-next-line BCP081
resource gateway 'Microsoft.ApiManagement/aigateways@2026-11-01' existing = {
  name: gatewayName
}

#disable-next-line BCP081
resource defaultWorkspace 'Microsoft.ApiManagement/aigateways/workspaces@2026-11-01' existing = {
  parent: gateway
  name: 'default'
}

// Same exporter as the AI Gateway portal's Configure telemetry wizard. An OpenTelemetry exporter carries no
// applicationInsights block: the portal finds the component from the data collection rule in the endpoint URLs.
#disable-next-line BCP081
resource exporter 'Microsoft.ApiManagement/aigateways/workspaces/telemetryExporters@2026-11-01' = {
  parent: defaultWorkspace
  name: 'appinsights'
  properties: {
    telemetryExporterType: 'OpenTelemetry'
    payloadCapture: false
    openTelemetry: {
      metricsEndpoint: {
        url: metricsEndpoint
      }
      logsEndpoint: {
        url: logsEndpoint
      }
      tracesEndpoint: {
        url: tracesEndpoint
      }
    }
    // The gateway's system-assigned identity publishes with Monitoring Metrics Publisher on the managed DCR.
    authentication: {
      managedIdentity: {
        resource: 'https://monitor.azure.com'
      }
    }
  }
}

output telemetryExporterId string = exporter.id
