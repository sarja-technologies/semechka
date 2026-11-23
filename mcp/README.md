# Semechka MCP Server (`semechka-mcp`)

Official Model Context Protocol (MCP) server for Semechka AI video and long-form film generation.
Supports **Local STDIO** (Linux, macOS, Windows) and **Remote Streamable HTTP over TLS**.

## Installation (Portable: Linux / macOS / Windows)

```bash
# Install into an isolated tool environment with uv (recommended):
uv tool install ./mcp

# Or install with pip into any Python >= 3.11 virtual environment:
pip install ./mcp
```

## Authentication

Mint a scoped Semechka bearer token (`smk_...`) via Semechka CLI or `POST /api/tokens`:

```bash
semechka token create --client-name "Claude Code" --preset autonomous
# Or read-only:
semechka token create --client-name "Read-Only Auditor" --preset readonly
```

Set environment variables (never hardcode secrets in shared repositories):
- `SEMECHKA_URL`: e.g. `http://<spark-host>:8787` (or `https://<spark-host>:8843`)
- `SEMECHKA_TOKEN`: `smk_<your-scoped-token>`
- `SEMECHKA_CA_BUNDLE`: optional path to custom CA certificate if using a private TLS CA

## Client Configuration Examples

### 1. Claude Code

```bash
# Local STDIO bridge (supports direct local file reference upload & local MP4 download):
claude mcp add -s user semechka \
  -e SEMECHKA_URL=http://<spark-host>:8787 \
  -e SEMECHKA_TOKEN=smk_REPLACE_ME \
  -- semechka-mcp

# Remote Streamable HTTP over TLS:
claude mcp add -s user --transport http semechka-remote https://<spark-host>:8795/mcp \
  -H "Authorization: Bearer smk_REPLACE_ME"
```

### 2. OpenAI Codex (`~/.codex/config.toml`)

```toml
[mcp_servers.semechka]
command = "semechka-mcp"
args = []

[mcp_servers.semechka.env]
SEMECHKA_URL = "http://<spark-host>:8787"
SEMECHKA_TOKEN = "smk_REPLACE_ME"
```

### 3. Hermes Agent (`~/.hermes/config.yaml`)

```yaml
mcp_servers:
  semechka:
    command: "semechka-mcp"
    args: []
    env:
      SEMECHKA_URL: "http://<spark-host>:8787"
      SEMECHKA_TOKEN: "smk_REPLACE_ME"
    timeout: 300
    connect_timeout: 30
```

### 4. Google Antigravity (`~/.gemini/config/mcp_config.json`)

```json
{
  "mcpServers": {
    "semechka": {
      "command": "semechka-mcp",
      "args": [],
      "env": {
        "SEMECHKA_URL": "http://<spark-host>:8787",
        "SEMECHKA_TOKEN": "smk_REPLACE_ME"
      }
    }
  }
}
```

### Remote Streamable HTTP Server (DGX Spark)

```bash
semechka-mcp \
  --transport streamable-http \
  --host 0.0.0.0 \
  --port 8795 \
  --semechka-url http://192.168.20.193:8787 \
  --ssl-certfile /path/to/server.crt \
  --ssl-keyfile /path/to/server.key
```

## Available MCP Tools (18)

- `semechka_list_models`
- `semechka_generate_video`
- `semechka_plan_film`
- `semechka_generate_film`
- `semechka_queue_jobs`
- `semechka_list_jobs`
- `semechka_get_job`
- `semechka_get_queue`
- `semechka_cancel_job`
- `semechka_pause_job`
- `semechka_resume_job`
- `semechka_retry_job`
- `semechka_upload_reference`
- `semechka_list_assets`
- `semechka_get_asset`
- `semechka_get_film_timeline`
- `semechka_regenerate_shot`
- `semechka_get_capabilities`

## MCP Resources

- `semechka://jobs/{job_id}`
- `semechka://films/{film_id}/manifest`
- `semechka://assets/{asset_id}`
