import assert from "node:assert/strict";
import { once } from "node:events";
import { createServer } from "node:http";
import { Readable } from "node:stream";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { BedrockAgentCoreClient } from "@aws-sdk/client-bedrock-agentcore";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";
import { createClient, createSearchServer } from "./web-search.mjs";

async function connect(t, aws) {
  const server = createSearchServer(aws);
  const client = new Client({ name: "test", version: "1.0.0" });
  const [toServer, toClient] = InMemoryTransport.createLinkedPair();
  t.after(async () => { await client.close(); await server.close(); });
  await server.connect(toClient);
  await client.connect(toServer);
  return client;
}

async function search(client, query) {
  return client.callTool({ name: "web_search", arguments: { query } });
}

test("initialize and list tools over real stdio without working AWS credentials", { timeout: 10000 }, async (t) => {
  const client = new Client({ name: "test-stdio", version: "1.0.0" });
  const transport = new StdioClientTransport({
    command: process.execPath,
    args: [fileURLToPath(new URL("./web-search.mjs", import.meta.url)), "--region", "us-east-1"],
    env: {
      AWS_CONFIG_FILE: "/dev/null", AWS_SHARED_CREDENTIALS_FILE: "/dev/null",
      AWS_EC2_METADATA_SERVICE_ENDPOINT: "http://127.0.0.1:1",
    },
    stderr: "pipe",
  });
  let stderr = "";
  transport.stderr.on("data", (message) => { stderr += message.toString(); });
  t.after(() => client.close());
  await client.connect(transport, { timeout: 6000 });
  assert.equal(client.getServerVersion().name, "agentcore-web-search");
  const { tools } = await client.listTools({}, { timeout: 3000 });
  assert.deepEqual(tools.map((tool) => tool.name), ["web_search"]);
  assert.equal(tools[0].inputSchema.properties.query.maxLength, 200);
  assert.equal(tools[0].annotations.readOnlyHint, true);
  assert.equal(tools[0].annotations.openWorldHint, true);
  assert.equal(stderr, "");
});

test("validate input before AWS and return bounded source citations", async (t) => {
  const commands = [];
  const client = await connect(t, {
    async send(command, options) {
      commands.push(command.input);
      assert.ok(options.abortSignal instanceof AbortSignal);
      return {
        $metadata: { requestId: "fixture-request" },
        results: [
          { url: "javascript:alert(1)", text: "not a citation" },
          { url: "https://fake-user:fake-password@example.com/" },
          { url: "https://example.com/a", title: "test", text: "x".repeat(1700),
            publishedAt: new Date("2026-09-30T00:00:00Z") },
          ...Array.from({ length: 6 }, (_, i) => ({ url: `https://example.net/${i}` })),
        ],
      };
    },
  });
  assert.equal((await search(client, "  ")).isError, true);
  assert.equal((await search(client, "x".repeat(201))).isError, true);
  assert.equal(commands.length, 0);
  const reply = await search(client, "  Amazon Bedrock AgentCore  ");
  assert.notEqual(reply.isError, true);
  assert.deepEqual(commands, [{
    webSearchId: "web-search.v1", searchQuery: "Amazon Bedrock AgentCore", maxResults: 5,
  }]);
  const data = JSON.parse(reply.content[0].text);
  assert.equal(data.requestId, "fixture-request");
  assert.equal(data.results.length, 5);
  assert.deepEqual(data.results[0], {
    url: "https://example.com/a", title: "test", text: "x".repeat(1500),
    publishedAt: "2026-09-30T00:00:00.000Z",
  });
});

test("map errors to safe action hints without echoing query or raw AWS details", async (t) => {
  for (const [name, hint] of [
    ["AccessDeniedException", /InvokeWebSearch/],
    ["CredentialsProviderError", /IMDSv2/],
    ["ThrottlingException", /throttled/],
    ["TimeoutError", /timed out/],
    ["AbortError", /timed out/],
    ["ValidationException", /rejected/],
    ["UnknownError", /unavailable/],
  ]) {
    await t.test(name, async (subtest) => {
      const client = await connect(subtest, {
        async send() { throw Object.assign(new Error("DO_NOT_ECHO"), { name }); },
      });
      const reply = await search(client, "DO_NOT_ECHO_QUERY");
      assert.equal(reply.isError, true);
      assert.match(reply.content[0].text, hint);
      assert.doesNotMatch(reply.content[0].text, /DO_NOT_ECHO/);
    });
  }
});

test("serialize and SigV4 sign a real SDK request without sending it to AWS", async (t) => {
  const region = "us-east-1";
  let sent;
  const aws = new BedrockAgentCoreClient({
    region,
    credentials: {
      accessKeyId: "FIXTURE_NOT_AN_AWS_KEY",
      secretAccessKey: "fixture-only",
      sessionToken: "fixture-session",
    },
    requestHandler: {
      async handle(request) {
        sent = request;
        return {
          response: {
            statusCode: 200,
            headers: { "x-amzn-requestid": "fixture-wire-id", "content-type": "application/json" },
            body: Readable.from([Buffer.from(JSON.stringify({
              results: [{ url: "https://example.org/", text: "Via SDK",
                publishedAt: "1970-01-01T00:00:00Z" }],
            }))]),
          },
        };
      },
      destroy() {},
    },
  });
  t.after(() => aws.destroy());
  const client = await connect(t, aws);
  const reply = await search(client, "public query");
  assert.equal(sent.method, "POST");
  assert.equal(sent.hostname, "bedrock-agentcore.us-east-1.amazonaws.com");
  assert.equal(sent.path, "/web-search/web-search.v1/invoke");
  const body = typeof sent.body === "string" ? sent.body : new TextDecoder().decode(sent.body);
  assert.deepEqual(JSON.parse(body), {
    searchQuery: "public query", maxResults: 5,
  });
  assert.match(sent.headers.authorization, /AWS4-HMAC-SHA256.*\/us-east-1\/bedrock-agentcore\/aws4_request/);
  assert.equal(sent.headers["x-amz-security-token"], "fixture-session");
  assert.deepEqual(JSON.parse(reply.content[0].text), {
    source: "Amazon Bedrock AgentCore Web Search",
    requestId: "fixture-wire-id",
    results: [{ url: "https://example.org/", title: "", text: "Via SDK",
      publishedAt: "1970-01-01T00:00:00.000Z" }],
  });
});

test("reject unsupported search Regions before contacting AWS", () => {
  assert.throws(() => createClient("us-west-1"), /Unsupported AgentCore Web Search Region/);
});

test("use only IMDSv2 for credentials, never the environment or IMDSv1", { timeout: 7000 }, async (t) => {
  const calls = [];
  let denyToken = false;
  const server = createServer((request, response) => {
    const path = request.url;
    const token = request.headers["x-aws-ec2-metadata-token"];
    calls.push([request.method, path, token]);
    if (path === "/latest/api/token") {
      response.statusCode = denyToken ? 403 : 200;
      response.end(denyToken ? "" : "fixture-imds-token");
    } else if (token !== "fixture-imds-token") {
      response.statusCode = 401;
      response.end();
    } else if (path === "/latest/meta-data/iam/security-credentials/") {
      response.end("fixture-role");
    } else {
      response.end(JSON.stringify({
        Code: "Success",
        AccessKeyId: "FIXTURE_ROLE_ID", SecretAccessKey: "FIXTURE_ROLE_SECRET",
        Token: "FIXTURE_ROLE_SESSION", Expiration: new Date(Date.now() + 3600000).toISOString(),
      }));
    }
  });
  t.after(() => new Promise((done) => server.close(done)));
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const env = {
    AWS_EC2_METADATA_SERVICE_ENDPOINT: `http://127.0.0.1:${server.address().port}`,
    AWS_EC2_METADATA_V1_DISABLED: "false",
    AWS_ACCESS_KEY_ID: "FIXTURE_ENV_ID",
    AWS_SECRET_ACCESS_KEY: "FIXTURE_ENV_SECRET",
    AWS_CONFIG_FILE: "/dev/null",
    AWS_SHARED_CREDENTIALS_FILE: "/dev/null",
  };
  for (const [key, value] of Object.entries(env)) {
    const original = process.env[key];
    process.env[key] = value;
    t.after(() => {
      if (original === undefined) delete process.env[key];
      else process.env[key] = original;
    });
  }
  const aws = createClient("us-east-1");
  t.after(() => aws.destroy());
  const creds = await aws.config.credentials();
  assert.equal(creds.accessKeyId, "FIXTURE_ROLE_ID");
  assert.equal(creds.sessionToken, "FIXTURE_ROLE_SESSION");
  assert.deepEqual(calls.splice(0), [
    ["PUT", "/latest/api/token", undefined],
    ["GET", "/latest/meta-data/iam/security-credentials/", "fixture-imds-token"],
    ["GET", "/latest/meta-data/iam/security-credentials/fixture-role", "fixture-imds-token"],
  ]);
  denyToken = true;
  const blocked = createClient("us-east-1");
  t.after(() => blocked.destroy());
  await assert.rejects(blocked.config.credentials(), { name: "InstanceMetadataV1FallbackError" });
  assert.deepEqual(calls, [["PUT", "/latest/api/token", undefined]]);
});
