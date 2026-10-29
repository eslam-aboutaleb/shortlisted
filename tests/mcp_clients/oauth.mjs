import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";
import { auth } from "@modelcontextprotocol/sdk/client/auth.js";

const serverUrl = process.argv[2];
const issuer = process.argv[3];
let tokens, verifier, callback, clientInfo = { client_id: "typescript-fixture", issuer };
const state = randomUUID();
const provider = {
    redirectUrl: "http://127.0.0.1:9/callback",
    clientMetadata: {
        redirect_uris: ["http://127.0.0.1:9/callback"],
        token_endpoint_auth_method: "none",
        grant_types: ["authorization_code"],
        response_types: ["code"],
        scope: "jobs:read",
    },
    state: () => state,
    clientInformation: () => clientInfo,
    saveClientInformation: (value) => { clientInfo = value; },
    tokens: () => tokens,
    saveTokens: (value) => { tokens = value; },
    saveCodeVerifier: (value) => { verifier = value; },
    codeVerifier: () => verifier,
    redirectToAuthorization: async (url) => {
        // A deterministic fixture user consents at the local test issuer.
        const response = await fetch(url, { redirect: "manual" });
        assert.equal(response.status, 302);
        callback = new URL(response.headers.get("location"));
        assert.equal(callback.searchParams.get("state"), state);
    },
};
assert.equal(await auth(provider, { serverUrl }), "REDIRECT");
assert.equal(await auth(provider, { serverUrl, authorizationCode: callback.searchParams.get("code") }), "AUTHORIZED");
const client = new Client({ name: "typescript-oidc-contract", version: "1.0.0" });
try {
    await client.connect(new StreamableHTTPClientTransport(new URL(serverUrl), { authProvider: provider }));
    const result = await client.callTool({ name: "list_jobs", arguments: {} });
    assert.equal(result.structuredContent.status, "succeeded");
    process.stdout.write(JSON.stringify({ status: result.structuredContent.status, oauth: "authorization_code_pkce" }) + "\n");
} finally {
    await client.close();
}
