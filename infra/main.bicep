targetScope = 'subscription'

@description('Azure Developer CLI environment name.')
@minLength(1)
@maxLength(64)
param environmentName string

@description('Globally unique suffix of 3-12 lowercase letters or digits.')
@minLength(3)
@maxLength(12)
param uniqueName string = take(uniqueString(subscription().subscriptionId, environmentName, location), 8)

@description('Region for the AI Gateway, the shared chat model, and monitoring. AI Gateway and the chat model must be available there.')
@metadata({ azd: { type: 'location' } })
param location string = 'swedencentral'

@description('Model shared by the token limit and token telemetry labs.')
param chatModelName string = 'gpt-5.4-nano'

param chatModelVersion string = '2026-03-17'

@minValue(1)
param chatModelCapacity int = 20

@description('Model deployed in France Central, UK South, and Sweden Central for routing.')
param routingModelName string = 'gpt-5.4'

param routingModelVersion string = '2026-03-05'

@minValue(1)
param routingModelCapacity int = 1

@description('Per-runtime-identity token allowance on the token-rate-limiting alias.')
@minValue(1)
param tokensPerMinute int = 500

var tags = {
  'azd-env-name': environmentName
  project: 'ai-gateway-labs'
  'lab-id': uniqueName
  'managed-by': 'bicep'
}

resource labResourceGroup 'Microsoft.Resources/resourceGroups@2025-04-01' = {
  name: 'poc-ai-gateway-${uniqueName}'
  location: location
  tags: tags
}

module lab './lab.bicep' = {
  name: 'ai-gateway-lab-${uniqueName}'
  scope: labResourceGroup
  params: {
    environmentName: environmentName
    uniqueName: uniqueName
    location: location
    chatModelName: chatModelName
    chatModelVersion: chatModelVersion
    chatModelCapacity: chatModelCapacity
    routingModelName: routingModelName
    routingModelVersion: routingModelVersion
    routingModelCapacity: routingModelCapacity
    tokensPerMinute: tokensPerMinute
    tags: tags
  }
}

output AZURE_RESOURCE_GROUP string = labResourceGroup.name
output AZURE_SUBSCRIPTION_ID string = subscription().subscriptionId
output AZURE_TENANT_ID string = tenant().tenantId
output AI_GATEWAY_CONFIG string = string(lab.outputs.lab)
