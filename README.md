# Introduction
This project creates an MCP Server using Code Mode for ArcGIS Pro. 
Wrangler is Cloudflare’s official command-line tool (CLI) and local runtime emulator (workerd) for building, testing, and running Cloudflare Workers.

Code Mode: The better way to use MCP
https://blog.cloudflare.com/code-mode/

A local Model Context Protocol (MCP) bridge that connects **Claude Desktop** to a live **ArcGIS Pro** session using **Cloudflare Code Mode** (`@cloudflare/codemode`) and an allowlisted **ArcPy** listener.

Instead of executing raw LLM-generated Python directly on your machine or making dozens of sequential roundtrips, Claude writes JavaScript that runs inside an isolated local V8 Worker sandbox (`workerd`) and communicates over localhost (`127.0.0.1`) with ArcGIS Pro.

---

## Architecture

```text
┌──────────────────┐   stdio    ┌───────────────────────────┐
│  Claude Desktop  │ ◄────────► │  start-claude-bridge.mjs  │
└──────────────────┘            └─────────────┬─────────────┘
                                              │ HTTP (127.0.0.1:8787)
                                              ▼
                                ┌───────────────────────────┐
                                │ Cloudflare Code Mode      │
                                │ (Local V8 Worker Sandbox) │
                                └─────────────┬─────────────┘
                                              │ TCP (127.0.0.1:5555)
                                              ▼
                                ┌───────────────────────────┐
                                │ ArcGIS Pro (.pyt Toolbox) │
                                │ Allowlisted ArcPy Engine  │
                                └───────────────────────────┘
```

### Key Benefits
- **Zero Conda Cloning Needed:** `Pro/arcgispro_mcp.py` uses only Python's standard library and `arcpy` built into ArcGIS Pro.
- **Sandboxed Execution:** Claude's multi-step logic runs inside an isolated local V8 isolate (`env.LOADER`) with no filesystem or OS access.
- **Allowlisted ArcPy Operations:** No raw `exec()` inside ArcGIS Pro; only pre-approved `arcpy.mp`, `arcpy.da.SearchCursor`, `arcpy.Describe`, and non-destructive geoprocessing tools are permitted.
- **Single-Roundtrip Workflows:** Claude batches map inspections, attribute queries, and edits into a single sandboxed script execution.

---

## Repository Structure

```text
ArcGISPro MCP - Code Mode/
├── Pro/
│   ├── ArcGISPro_MCP.pyt          # ArcGIS Pro Python Toolbox (Start / Stop Listener)
│   └── arcgispro_mcp.py           # Safe TCP listener & allowlisted ArcPy handlers
├── CodeMode/
│   ├── src/
│   │   └── index.ts               # Cloudflare Worker + MCP tool definitions
│   ├── start-claude-bridge.mjs    # Starts Wrangler & bridges (Claude Desktop)
│   ├── package.json
│   ├── tsconfig.json
│   └── wrangler.jsonc
├── .gitignore
└── README.md
```

## Requirements
- ArcGIS Pro 3.x (tested on 3.8 Patch 1 (3.8.1)). No need to clone the environment or install any libraries.
- Claude Desktop
- Node 24 (tested on 24.22.3)

# Installation
### 1. Clone the repository

```bash
git clone https://eaglegis.visualstudio.com/DefaultCollection/Eagle%20AI%20-%20Internal/_git/Eagle%20-%20ArcGISPro%20MCP
```

### 2. Install Code Mode packages

Open Powershell and go to the folder CodeMode.
```powershell
npm install
npx wrangler types
```

Confirm that Code Mode is listening on port 8787.
```powershell
npx wrangler dev --port 8787
```

### 3. Configure Claude Desktop

Open your Claude Desktop config file and add the `arcgis-pro-codemode` entry under `mcpServers`.

Open Claude Desktop → Help → Troubleshooting → Enable Developer Mode.
Open Claude Desktop → Developer → Open App Config File.

```json
{
  "mcpServers": {
    "arcgis-pro-codemode": {
      "command": "node",
      "args": [
        "C:\\path\\to\\ArcGISPro MCP - Code Mode\\CodeMode\\start-claude-bridge.mjs"
      ],
      "env": {
        "IPC_HOST": "127.0.0.1",
        "IPC_PORT": "5555"
      }
    }
  }
}
```

This is placed at the same level as "preferences". Example:

```json
{
  "mcpServers": {
    "arcgis-pro-codemode": {
      "command": "node",
      "args": [
        "C:\\path\\to\\ArcGISPro MCP - Code Mode\\CodeMode\\start-claude-bridge.mjs"
      ],
      "env": {
        "IPC_HOST": "127.0.0.1",
        "IPC_PORT": "5555"
      }
    }
  },
  "coworkUserFilesPath": "C:/Users/<YourUsername>/Claude",
  "preferences": {
    ...
  }
}
```

Replace `<YourUsername>` and the directory path with your actual values.
Replace `Python315` with your Python version, amd make sure there is a python.exe file.

### 4. Restart Claude Desktop

After updating the config, exit Claude Desktop from the Windows tray.

Open Claude Desktop (`start-claude-bridge.mjs` automatically launches the local Code Mode Worker on `127.0.0.1:8787` in the background—no manual terminal needed).
Confirm the MCP server arcgis-pro-codemode is running: File → Settings → Extensions → Manage → Extensions → Local MCP servers.

### 5. Open ArcGIS Pro

Catalog → Folders → Create Connection to the Pro folder.
Open the ArcGISPro_MCP.pyt file.
Start the MCP Listener. There is another tool to Stop MCP Listener.
Optionally, sign in to ArcGIS Enterprise to publish layers.

### 6. Use Claude Desktop to run operations in ArcGIS Pro

In Claude Desktop, using natural conversation, provide instructions to ArcGIS Pro e.g. Swap the basemap with Esri Gray imagery, add layer from directory, publish layer as a hosted feature service etc.

## Debugging
Get the logs from Claude ArcGIS Pro MCP server
```powershell
Get-Content "$env:LOCALAPPDATA\Claude\logs\mcp-server-arcgis-pro-codemode.log" -Wait
```
## Available Capabilities

| Tool | Description |
| :--- | :--- |
| `ping` | Verifies TCP connectivity to ArcGIS Pro and returns the open `.aprx` path. |
| `get_project_snapshot` | Returns `activeMap`, all maps, layers (visibility, data sources, definition queries, broken status), and layouts. |
| `manage_map` | Performs safe `arcpy.mp` actions: `set_basemap`, `add_data_from_path`, `remove_layer`, `set_layer_visibility`, `set_definition_query`, `repair_data_source`, `export_layout`, and `save_project`. |
| `query_features` | Queries feature attributes via `arcpy.da.SearchCursor` with optional `fields`, `where_clause`, and `limit` (capped at `MAX_QUERY_ROWS = 500`). |
| `describe_data` | Inspects dataset or layer schema, geometry type, spatial reference, extent, and fields via `arcpy.Describe`. |
| `run_gp_tool` | Runs ArcPy geoprocessing tools (`toolbox.ToolName`, e.g., `analysis.Buffer`), excluding tools listed in `BLOCKED_GP_TOOLS`. |

## Configuration & Security

- **Host & Port (`Pro/ArcGISPro_MCP.pyt`):** Configured via `DEFAULT_HOST` (`127.0.0.1`) and `DEFAULT_PORT` (`5555`), or overridden via `IPC_HOST` and `IPC_PORT` environment variables.
- **Destructive Tool Guard (`Pro/arcgispro_mcp.py`):** `ENABLE_BLOCKED_GP_TOOLS = True` prevents accidental deletion (`management.Delete`, `management.DeleteFeatures`, `management.DeleteRows`, `management.TruncateTable`).
- **Row Cap (`Pro/arcgispro_mcp.py`):** `MAX_QUERY_ROWS = 500` prevents large attribute tables from overwhelming the IPC socket.

## Troubleshooting

- **Claude cannot connect to ArcGIS Pro:** Ensure **Start MCP Listener** has been run inside an open ArcGIS Pro project and that `DEFAULT_PORT` (`5555`) matches `src/index.ts`.
- **Changes to `arcgispro_mcp.py` not taking effect:** Run **Stop MCP Listener** followed by **Start MCP Listener** in ArcGIS Pro to reload the Python module.
- **Changes to `src/index.ts` not taking effect:** Quit Claude Desktop completely from the system tray and reopen it so Wrangler restarts with the updated Worker code.