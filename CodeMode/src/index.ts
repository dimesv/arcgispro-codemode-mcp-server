import { connect } from "cloudflare:sockets";
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { codeMcpServer } from "@cloudflare/codemode/mcp";
import { DynamicWorkerExecutor } from "@cloudflare/codemode";
import { createLegacyMcpHandler } from "agents/mcp";
import { z } from "zod";

async function callArcGISPro(command: string, payload: Record<string, unknown> = {}) {
  const socket = connect({ hostname: "127.0.0.1", port: 5555 });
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
      message: `Cannot reach ArcGIS Pro on 127.0.0.1:5555 (${String(err)}). Run 'Start MCP Listener' in ArcGIS Pro.`,
    };
  } finally {
    writer.releaseLock();
    reader.releaseLock();
    await socket.close().catch(() => {});
  }
}

function buildArcGISProMCPServer(): McpServer {
  const upstream = new McpServer({ name: "ArcGIS Pro", version: "1.0.0" });

  upstream.registerTool(
    "ping",
    { description: "Verify connection to ArcGIS Pro" },
    async () => ({
      content: [{ type: "text", text: JSON.stringify(await callArcGISPro("ping")) }],
    })
  );

  upstream.registerTool(
    "get_project_snapshot",
    { description: "Get activeMap, maps, layers, and layouts in one call" },
    async () => ({
      content: [{ type: "text", text: JSON.stringify(await callArcGISPro("get_project_snapshot")) }],
    })
  );

  upstream.registerTool(
    "manage_map",
    {
      description: "Perform safe arcpy.mp map/layer/layout actions",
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
        ]),
        map_name: z.string().optional(),
        layer_name: z.string().optional(),
        value: z.any().optional(),
      },
    },
    async (args) => ({
      content: [{ type: "text", text: JSON.stringify(await callArcGISPro("manage_map", args)) }],
    })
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
    async (args) => ({
      content: [{ type: "text", text: JSON.stringify(await callArcGISPro("query_features", args)) }],
    })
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
    async (args) => ({
      content: [{ type: "text", text: JSON.stringify(await callArcGISPro("describe_data", args)) }],
    })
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
    async (args) => ({
      content: [{ type: "text", text: JSON.stringify(await callArcGISPro("run_gp_tool", args)) }],
    })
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
