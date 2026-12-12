# Azure deployment (Phase 6)

`infra/azure/main.bicep` provisions the whole stack in one resource group:
Azure Container Registry, Key Vault, PostgreSQL Flexible Server (16),
Container Apps environment + four apps (api, agent, web, neo4j), Log
Analytics, and a storage account whose Azure Files shares hold uploaded
blobs (`/data/blobs`) and Neo4j data.

## Region — Sydney by default

Every resource deploys to **Australia East (`australiaeast`, Sydney)**:
`main.bicepparam` sets `param location = 'australiaeast'`, and `main.bicep`'s
`location` parameter defaults to the resource group location, so a group
created in Sydney keeps everything in Sydney. The AWS equivalent, if the
stack is ever ported, is `ap-southeast-2`. Data residency, PII redaction,
and SSO integration points are documented in
`docs/engineering/AU_HOSTING.md`.

## Bootstrap (once, by a human — nothing here runs itself)

```bash
az group create --name auditmind-dev-rg --location australiaeast

# Secret VALUES — set out of band, never in a file. Generate them first
# (e.g. `openssl rand -base64 32`); the vault is created empty by Bicep.
az keyvault secret set --vault-name auditmind-dev-kv --name database-app-password --value '<generated>'
az keyvault secret set --vault-name auditmind-dev-kv --name neo4j-password --value '<generated>'
az keyvault secret set --vault-name auditmind-dev-kv --name neo4j-auth --value 'neo4j/<same neo4j password>'

# GitHub repo secrets (Settings → Secrets → Actions):
#   AZURE_CREDENTIALS          service-principal JSON (Contributor on the resource group)
#   AZURE_RESOURCE_GROUP       auditmind-dev-rg
#   POSTGRES_ADMIN_PASSWORD    the Postgres admin password for first deploy
```

The CD workflow (`.github/workflows/cd.yml`) then builds and pushes all
three app images to ACR on every push to `main` and runs
`az deployment group create` with `main.bicepparam`, passing
`imageTag=<commit SHA>`. Until those repo secrets exist the workflow fails
at Azure login with a clear error — CD is dormant, not silently skipped.

The `api` and `agent` apps also need **AcrPull** on the registry for their
system-assigned managed identities; the CD workflow grants it after the
first deploy (the identity's principalId only exists once the app does),
and it is a no-op on later runs.

## What is NOT verified here

No Azure subscription exists in this environment, so `az deployment group
create` has never run against this template and `az bicep build` has not
been run either (no `az` CLI here). The first real deploy is expected to
surface small corrections; the most likely one is the Neo4j Bolt URI
between Container Apps — it is a `neo4jBoltUri` parameter for exactly that
reason. Treat the first deploy as a validation run, not a proven release.

## Known limitations (documented, not hidden)

- **Postgres firewall**: the template allows Azure services (0.0.0.0
  rule). Replace with VNet integration / a private endpoint before this
  holds production data.
- **Blobs on Azure Files**: the api's blob adapter is a local-filesystem
  stand-in, so the deployment mounts an Azure Files share at the same
  `/data/blobs` path instead of a native Azure Blob adapter. That adapter
  is a follow-up; the mount keeps the code unchanged.
- **Neo4j**: Azure has no managed Neo4j service — it runs as a Container
  App on the same pinned `neo4j:5-community` image docker-compose uses,
  single replica, data on an Azure Files share. That is a dev-scale
  topology, not a highly available one.
- **Migrations**: the images ship the alembic files (`docker run <image>
  alembic upgrade head`); the CD workflow does not run migrations
  automatically — run them once per deploy against the Flexible Server
  (the `migrate` pattern in docker-compose is the local equivalent).
- **Observability**: no collector Container App exists in this template,
  so the api/agent containers do not set an OTel endpoint in Azure — the
  setting defaults to `localhost:4317` and exporters fail soft (batch/retry
  in the background, requests unaffected). Add a collector app or point
  the endpoint at Azure Monitor before relying on traces in Azure.
