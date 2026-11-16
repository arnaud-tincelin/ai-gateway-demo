targetScope = 'resourceGroup'

param gatewayName string
param applicationInsightsId string

@description('Complete OTLP metrics URL reported by Application Insights after ingestion is enabled.')
@minLength(1)
param metricsEndpoint string

@minLength(1)
param logsEndpoint string

@minLength(1)
param tracesEndpoint string

#disable-next-line BCP081
resource gateway 'Microsoft.ApiManagement/aigateways@2025-09-01-preview' existing = {
  name: gatewayName
}

#disable-next-line BCP081
resource defaultWorkspace 'Microsoft.ApiManagement/aigateways/workspaces@2025-09-01-preview' existing = {
  parent: gateway
  name: 'default'
}

#disable-next-line BCP081
resource exporter 'Microsoft.ApiManagement/aigateways/workspaces/telemetryExporters@2025-09-01-preview' = {
  parent: defaultWorkspace
  name: 'appinsights'
  properties: {
    kind: 'OpenTelemetry'
    payloadCapture: false
    applicationInsights: {
      resourceId: applicationInsightsId
    }
    openTelemetry: {
      metricsEndpoint: metricsEndpoint
      logsEndpoint: logsEndpoint
      tracesEndpoint: tracesEndpoint
      credentials: {
        managedIdentity: {
          resource: 'https://monitor.azure.com'
        }
      }
    }
  }
}

output telemetryExporterId string = exporter.id
