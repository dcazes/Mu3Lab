// Prints the owner's n8n key for chat (n8n's own "MCP Server API Key"), found by the email in argv.
// n8n keeps one per person, so theirs is reused: another program they connected may hold it too.
"use strict";

const N8N = "/usr/local/lib/node_modules/n8n";
process.chdir(N8N);
const load = require("node:module").createRequire(`${N8N}/package.json`);
load("reflect-metadata");
const { Container } = load("@n8n/di");
const { DbConnection, DeploymentKeyRepository, UserRepository } = load("@n8n/db");
const { JwtService } = load("@n8n/backend-services");
const { McpServerApiKeyService } = require(`${N8N}/dist/modules/mcp/mcp-api-key.service.js`);

async function main() {
  const email = String(process.argv[2] || "").trim().toLowerCase();
  if (!email) {
    throw new Error("the owner's email is missing");
  }
  await Container.get(DbConnection).init();
  await Container.get(JwtService).initialize(Container.get(DeploymentKeyRepository));
  const owner = await Container.get(UserRepository).findOne({ where: { email } });
  if (!owner) {
    throw new Error("n8n has no account for its owner; reinstall n8n to create it");
  }
  const keys = Container.get(McpServerApiKeyService);
  const key =
    (await keys.findServerApiKeyForUser(owner, { redact: false })) || (await keys.createMcpServerApiKey(owner));
  console.log("MU3LAB_OUTPUT api_key=" + key.apiKey);
}

main()
  .then(() => process.exit(0))
  .catch((error) => {
    console.log("MU3LAB_ERROR " + String((error && error.message) || error).replace(/\n/g, " "));
    process.exit(1);
  });
