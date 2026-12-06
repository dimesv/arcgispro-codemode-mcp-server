import importlib
import os
import sys
import arcpy

# --- Configuration ---
DEFAULT_HOST = os.getenv("IPC_HOST", "127.0.0.1")
DEFAULT_PORT = int(os.getenv("IPC_PORT", "5555"))
# ---------------------

TOOLBOX_DIR = os.path.dirname(os.path.abspath(__file__))
if TOOLBOX_DIR not in sys.path:
    sys.path.insert(0, TOOLBOX_DIR)

import arcgispro_mcp

class Toolbox(object):
    def __init__(self):
        self.label = "ArcGIS Pro MCP Listener"
        self.alias = "arcgispromcp"
        self.tools = [StartMCPListener, StopMCPListener]


class StartMCPListener(object):
    def __init__(self):
        self.label = "Start MCP Listener"
        self.description = "Starts the background TCP listener attached to the CURRENT project."
        self.canRunInBackground = False

    def getParameterInfo(self):
        host = arcpy.Parameter(
            displayName="Host",
            name="host",
            datatype="GPString",
            parameterType="Required",
            direction="Input",
        )
        host.value = DEFAULT_HOST

        port = arcpy.Parameter(
            displayName="Port",
            name="port",
            datatype="GPLong",
            parameterType="Required",
            direction="Input",
        )
        port.value = DEFAULT_PORT

        return [host, port]

    def execute(self, parameters, messages):
        host = parameters[0].valueAsText or DEFAULT_HOST
        port = int(parameters[1].value or DEFAULT_PORT)

        if not (arcgispro_mcp._SERVER_THREAD and arcgispro_mcp._SERVER_THREAD.is_alive()):
            importlib.reload(arcgispro_mcp)

        live_proj = arcpy.mp.ArcGISProject("CURRENT")
        started, msg = arcgispro_mcp.start_server(host, port, live_proj=live_proj)
        (arcpy.AddMessage if started else arcpy.AddWarning)(msg)


class StopMCPListener(object):
    def __init__(self):
        self.label = "Stop MCP Listener"
        self.description = "Stops the running FastMCP background listener."
        self.canRunInBackground = False

    def getParameterInfo(self):
        return []

    def execute(self, parameters, messages):
        stopped, msg = arcgispro_mcp.stop_server()
        (arcpy.AddMessage if stopped else arcpy.AddWarning)(msg)
