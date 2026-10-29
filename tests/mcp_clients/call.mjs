import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";

const transport = new StdioClientTransport({
    command: process.argv[2],
    args: ["-m", "app.interfaces.mcp"],
    cwd: process.argv[3],
    env: process.env,
    stderr: "pipe",
});
const client = new Client({
    name: "typescript-workflow-contract",
    version: "1.0.0",
});
try {
    await client.connect(transport);
    const command = JSON.parse(process.argv[4]);
    const response = await client.callTool(command);
    process.stdout.write(JSON.stringify(response.structuredContent) + "\n");
} finally {
    await client.close();
}
