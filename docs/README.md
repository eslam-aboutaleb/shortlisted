# Documentation

The [root README](../README.md) is the user guide: install it, run it, connect
your agent, and use the dashboard. This folder is the reference material behind
it — what the system is made of, how to configure and run it, what each feature
guarantees, and the contracts an MCP client or an API consumer codes against.

## Where to look

| You want to | Read |
| --- | --- |
| Install, run, connect Claude Code or Codex, use the dashboard | [README](../README.md) |
| Understand how the pieces fit and why they are split that way | [architecture.md](architecture.md) |
| Set an environment variable, a key, or a port | [configuration.md](configuration.md) |
| Work on the code: toolchain, commands, layout, test gates | [development.md](development.md) |
| Check what a feature does and what it refuses to do | [features.md](features.md) |
| Know what stays on your machine and what leaves it | [privacy.md](privacy.md) |
| Connect an MCP client, or roll the connection back | [mcp/integrations.md](mcp/integrations.md) |
| See the tested SDK and transport matrix | [mcp/contracts.md](mcp/contracts.md) |
| Know what a host agent must provide | [mcp/host-requirements.md](mcp/host-requirements.md) |
| Build against the HTTP API | [api/contracts.md](api/contracts.md) |

## How the documents relate

```mermaid
flowchart TD
    README["README — user guide"]
    README --> ARCH["architecture.md<br/>components and flows"]
    README --> CONF["configuration.md<br/>env, keys, ports"]
    README --> FEAT["features.md<br/>what each feature guarantees"]
    ARCH --> DEV["development.md<br/>toolchain, commands, gates"]
    ARCH --> MCP["mcp/<br/>client setup, contracts, host requirements"]
    ARCH --> API["api/<br/>HTTP contracts, route inventory"]
    FEAT --> PRIV["privacy.md<br/>data, egress, compliance"]
    CONF --> PRIV
```

Diagrams in this folder are Mermaid, so GitHub renders them in place and they
stay reviewable as text in a diff.
