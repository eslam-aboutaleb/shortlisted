import assert from "node:assert/strict";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";

const transport = new StdioClientTransport({
    command: process.argv[2],
    args: ["-m", "app.interfaces.mcp"],
    cwd: process.argv[3],
    env: process.env,
    stderr: "pipe",
});
let protocol;
transport.setProtocolVersion = (version) => {
    protocol = version;
};
const jobId = process.env.MCP_SMOKE_JOB_ID || "job-1";
const client = new Client({
    name: "independent-typescript-contract",
    version: "1.0.0",
});
try {
    await client.connect(transport);
    const tools = await client.listTools();
    assert.deepEqual(tools.tools.map((tool) => tool.name).sort(), [
        "get_apply_route",
        "get_capabilities",
        "get_fit_task",
        "get_job",
        "get_user_decisions",
        "list_jobs",
    ]);
    assert.equal(client.getServerVersion().name, "shortlisted");
    const jobs = await client.callTool({ name: "list_jobs", arguments: {} });
    assert.equal(jobs.isError, false);
    assert.equal(jobs.structuredContent.status, "succeeded");
    assert.equal(jobs.structuredContent.data.jobs[0].id, jobId);
    const job = await client.callTool({
        name: "get_job",
        arguments: { job_id: jobId },
    });
    assert.equal(job.structuredContent.data.job.id, jobId);
    if (process.env.MCP_FOREIGN_JOB_ID) {
        const foreign = await client.callTool({
            name: "get_job",
            arguments: { job_id: process.env.MCP_FOREIGN_JOB_ID },
        });
        assert.equal(foreign.isError, true);
        assert.equal(foreign.structuredContent.error.code, "not_found");
    }
    const malformed = await client.callTool({
        name: "list_jobs",
        arguments: { limit: 1000 },
    });
    assert.equal(malformed.isError, true);
    assert.equal(malformed.structuredContent.error.code, "invalid_arguments");
    const denied = await client.callTool({
        name: "submit_application",
        arguments: {},
    });
    assert.equal(denied.isError, true);
    assert.equal(denied.structuredContent.error.code, "not_found");
    assert.equal(protocol, "2025-11-25");
    process.stdout.write(
        JSON.stringify({
            client: "@modelcontextprotocol/sdk",
            version: "1.32.2",
            protocol,
            passed: true,
        }) + "\n",
    );
} finally {
    await client.close();
}
