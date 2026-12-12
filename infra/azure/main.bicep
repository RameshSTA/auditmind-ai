// AuditMind AI — Azure infrastructure (Phase 6).
//
// One resource group, four services: apps/api (FastAPI), services/agent-
// orchestrator (FastAPI), apps/web (Next.js BFF), Neo4j (graph store), on
// Azure Container Apps, with Azure Database for PostgreSQL Flexible Server,
// Azure Container Registry, and Azure Key Vault.
//
// What this file deliberately does NOT do:
// - It does not create secret *values*. The Key Vault is created empty;
//   the bootstrap steps in infra/azure/README.md set `database-app-password`
//   and `neo4j-password` (and the Postgres admin password) out of band.
//   A secret value in a repo — even a Bicep file — is a leak, not IaC.
// - It does not claim a verified deployment. There is no Azure subscription
//   in this environment, so `az deployment group create` has never run
//   against this file; the CD workflow (.github/workflows/cd.yml) runs it
//   on push to main once the repo secrets exist. The one piece most likely
//   to need correction after the first real deploy is the Neo4j Bolt URI
//   between Container Apps (see the `neo4jBoltUri` parameter note below).
// - Postgres allows Azure services through its firewall by default here
//   (the 0.0.0.0 rule). A production deployment should replace that with a
//   private endpoint / VNet integration; the rule is a documented starting
//   point, not a hardened posture.

targetScope = 'resourceGroup'

@description('Deployment location. Defaults to the resource group location.')
param location string = resourceGroup().location

@description('Environment name: dev | staging | prod. Drives naming and the AUDITMIND_ENVIRONMENT / AGENT_ENVIRONMENT values.')
@allowed(['dev', 'staging', 'prod'])
param environment string = 'dev'

@description('Image tag deployed for all three app images (the CD workflow passes the commit SHA).')
param imageTag string = 'latest'

@description('Postgres administrator login (NOT the least-privilege auditmind_app role — the app role is created by the migrations with the Key Vault password).')
param postgresAdminUser string = 'auditmind_admin'

@description('Postgres administrator password. Passed by the CD workflow from a GitHub secret; never committed.')
@secure()
param postgresAdminPassword string

@description('Bolt URI apps/api uses to reach Neo4j. Container Apps internal DNS is the one piece of this template that has not been verified against a live environment — if the first deploy cannot reach Neo4j, this parameter is where the correction goes (the api container reads it as AUDITMIND_NEO4J_URI).')
param neo4jBoltUri string = 'bolt://neo4j:7687'

@description('Base URL the agent service uses to reach apps/api inside the Container Apps environment.')
param coreApiBaseUrl string = 'http://api:8000'

@description('Azure Cache for Redis SKU. Basic C0 is enough for dev (no replica, no SLA); anything real uses Standard so a node failure does not drop the shared rate-limit counters.')
@allowed(['Basic', 'Standard'])
param redisSku string = 'Basic'

var prefix = 'auditmind-${environment}'
var acrName = replace('${prefix}acr', '-', '')
var keyVaultName = replace('${prefix}-kv', '-', '')
var postgresServerName = '${prefix}-pg'
var containerAppsEnvName = '${prefix}-env'
var logAnalyticsName = '${prefix}-logs'
var storageAccountName = replace('${prefix}store', '-', '')
var redisName = '${prefix}-redis'
var keyVaultSecretsUserRoleId = '4633458b-17de-408a-b874-0445c86b69e6' // Key Vault Secrets User

// --- Observability -------------------------------------------------------

resource logAnalytics 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: logAnalyticsName
  location: location
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
  }
}

// --- Container Registry --------------------------------------------------

resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: acrName
  location: location
  sku: { name: 'Basic' }
  properties: { adminUserEnabled: false }
}

// --- Key Vault -----------------------------------------------------------
// RBAC authorization (no access policies): the Container Apps' system-assigned
// managed identities get the Secrets User role below. Created empty — secret
// values are set out of band (see infra/azure/README.md).

resource keyVault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: keyVaultName
  location: location
  properties: {
    tenantId: subscription().tenantId
    sku: { name: 'standard', family: 'A' }
    enableRbacAuthorization: true
    enabledForTemplateDeployment: false
  }
}

// --- Storage (Azure Files) -----------------------------------------------
// Two file shares, not Azure Blob: the api's blob adapter is a local-
// filesystem stand-in (ingestion/infrastructure/local_blob_storage.py) and
// mounts the same path (/data/blobs) here, so no code change is needed to
// run in Azure. A native Azure Blob adapter is a follow-up, not a silent
// substitution — see infra/azure/README.md.

resource storageAccount 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: storageAccountName
  location: location
  sku: { name: 'Standard_LRS' }
  kind: 'StorageV2'
  properties: { minimumTlsVersion: 'TLS1_2' }
}

resource fileService 'Microsoft.Storage/storageAccounts/fileServices@2023-05-01' = {
  parent: storageAccount
  name: 'default'
}

resource blobsShare 'Microsoft.Storage/storageAccounts/fileServices/shares@2023-05-01' = {
  parent: fileService
  name: 'blobs'
  properties: { shareQuota: 10 }
}

resource neo4jShare 'Microsoft.Storage/storageAccounts/fileServices/shares@2023-05-01' = {
  parent: fileService
  name: 'neo4j-data'
  properties: { shareQuota: 10 }
}

// --- PostgreSQL Flexible Server ------------------------------------------

resource postgres 'Microsoft.DBforPostgreSQL/flexibleServers@2023-12-01' = {
  name: postgresServerName
  location: location
  sku: { name: 'Standard_B1ms', tier: 'Burstable' }
  properties: {
    version: '16'
    administratorLogin: postgresAdminUser
    administratorLoginPassword: postgresAdminPassword
    storage: { storageSizeGB: 32 }
    backup: { backupRetentionDays: 7, geoRedundantBackup: 'Disabled' }
  }
}

resource postgresDb 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2023-12-01' = {
  parent: postgres
  name: 'auditmind'
}

resource postgresFirewall 'Microsoft.DBforPostgreSQL/flexibleServers/firewallRules@2023-12-01' = {
  parent: postgres
  name: 'allow-azure-services'
  properties: {
    // 0.0.0.0 is the "allow Azure services" rule. Replace with VNet /
    // private-endpoint access before this holds production data.
    startIpAddress: '0.0.0.0'
    endIpAddress: '0.0.0.0'
  }
}

// --- Container Apps environment ------------------------------------------

// --- Redis (shared rate limiting) -----------------------------------------
// One shared counter store so the per-user / per-IP limits hold across replicas. TLS only
// (port 6380). The connection strings go straight into Key Vault; the apps read them as secrets
// and never see the access key in the template output. Both services fail soft to an in-memory
// limiter if Redis is unreachable, so an outage weakens limits instead of taking the API down.
// Not verified against a live deployment: check the first deploy with `az deployment group what-if`.

resource redis 'Microsoft.Cache/redis@2023-08-01' = {
  name: redisName
  location: location
  properties: {
    sku: { name: redisSku, family: 'C', capacity: 0 }
    enableNonSslPort: false
    minimumTlsVersion: '1.2'
    publicNetworkAccess: 'Enabled'
  }
}

resource redisUrlApiSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: keyVault
  name: 'redis-url-api'
  properties: {
    value: 'rediss://:${redis.listKeys().primaryKey}@${redis.properties.hostName}:6380/0'
  }
}

resource redisUrlAgentSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: keyVault
  name: 'redis-url-agent'
  properties: {
    value: 'rediss://:${redis.listKeys().primaryKey}@${redis.properties.hostName}:6380/1'
  }
}

resource containerAppsEnv 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: containerAppsEnvName
  location: location
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logAnalytics.properties.customerId
        sharedKey: logAnalytics.listKeys().primarySharedKey
      }
    }
  }
}

// Azure File shares are registered on the *environment* (not on the app):
// a Container App volume's `storageName` refers to one of these names.
resource blobsStorage 'Microsoft.App/managedEnvironments/storages@2024-03-01' = {
  parent: containerAppsEnv
  name: 'blobs'
  properties: {
    azureFile: {
      accountName: storageAccount.name
      accountKey: storageAccount.listKeys().keys[0].value
      shareName: 'blobs'
      accessMode: 'ReadWrite'
    }
  }
}

resource neo4jDataStorage 'Microsoft.App/managedEnvironments/storages@2024-03-01' = {
  parent: containerAppsEnv
  name: 'neo4j-data'
  properties: {
    azureFile: {
      accountName: storageAccount.name
      accountKey: storageAccount.listKeys().keys[0].value
      shareName: 'neo4j-data'
      accessMode: 'ReadWrite'
    }
  }
}

// --- Neo4j ---------------------------------------------------------------
// Azure has no managed Neo4j service, so the graph runs as a Container App
// on the pinned 5-community image (the same image docker-compose uses),
// with its data on an Azure Files share. Bolt (7687) is the primary port;
// the HTTP browser (7474) is exposed as an additional TCP port for
// debugging. Ingress is internal only — only the api container reaches it.

resource neo4jApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'neo4j'
  location: location
  identity: { type: 'SystemAssigned' }
  properties: {
    managedEnvironmentId: containerAppsEnv.id
    configuration: {
      ingress: {
        external: false
        targetPort: 7687
        transport: 'tcp'
        additionalPortMappings: [
          { external: false, targetPort: 7474 }
        ]
      }
      secrets: [
        {
          // Full `neo4j/<password>` value (NEO4J_AUTH takes user/password
          // as one string; a Container Apps secretRef cannot be composed
          // with a prefix). Set by bootstrap with the same password as the
          // `neo4j-password` secret the api reads.
          name: 'neo4j-auth'
          keyVaultUrl: '${keyVault.properties.vaultUri}secrets/neo4j-auth'
          identity: 'system'
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'neo4j'
          image: 'neo4j:5-community'
          env: [
            { name: 'NEO4J_AUTH', secretRef: 'neo4j-auth' }
          ]
          volumeMounts: [
            { volumeName: 'neo4j-data', mountPath: '/data' }
          ]
          resources: { cpu: json('0.5'), memory: '1Gi' }
        }
      ]
      volumes: [
        {
          name: 'neo4j-data'
          storageType: 'AzureFile'
          storageName: 'neo4j-data'
        }
      ]
      scale: { minReplicas: 1, maxReplicas: 1 }
    }
  }
}

// --- apps/api ------------------------------------------------------------

resource apiApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'api'
  location: location
  dependsOn: [redisUrlApiSecret]
  identity: { type: 'SystemAssigned' }
  properties: {
    managedEnvironmentId: containerAppsEnv.id
    configuration: {
      ingress: { external: true, targetPort: 8000, transport: 'http' }
      registries: [
        { server: acr.properties.loginServer, identity: 'system' }
      ]
      secrets: [
        {
          name: 'database-app-password'
          keyVaultUrl: '${keyVault.properties.vaultUri}secrets/database-app-password'
          identity: 'system'
        }
        {
          name: 'neo4j-password'
          keyVaultUrl: '${keyVault.properties.vaultUri}secrets/neo4j-password'
          identity: 'system'
        }
        {
          name: 'redis-url'
          keyVaultUrl: '${keyVault.properties.vaultUri}secrets/redis-url-api'
          identity: 'system'
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'api'
          image: '${acr.properties.loginServer}/auditmind-api:${imageTag}'
          env: [
            { name: 'AUDITMIND_ENVIRONMENT', value: environment }
            { name: 'AUDITMIND_DATABASE_HOST', value: postgres.properties.fullyQualifiedDomainName }
            { name: 'AUDITMIND_DATABASE_NAME', value: 'auditmind' }
            { name: 'AUDITMIND_DATABASE_APP_USER', value: 'auditmind_app' }
            { name: 'AUDITMIND_DATABASE_APP_PASSWORD', secretRef: 'database-app-password' }
            { name: 'AUDITMIND_NEO4J_URI', value: neo4jBoltUri }
            { name: 'AUDITMIND_NEO4J_USER', value: 'neo4j' }
            { name: 'AUDITMIND_NEO4J_PASSWORD', secretRef: 'neo4j-password' }
            { name: 'AUDITMIND_AZURE_KEY_VAULT_URL', value: keyVault.properties.vaultUri }
            { name: 'AUDITMIND_BLOB_STORAGE_ROOT', value: '/data/blobs' }
            { name: 'AUDITMIND_RATE_LIMIT_BACKEND', value: 'redis' }
            { name: 'AUDITMIND_REDIS_URL', secretRef: 'redis-url' }
            { name: 'AUDITMIND_IDEMPOTENCY_BACKEND', value: 'postgres' }
            // No AUDITMIND_OTEL_EXPORTER_ENDPOINT here on purpose: there is
            // no collector Container App in this template yet (see README).
            // The setting defaults to localhost:4317 and exporters fail soft.
          ]
          volumeMounts: [
            { volumeName: 'blobs', mountPath: '/data/blobs' }
          ]
          resources: { cpu: json('0.5'), memory: '1Gi' }
        }
      ]
      volumes: [
        {
          name: 'blobs'
          storageType: 'AzureFile'
          storageName: 'blobs'
        }
      ]
      scale: { minReplicas: 1, maxReplicas: 3 }
    }
  }
}

// --- agent-orchestrator --------------------------------------------------
// Internal only: the browser never talks to this service; apps/api's BFF
// routes and the agent's own API client call it server-side.

resource agentApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'agent'
  location: location
  dependsOn: [redisUrlAgentSecret]
  identity: { type: 'SystemAssigned' }
  properties: {
    managedEnvironmentId: containerAppsEnv.id
    configuration: {
      ingress: { external: false, targetPort: 8000, transport: 'http' }
      registries: [
        { server: acr.properties.loginServer, identity: 'system' }
      ]
      secrets: [
        {
          name: 'database-app-password'
          keyVaultUrl: '${keyVault.properties.vaultUri}secrets/database-app-password'
          identity: 'system'
        }
        {
          name: 'redis-url'
          keyVaultUrl: '${keyVault.properties.vaultUri}secrets/redis-url-agent'
          identity: 'system'
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'agent'
          image: '${acr.properties.loginServer}/auditmind-agent-orchestrator:${imageTag}'
          env: [
            { name: 'AGENT_ENVIRONMENT', value: environment }
            { name: 'AGENT_DATABASE_HOST', value: postgres.properties.fullyQualifiedDomainName }
            { name: 'AGENT_DATABASE_NAME', value: 'auditmind' }
            { name: 'AGENT_DATABASE_APP_USER', value: 'auditmind_app' }
            { name: 'AGENT_DATABASE_APP_PASSWORD', secretRef: 'database-app-password' }
            { name: 'AGENT_AZURE_KEY_VAULT_URL', value: keyVault.properties.vaultUri }
            { name: 'AGENT_CORE_API_BASE_URL', value: coreApiBaseUrl }
            { name: 'AGENT_RATE_LIMIT_BACKEND', value: 'redis' }
            { name: 'AGENT_REDIS_URL', secretRef: 'redis-url' }
          ]
          resources: { cpu: json('0.5'), memory: '1Gi' }
        }
      ]
      scale: { minReplicas: 1, maxReplicas: 2 }
    }
  }
}

// --- apps/web (BFF) ------------------------------------------------------

resource webApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'web'
  location: location
  properties: {
    managedEnvironmentId: containerAppsEnv.id
    configuration: {
      ingress: { external: true, targetPort: 3000, transport: 'http' }
      registries: [
        { server: acr.properties.loginServer, identity: 'system' }
      ]
    }
    template: {
      containers: [
        {
          name: 'web'
          image: '${acr.properties.loginServer}/auditmind-web:${imageTag}'
          env: [
            { name: 'AUDITMIND_API_BASE_URL', value: 'http://api:8000' }
            { name: 'NODE_ENV', value: 'production' }
          ]
          resources: { cpu: json('0.5'), memory: '1Gi' }
        }
      ]
      scale: { minReplicas: 1, maxReplicas: 3 }
    }
  }
}

// --- Key Vault access ----------------------------------------------------
// Each app's system-assigned identity may read secrets. The ACR pull uses
// the same managed identity (registries.identity 'system' + AcrPull is
// granted by the CD workflow's service principal at deploy time — see
// infra/azure/README.md — because a Bicep role assignment needs the
// identity's principalId, which only exists after the app is created).

resource apiKvAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(keyVault.id, apiApp.id, 'kv-secrets-user')
  scope: keyVault
  properties: {
    roleDefinitionId: subscriptionResourceId(
      'Microsoft.Authorization/roleDefinitions',
      keyVaultSecretsUserRoleId
    )
    principalId: apiApp.identity.principalId
    principalType: 'ServicePrincipal'
  }
}

resource agentKvAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(keyVault.id, agentApp.id, 'kv-secrets-user')
  scope: keyVault
  properties: {
    roleDefinitionId: subscriptionResourceId(
      'Microsoft.Authorization/roleDefinitions',
      keyVaultSecretsUserRoleId
    )
    principalId: agentApp.identity.principalId
    principalType: 'ServicePrincipal'
  }
}

resource neo4jKvAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(keyVault.id, neo4jApp.id, 'kv-secrets-user')
  scope: keyVault
  properties: {
    roleDefinitionId: subscriptionResourceId(
      'Microsoft.Authorization/roleDefinitions',
      keyVaultSecretsUserRoleId
    )
    principalId: neo4jApp.identity.principalId
    principalType: 'ServicePrincipal'
  }
}

output acrLoginServer string = acr.properties.loginServer
output keyVaultUri string = keyVault.properties.vaultUri
output apiUrl string = 'https://${apiApp.properties.configuration.ingress.fqdn}'
output webUrl string = 'https://${webApp.properties.configuration.ingress.fqdn}'
output redisHostName string = redis.properties.hostName
