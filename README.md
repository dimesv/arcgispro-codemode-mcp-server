# Introduction

This project creates an MCP Server using Code Mode for ArcGIS Pro.
Wrangler is Cloudflare’s official command-line tool (CLI) and local runtime emulator (`workerd`) for building, testing, and running Cloudflare Workers.

Code Mode:
- The better way to use MCP: https://blog.cloudflare.com/code-mode/

A local Model Context Protocol (MCP) bridge that connects **Claude Desktop** to a live **ArcGIS Pro** session using **Cloudflare Code Mode** (`@cloudflare/codemode`) and an AST-sandboxed **ArcPy** listener.

Instead of making dozens of sequential tool roundtrips, Claude writes JavaScript that runs inside an isolated local V8 Worker sandbox (`workerd`) and communicates over localhost (`127.0.0.1`) with ArcGIS Pro.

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
                                │ Sandboxed ArcPy & GIS API │
                                └───────────────────────────┘
```

### Key Benefits
- **Zero Conda Cloning Needed:** `Pro/arcgispro_mcp.py` uses only Python's standard library, `arcpy`, and the `arcgis` API already built into ArcGIS Pro.
- **Dual-Layer Sandboxed Execution:** Claude's orchestration logic runs inside an isolated local V8 isolate (`env.LOADER`) with no filesystem or OS access, while `execute_arcpy` validates Python snippets via Python's `ast` module before execution.
- **Full ArcPy & Portal Publishing Coverage:** Supports structured `arcpy.mp` actions (`zoom_to`, single/multi-layer `publish_layer` via `GIS("pro")`), attribute queries, geoprocessing tools, and live `arcpy` / `proj` inspection and execution.
- **Single-Roundtrip Workflows:** Claude batches map inspections, attribute queries, spatial analysis, and edits into a single sandboxed script execution.

---

## Repository Structure

```text
arcgispro-codemode-mcp-server/
├── Pro/
│   ├── ArcGISPro_MCP.pyt          # ArcGIS Pro Python Toolbox (Start / Stop Listener)
│   └── arcgispro_mcp.py           # TCP listener, AST sandbox, ArcPy & GIS("pro") handlers
├── codemode/
│   ├── src/
│   │   └── index.ts               # Cloudflare Worker + Code Mode MCP tool definitions
│   ├── start-claude-bridge.mjs    # Starts Wrangler & bridges stdio (Claude Desktop)
│   ├── package.json
│   ├── tsconfig.json
│   └── wrangler.jsonc
├── .gitignore
└── README.md
```

## Requirements
- ArcGIS Pro 3.x (no need to clone the Pro Conda environment or install third-party libraries)
- Claude Desktop
- Node.js 20+ (tested on Node 24)

# Installation

### 1. Clone the repository

```bash
git clone https://github.com/dimesv/arcgispro-codemode-mcp-server.git
```

### 2. Install Code Mode packages

Open PowerShell and go to the `codemode` folder (e.g., `C:\path\to\arcgispro-codemode-mcp-server\codemode`):

```powershell
npm install
npx wrangler types
```

*(Optional)* Confirm that Code Mode starts cleanly on port `8787`, then press `Ctrl+C` to stop it before launching Claude Desktop:

```powershell
npx wrangler dev --port 8787
```

### 3. Configure Claude Desktop

Open your Claude Desktop config file and add the `arcgis-pro-codemode` entry under `mcpServers`:
- Open Claude Desktop → **Help** → **Troubleshooting** → **Enable Developer Mode**.
- Open Claude Desktop → **Developer** → **Open App Config File**.

```json
{
  "mcpServers": {
    "arcgis-pro-codemode": {
      "command": "node",
      "args": [
        "C:\\path\\to\\arcgispro-codemode-mcp-server\\codemode\\start-claude-bridge.mjs"
      ],
      "env": {
        "IPC_HOST": "127.0.0.1",
        "IPC_PORT": "5555"
      }
    }
  }
}
```

This is placed at the same level as `"preferences"`. Example:

```json
{
  "mcpServers": {
    "arcgis-pro-codemode": {
      "command": "node",
      "args": [
        "C:\\path\\to\\arcgispro-codemode-mcp-server\\codemode\\start-claude-bridge.mjs"
      ],
      "env": {
        "IPC_HOST": "127.0.0.1",
        "IPC_PORT": "5555"
      }
    }
  },
  "coworkUserFilesPath": "C:/Users/<YourUsername>/Claude",
  "preferences": {}
}
```

Replace `<YourUsername>` and the directory path with your actual local paths.

### 4. Restart Claude Desktop

1. After updating the config, exit Claude Desktop completely from the Windows system tray.
2. Open Claude Desktop (`start-claude-bridge.mjs` automatically launches the local Code Mode Worker on `127.0.0.1:8787` in the background—no manual terminal needed).
3. Confirm the MCP server `arcgis-pro-codemode` is running: **File** → **Settings** → **Extensions** → **Manage** → **Extensions** → **Local MCP servers**.

### 5. Open ArcGIS Pro

1. In the **Catalog** pane: **Folders** → **Create Connection** to the `Pro` folder.
2. Expand `ArcGISPro_MCP.pyt` and run **Start MCP Listener** (use **Stop MCP Listener** to stop or reload it).
3. Optionally, sign in to ArcGIS Online or ArcGIS Enterprise in ArcGIS Pro if you plan to publish web layers.

### 6. Use Claude Desktop to run operations in ArcGIS Pro

In Claude Desktop, use natural conversation to control ArcGIS Pro—for example:
- *"Zoom to the Parcels layer and swap the basemap to Dark Gray Canvas."*
- *"Buffer the office layer by 500 meters and find all schools within the buffer."*
- *"Publish all layers in the active map as a single Hosted Feature Layer named `Auckland_Office_Proximity`."*

## Debugging

Stream the live MCP bridge logs from Claude Desktop in PowerShell:

```powershell
Get-Content "$env:LOCALAPPDATA\Claude\logs\mcp-server-arcgis-pro-codemode.log" -Wait
```

## Available Capabilities

| Tool | Description |
| :--- | :--- |
| `ping` | Verifies TCP connectivity to ArcGIS Pro and returns the open `.aprx` path. |
| `get_project_snapshot` | Returns `activeMap`, all maps, layers (visibility, data sources, definition queries, broken status), and layouts. |
| `manage_map` | Performs `arcpy.mp` and `GIS("pro")` portal actions: `set_basemap`, `add_data_from_path`, `remove_layer`, `set_layer_visibility`, `set_definition_query`, `repair_data_source`, `export_layout`, `save_project`, `zoom_to`, and `publish_layer` (single layer, layer list, or all feature layers in a map). |
| `query_features` | Queries feature attributes via `arcpy.da.SearchCursor` with optional `fields`, `where_clause`, and `limit` (capped at `MAX_QUERY_ROWS = 500`). |
| `describe_data` | Inspects dataset or layer schema, geometry type, spatial reference, extent, and fields via `arcpy.Describe`. |
| `run_gp_tool` | Runs ArcPy geoprocessing tools (`toolbox.ToolName`, e.g., `analysis.Buffer`), excluding tools listed in `BLOCKED_GP_TOOLS`. |
| `execute_arcpy` | Executes AST-validated Python snippets inside the live ArcGIS Pro session with pre-bound `arcpy`, `proj`, `active_map`, `active_view`, and `result`. |
| `inspect_arcpy` | Inspects available methods, properties, and docstrings on any `arcpy` or `proj` object (e.g., `proj.activeView.camera`). |

## Configuration & Security

- **Host & Port (`Pro/ArcGISPro_MCP.pyt`):** Configured via `DEFAULT_HOST` (`127.0.0.1`) and `DEFAULT_PORT` (`5555`), or overridden via `IPC_HOST` and `IPC_PORT` environment variables.
- **AST Execution Sandbox (`Pro/arcgispro_mcp.py`):** `_validate_snippet_ast` parses dynamic `execute_arcpy` code before execution—allowing only safe modules (`arcpy`, `arcgis`, `math`, `json`, `datetime`, `re`, `statistics`) while blocking `os`, `subprocess`, `shutil`, `open()`, `eval()`, and dunder (`__`) attribute access.
- **Destructive Tool Guard (`Pro/arcgispro_mcp.py`):** `ENABLE_BLOCKED_GP_TOOLS = True` prevents accidental deletion (`management.Delete`, `management.DeleteFeatures`, `management.DeleteRows`, `management.TruncateTable`).
- **Row Cap (`Pro/arcgispro_mcp.py`):** `MAX_QUERY_ROWS = 500` prevents large attribute tables from overwhelming the IPC socket.

## Troubleshooting

- **Claude cannot connect to ArcGIS Pro:** Ensure **Start MCP Listener** has been run inside an open ArcGIS Pro project and that `DEFAULT_PORT` (`5555`) matches `codemode/src/index.ts`.
- **Changes to `arcgispro_mcp.py` not taking effect:** Run **Stop MCP Listener** followed by **Start MCP Listener** in ArcGIS Pro to reload the Python module.
- **Changes to `src/index.ts` not taking effect:** Quit Claude Desktop completely from the system tray and reopen it so Wrangler restarts with the updated Worker code.
- **Web layer publishing fails:** Verify you are signed into ArcGIS Online or ArcGIS Enterprise in ArcGIS Pro (`arcpy.GetActivePortalURL()`) and instruct Claude to use `manage_map` with `action: "publish_layer"`.
