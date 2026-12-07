import { connect } from "cloudflare:sockets";
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { codeMcpServer } from "@cloudflare/codemode/mcp";
import { DynamicWorkerExecutor } from "@cloudflare/codemode";
import { createLegacyMcpHandler } from "agents/mcp";
import { z } from "zod";

const ARCGIS_HOST = "127.0.0.1";
const ARCGIS_PORT = 5555;

async function callArcGISPro(command: string, payload: Record<string, unknown> = {}) {
  const socket = connect({ hostname: ARCGIS_HOST, port: ARCGIS_PORT });
  const writer = socket.writable.getWriter();
  const reader = socket.readable.getReader();

  try {
    const msg = new TextEncoder().encode(JSON.stringify({ command, payload }) + "\n");
    await writer.write(msg);

    const decoder = new TextDecoder();
    let buffer = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const newlineIdx = buffer.indexOf("\n");
      if (newlineIdx !== -1) {
        return JSON.parse(buffer.slice(0, newlineIdx));
      }
    }
    return { status: "error", message: "Empty response from ArcGIS Pro." };
  } catch (err) {
    return {
      status: "error",
      message: `Cannot reach ArcGIS Pro on ${ARCGIS_HOST}:${ARCGIS_PORT} (${String(err)}). Run 'Start MCP Listener' in ArcGIS Pro.`,
    };
  } finally {
    writer.releaseLock();
    reader.releaseLock();
    await socket.close().catch(() => {});
  }
}

const arcpyHandler =
  (command: string) =>
  async (args: unknown = {}) => ({
    content: [
      {
        type: "text" as const,
        text: JSON.stringify(await callArcGISPro(command, (args as Record<string, unknown>) ?? {})),
      },
    ],
  });

function buildArcGISProMCPServer(): McpServer {
  const upstream = new McpServer({ name: "ArcGIS Pro", version: "1.2.0" });

  upstream.registerTool(
    "ping",
    { description: "Verify connection to ArcGIS Pro" },
    arcpyHandler("ping")
  );

  upstream.registerTool(
    "get_project_snapshot",
    { description: "Get activeMap, maps, layers, and layouts in one call" },
    arcpyHandler("get_project_snapshot")
  );

  upstream.registerTool(
    "manage_map",
    {
      description:
        "Perform arcpy.mp map, layer, layout, camera zoom, and web layer publishing actions",
      inputSchema: {
        action: z.enum([
          "set_basemap",
          "set_layer_visibility",
          "set_definition_query",
          "add_data_from_path",
          "remove_layer",
          "repair_data_source",
          "export_layout",
          "save_project",
          "zoom_to",
          "publish_layer",
        ]),
        map_name: z.string().optional().describe("Target map name (defaults to active map)"),
        layer_name: z.string().optional().describe("Target layer name"),
        value: z
          .any()
          .optional()
          .describe(
            "Action value: basemap name, dataset path, boolean, {old, new}, {layout_name, output_path, format}, {xmin, ymin, xmax, ymax} for zoom_to, or {service_name, summary, tags, folder_name, overwrite, share_org, share_public} for publish_layer"
          ),
      },
    },
    arcpyHandler("manage_map")
  );

    upstream.registerTool(
    "query_features",
    {
      description: "Query feature attributes using arcpy.da.SearchCursor",
      inputSchema: {
        target: z.string().describe("Layer name in map or full dataset path"),
        fields: z.array(z.string()).optional(),
        where_clause: z.string().optional(),
        limit: z.number().optional(),
        map_name: z.string().optional(),
      },
    },
    arcpyHandler("query_features")
  );

  upstream.registerTool(
    "describe_data",
    {
      description: "Inspect schema, fields, geometry type, spatial reference, and extent via arcpy.Describe",
      inputSchema: {
        target: z.string().describe("Layer name in map or full dataset path"),
        map_name: z.string().optional(),
      },
    },
    arcpyHandler("describe_data")
  );

  upstream.registerTool(
    "run_gp_tool",
    {
      description: "Run an ArcPy geoprocessing tool (e.g. 'analysis.Buffer')",
      inputSchema: {
        tool: z.string(),
        params: z.array(z.any()),
      },
    },
    arcpyHandler("run_gp_tool")
  );

  upstream.registerTool(
    "execute_arcpy",
    {
      description:
        "Execute Python code directly inside the live ArcGIS Pro session (note: for publishing web layers/maps, always use `manage_map` with `action: 'publish_layer'` instead of `execute_arcpy`). Pre-bound variables: `arcpy`, `proj` (ArcGISProject('CURRENT')), `active_map`, `active_view` (e.g. `active_view.camera.setExtent(active_view.getLayerExtent(lyr))` or `active_view.zoomToAllLayers()`), and `result` (assign any JSON-serializable value to `result` to return it).",
      inputSchema: {
        code: z
          .string()
          .describe("Python snippet using arcpy, proj, active_map, or active_view. Assign output to `result`."),
      },
    },
    arcpyHandler("execute_arcpy")
  );

  upstream.registerTool(
    "inspect_arcpy",
    {
      description:
        "Inspect available methods, properties, and docstrings on any `arcpy` or `proj` object (e.g. 'proj.activeView.camera', 'arcpy.mp.Layer', 'arcpy.management')",
      inputSchema: {
        target: z
          .string()
          .default("proj.activeView")
          .describe("Dotted path starting with 'arcpy' or 'proj'"),
      },
    },
    arcpyHandler("inspect_arcpy")
  );

  return upstream;
}

export default {
  async fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    const upstreamServer = buildArcGISProMCPServer();

    const server = await codeMcpServer({
      server: upstreamServer,
      executor: new DynamicWorkerExecutor({ loader: env.LOADER }),
    });

    return createLegacyMcpHandler(server)(request, env, ctx);
  },
};
