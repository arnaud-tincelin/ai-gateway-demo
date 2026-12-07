targetScope = 'resourceGroup'

param environmentName string
param uniqueName string
param location string
param chatModelName string
param chatModelVersion string
param chatModelCapacity int
param routingModelName string
param routingModelVersion string
param routingModelCapacity int
param tokensPerMinute int
param tags object

var routingBackends = [
  { name: 'frc', location: 'francecentral', priority: 1, weight: 100 }
  { name: 'uks', location: 'uksouth', priority: 2, weight: 50 }
  { name: 'swc', location: 'swedencentral', priority: 2, weight: 50 }
]
var secondaryBackends = skip(routingBackends, 1)
var keyNames = [
  'load-balancing'
  'token-rate-limiting'
  'metrics-1'
  'metrics-2'
  'metrics-3'
]

#disable-next-line BCP081
resource gateway 'Microsoft.ApiManagement/aigateways@2026-11-01' = {
  name: 'aigw-${uniqueName}'
  location: location
  tags: tags
  identity: {
    type: 'SystemAssigned'
  }
  sku: {
    name: 'Standard'
  }
  properties: {}
}

// AI Gateway creates its default workspace; the management API does not support workspace PUT.
// The generally available 2026-11-01 AI Gateway types are not yet bundled with the Bicep compiler.
#disable-next-line BCP081
resource defaultWorkspace 'Microsoft.ApiManagement/aigateways/workspaces@2026-11-01' existing = {
  parent: gateway
  name: 'default'
}

module chatBackend './foundry.bicep' = {
  name: 'chat-backend'
  params: {
    accountName: 'ai-chat-${uniqueName}'
    location: location
    gatewayName: gateway.name
    gatewayPrincipalId: gateway.identity.principalId
    providerName: 'chat-foundry'
    modelName: chatModelName
    modelVersion: chatModelVersion
    capacity: chatModelCapacity
    tags: tags
  }
}

module regionalBackends './foundry.bicep' = [
  for backend in routingBackends: {
    name: 'routing-backend-${backend.name}'
    params: {
      accountName: 'ai-lb-${backend.name}-${uniqueName}'
      location: backend.location
      gatewayName: gateway.name
      gatewayPrincipalId: gateway.identity.principalId
      providerName: 'lb-${backend.name}'
      modelName: routingModelName
      modelVersion: routingModelVersion
      capacity: routingModelCapacity
      tags: tags
    }
  }
]

#disable-next-line BCP081
resource chatProvider 'Microsoft.ApiManagement/aigateways/workspaces/modelProviders@2026-11-01' existing = {
  parent: defaultWorkspace
  name: 'chat-foundry'
}

#disable-next-line BCP081
resource chatModel 'Microsoft.ApiManagement/aigateways/workspaces/modelProviders/models@2026-11-01' = {
  parent: chatProvider
  name: 'chat-mini'
  properties: {
    displayName: chatModelName
    deployment: {
      resourceId: chatBackend.outputs.deploymentId
      modelName: chatModelName
      modelVersion: chatModelVersion
    }
    supportedEndpoints: [
      '/openai/v1/chat/completions'
    ]
  }
}

#disable-next-line BCP081
resource primaryProvider 'Microsoft.ApiManagement/aigateways/workspaces/modelProviders@2026-11-01' existing = {
  parent: defaultWorkspace
  name: 'lb-frc'
}

#disable-next-line BCP081
resource secondaryProviders 'Microsoft.ApiManagement/aigateways/workspaces/modelProviders@2026-11-01' existing = [
  for backend in secondaryBackends: {
    parent: defaultWorkspace
    name: 'lb-${backend.name}'
  }
]

#disable-next-line BCP081
resource secondaryModels 'Microsoft.ApiManagement/aigateways/workspaces/modelProviders/models@2026-11-01' = [
  for (backend, i) in secondaryBackends: {
    parent: secondaryProviders[i]
    name: '${backend.name}-chat'
    properties: {
      displayName: '${backend.location} ${routingModelName}'
      deployment: {
        resourceId: regionalBackends[i + 1].outputs.deploymentId
        modelName: routingModelName
        modelVersion: routingModelVersion
      }
      supportedEndpoints: [
        '/openai/v1/chat/completions'
      ]
    }
  }
]

#disable-next-line BCP081
resource primaryModel 'Microsoft.ApiManagement/aigateways/workspaces/modelProviders/models@2026-11-01' = {
  parent: primaryProvider
  name: 'frc-chat'
  properties: {
    displayName: 'francecentral ${routingModelName}'
    deployment: {
      resourceId: regionalBackends[0].outputs.deploymentId
      modelName: routingModelName
      modelVersion: routingModelVersion
    }
    supportedEndpoints: [
      '/openai/v1/chat/completions'
    ]
  }
}

#disable-next-line BCP081
resource loadBalancingAlias 'Microsoft.ApiManagement/aigateways/workspaces/aliases@2026-11-01' = {
  parent: defaultWorkspace
  name: 'load-balancing'
  properties: {
    description: 'Prefer France Central, with equally weighted UK South and Sweden Central secondary models.'
    selectionOrder: [
      'priority'
    ]
    maxRetryAttempts: 2
    failures: [
      {
        when: '@cel(response == null || response.status_code in [408, 429, 500, 502, 503, 504])'
        retryAttempts: 0
        excludeFor: 'PT1M'
      }
    ]
    backendModels: [
      {
        resourceId: primaryModel.id
        priority: routingBackends[0].priority
        weight: routingBackends[0].weight
      }
      {
        resourceId: secondaryModels[0].id
        priority: routingBackends[1].priority
        weight: routingBackends[1].weight
      }
      {
        resourceId: secondaryModels[1].id
        priority: routingBackends[2].priority
        weight: routingBackends[2].weight
      }
    ]
  }
}

#disable-next-line BCP081
resource tokenLimitAlias 'Microsoft.ApiManagement/aigateways/workspaces/aliases@2026-11-01' = {
  parent: defaultWorkspace
  name: 'token-rate-limiting'
  properties: {
    description: 'Native tokenLimit policy: ${tokensPerMinute} tokens per minute for each runtime identity.'
    backendModels: [
      {
        resourceId: chatModel.id
        priority: 0
        weight: 100
      }
    ]
    policies: [
      {
        type: 'tokenLimit'
        scope: 'resource'
        count: tokensPerMinute
        period: 'minute'
        counterKey: [
          'identity'
        ]
      }
    ]
  }
}

#disable-next-line BCP081
resource tokenMetricsAlias 'Microsoft.ApiManagement/aigateways/workspaces/aliases@2026-11-01' = {
  parent: defaultWorkspace
  name: 'token-metrics-emitting'
  properties: {
    description: 'No metric policy: the gateway emits token usage and cost telemetry natively.'
    backendModels: [
      {
        resourceId: chatModel.id
        priority: 0
        weight: 100
      }
    ]
  }
}

#disable-next-line BCP081
resource runtimeKeys 'Microsoft.ApiManagement/aigateways/apiKeys@2026-11-01' = [
  for keyName in keyNames: {
    parent: gateway
    name: keyName
    properties: {
      displayName: keyName
      state: 'active'
    }
  }
]

resource workspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: 'law-${uniqueName}'
  location: location
  tags: tags
  properties: {
    sku: {
      name: 'PerGB2018'
    }
    retentionInDays: 30
    features: {
      enableLogAccessUsingOnlyResourcePermissions: true
    }
  }
}

resource appInsights 'Microsoft.Insights/components@2020-02-02' = {
  name: 'insights-${uniqueName}'
  location: location
  kind: 'web'
  tags: tags
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: workspace.id
    // Azure provisions the OTLP endpoints and managed DCR asynchronously.
    #disable-next-line BCP037
    AzureMonitorWorkspaceIngestionMode: 'Enabled'
  }
}

output lab object = {
  environmentName: environmentName
  uniqueName: uniqueName
  location: location
  subscriptionId: subscription().subscriptionId
  resourceGroupName: resourceGroup().name
  gateway: {
    id: gateway.id
    name: gateway.name
    principalId: gateway.identity.principalId
    url: 'https://${gateway.properties.frontend.defaultHostname}'
    modelBaseUrl: 'https://${gateway.properties.frontend.defaultHostname}/default/models/openai/v1'
  }
  monitoring: {
    applicationInsightsId: appInsights.id
    applicationInsightsName: appInsights.name
    logAnalyticsWorkspaceId: workspace.id
    logAnalyticsCustomerId: workspace.properties.customerId
  }
  loadBalancing: {
    alias: last(split(loadBalancingAlias.name, '/'))
    apiKeyId: runtimeKeys[0].id
  }
  tokenRateLimiting: {
    alias: last(split(tokenLimitAlias.name, '/'))
    apiKeyId: runtimeKeys[1].id
    tokensPerMinute: tokensPerMinute
  }
  tokenMetrics: {
    alias: last(split(tokenMetricsAlias.name, '/'))
    apiKeyIds: [
      runtimeKeys[2].id
      runtimeKeys[3].id
      runtimeKeys[4].id
    ]
  }
}
