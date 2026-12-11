using './main.bicep'

param environment = 'dev'
param location = 'australiaeast' // Sydney — all resources land in Australia East; see docs/engineering/AU_HOSTING.md.
param imageTag = 'latest'
param postgresAdminPassword = '' // Set via the CD workflow from a GitHub secret; never committed.
