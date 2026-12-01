// Manual acceptance check on the workload EC2; this sends one real public query.
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";

const [region, ...rest] = process.argv.slice(2);
if (!region || rest.length) {
  console.error("Usage: node-22 /opt/cc-connect/probe-web-search.mjs <AgentCoreWebSearchRegion>");
  process.exit(2);
}
const client = new Client({ name: "cc-connect-acceptance-probe", version: "1.0.0" });
try {
  await client.connect(new StdioClientTransport({
    command: "/opt/cc-connect/bin/cc-connect-agentcore-mcp",
    args: ["--region", region],
    env: { AWS_CONFIG_FILE: "/dev/null", AWS_SHARED_CREDENTIALS_FILE: "/dev/null" },
  }), { timeout: 6000 });
  const response = await client.callTool({
    name: "web_search", arguments: { query: "Amazon EC2 Image Builder user guide" },
  }, undefined, { timeout: 16000 });
  if (response.isError) {
    console.error(response.content[0]?.text || "Search tool returned an error.");
    process.exitCode = 1;
  } else {
    const { results, requestId } = JSON.parse(response.content[0].text);
    console.log(JSON.stringify({ region, requestId, resultCount: results.length }));
    if (results.length === 0) process.exitCode = 1;
  }
} catch {
  console.error("Could not start or call the AgentCore Web Search MCP.");
  process.exitCode = 1;
} finally {
  await client.close();
}
