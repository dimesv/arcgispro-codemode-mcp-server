import ast
from contextlib import redirect_stdout, suppress
import io
from itertools import islice
import json
import os
import pydoc
import shutil
import socket
import threading
import traceback
from typing import Any, Callable, Dict, Optional, Tuple
import uuid
import arcpy

ENABLE_BLOCKED_GP_TOOLS = True
BLOCKED_GP_TOOLS = frozenset({
    "management.Delete",
    "management.DeleteFeatures",
    "management.DeleteRows",
    "management.TruncateTable",
})
ALLOWED_IMPORTS = frozenset({"arcpy", "arcgis", "math", "json", "datetime", "re", "statistics"})
BLOCKED_CALLS = frozenset({"eval", "exec", "compile", "open", "__import__", "input"})
MAX_QUERY_ROWS = 500
DEFAULT_QUERY_ROWS = 100


class ClientError(ValueError):
    """Raised when the client sends an invalid command, payload, or target."""


def _validate_snippet_ast(code: str) -> None:
    """Ensures dynamic ArcPy snippets do not import system modules or invoke dangerous builtins."""
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        raise ClientError(f"Syntax error in code: {exc}") from exc

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in ALLOWED_IMPORTS:
                    raise PermissionError(f"Importing '{alias.name}' is not permitted.")

        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if root not in ALLOWED_IMPORTS:
                raise PermissionError(f"Importing from '{node.module}' is not permitted.")

        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in BLOCKED_CALLS:
                raise PermissionError(f"Calling '{node.func.id}()' is not permitted.")

        elif isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            raise PermissionError(f"Access to dunder attribute '{node.attr}' is not permitted.")

    if ENABLE_BLOCKED_GP_TOOLS:
        for tool in BLOCKED_GP_TOOLS:
            if tool in code:
                raise PermissionError(f"Geoprocessing tool '{tool}' is blocked by server policy.")

class ArcPyMCPServer:
    """Thread-safe TCP listener bridging external MCP clients to an active ArcGIS Pro project."""

    def __init__(self, host: str, port: int, project: arcpy.mp.ArcGISProject):
        self.host = host
        self.port = port
        self.project = project

        self._thread: Optional[threading.Thread] = None
        self._socket: Optional[socket.socket] = None
        self._stop_event = threading.Event()

        self._commands: Dict[str, Callable[[Dict[str, Any]], Any]] = {
            "ping": self._cmd_ping,
            "get_project_snapshot": self._cmd_snapshot,
            "manage_map": self._cmd_manage_map,
            "query_features": self._cmd_query_features,
            "describe_data": self._cmd_describe_data,
            "run_gp_tool": self._cmd_run_gp_tool,
            "execute_arcpy": self._cmd_execute_arcpy,
            "inspect_arcpy": self._cmd_inspect_arcpy,
        }

        self._map_actions: Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]] = {
            "set_basemap": self._action_set_basemap,
            "add_data_from_path": self._action_add_data,
            "remove_layer": self._action_remove_layer,
            "set_layer_visibility": self._action_set_visibility,
            "set_definition_query": self._action_set_definition_query,
            "repair_data_source": self._action_repair_data_source,
            "export_layout": self._action_export_layout,
            "save_project": self._action_save_project,
            "zoom_to": self._action_zoom_to,
            "publish_layer": self._action_publish_layer,
        }

    # --- Lifecycle Management ---

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> Tuple[bool, str]:
        if self.is_running:
            return False, f"MCP Listener is already running on {self.host}:{self.port}."

        self._stop_event.clear()
        self._thread = threading.Thread(target=self._serve_forever, daemon=True)
        self._thread.start()
        return True, f"MCP Listener started on {self.host}:{self.port} attached to {self.project.filePath}"

    def stop(self) -> Tuple[bool, str]:
        if not self.is_running:
            return False, "MCP Listener is not currently running."

        self._stop_event.set()
        self._close_socket()
        if self._thread:
            self._thread.join(timeout=3.0)
        self._thread = None
        return True, "MCP Listener stopped."

    def _close_socket(self) -> None:
        if self._socket:
            with suppress(OSError):
                self._socket.close()
            self._socket = None

    def _serve_forever(self) -> None:
        with suppress(ImportError):
            import pythoncom
            pythoncom.CoInitialize()

        self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._socket.bind((self.host, self.port))
        self._socket.listen(5)
        self._socket.settimeout(1.0)

        try:
            while not self._stop_event.is_set():
                try:
                    conn, _ = self._socket.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break

                with conn, conn.makefile("r", encoding="utf-8") as reader:
                    with suppress(Exception):
                        line = reader.readline().strip()
                        if line:
                            response = self._handle_request(line) + "\n"
                            conn.sendall(response.encode("utf-8"))
        finally:
            self._close_socket()
            with suppress(ImportError):
                import pythoncom
                pythoncom.CoUninitialize()

    # --- Request Routing ---

    def _handle_request(self, raw_msg: str) -> str:
        try:
            data = json.loads(raw_msg)
            command = data.get("command")
            payload = data.get("payload") or {}

            if not isinstance(payload, dict):
                raise ClientError("'payload' must be a JSON object.")

            handler = self._commands.get(command)
            if not handler:
                raise ClientError(f"Unsupported command: '{command}'")

            result = handler(payload)
            return json.dumps({"status": "success", "result": result}, default=str)

        except (ClientError, PermissionError, json.JSONDecodeError) as exc:
            return json.dumps({"status": "error", "message": str(exc)})
        except arcpy.ExecuteError:
            return json.dumps({
                "status": "error",
                "message": arcpy.GetMessages(2) or "ArcPy ExecuteError",
                "all_messages": arcpy.GetMessages(),
            })
        except Exception as exc:
            return json.dumps({
                "status": "error",
                "message": str(exc),
                "traceback": traceback.format_exc(),
            })

    # --- ArcPy Lookup Helpers ---

    def _get_map(self, map_name: Optional[str] = None):
        if map_name:
            maps = self.project.listMaps(map_name)
            if not maps:
                raise ClientError(f"Map '{map_name}' not found.")
            return maps[0]

        if self.project.activeMap is not None:
            return self.project.activeMap

        maps = self.project.listMaps()
        if not maps:
            raise ClientError("No maps found in project.")
        return maps[0]

    def _get_layer(self, target_map, layer_name: Optional[str]):
        if not layer_name:
            raise ClientError("'layer_name' is required.")
        layers = target_map.listLayers(layer_name)
        if not layers:
            raise ClientError(f"Layer '{layer_name}' not found in map '{target_map.name}'.")
        return layers[0]

    def _resolve_target(self, target: str, map_name: Optional[str] = None) -> Any:
        if not target:
            raise ClientError("'target' is required.")
        with suppress(Exception):
            m = self._get_map(map_name)
            layers = m.listLayers(target)
            if layers:
                return layers[0]
        return target

    # --- Dynamic Execution & Inspection Commands ---

    def _cmd_inspect_arcpy(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        target_path = payload.get("target", "arcpy.mp")

        if target_path == "proj" or target_path.startswith("proj."):
            obj: Any = self.project
            attrs = target_path.split(".")[1:]
        elif target_path == "arcpy" or target_path.startswith("arcpy."):
            obj = arcpy
            attrs = target_path.split(".")[1:]
        else:
            raise ClientError("target must start with 'arcpy' or 'proj' (e.g., 'proj.activeView.camera').")

        for attr in attrs:
            if attr.startswith("_"):
                raise PermissionError("Access to private attributes is blocked.")
            obj = getattr(obj, attr)

        public_members = [m for m in dir(obj) if not m.startswith("_")]
        doc = pydoc.getdoc(obj) or ""
        return {
            "target": target_path,
            "type": str(type(obj)),
            "doc": doc[:2000],
            "members": public_members[:150],
        }

    def _cmd_execute_arcpy(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        code = payload.get("code", "")
        if not isinstance(code, str) or not code.strip():
            raise ClientError("'code' must be a non-empty Python string.")

        _validate_snippet_ast(code)

        stdout_buffer = io.StringIO()
        exec_globals: Dict[str, Any] = {
            "__builtins__": __builtins__,
            "arcpy": arcpy,
            "proj": self.project,
            "active_map": self.project.activeMap,
            "active_view": self.project.activeView,
            "result": None,
        }

        with redirect_stdout(stdout_buffer):
            exec(code, exec_globals)

        return {
            "stdout": stdout_buffer.getvalue(),
            "result": exec_globals.get("result"),
        }

    # --- Standard Commands ---

    def _cmd_ping(self, _: Dict[str, Any]) -> Dict[str, Any]:
        return {"connected": True, "projectPath": self.project.filePath}

    def _cmd_snapshot(self, _: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "projectPath": self.project.filePath,
            "defaultGeodatabase": self.project.defaultGeodatabase,
            "activeMap": self.project.activeMap.name if self.project.activeMap else None,
            "maps": [
                {
                    "name": m.name,
                    "mapType": m.mapType,
                    "spatialReference": m.spatialReference.name if m.spatialReference else None,
                    "layers": [
                        {
                            "name": lyr.name,
                            "visible": lyr.visible,
                            "isBasemapLayer": lyr.isBasemapLayer,
                            "isFeatureLayer": lyr.isFeatureLayer,
                            "isBroken": lyr.isBroken,
                            "dataSource": lyr.dataSource if lyr.supports("DATASOURCE") else None,
                            "definitionQuery": lyr.definitionQuery if lyr.supports("DEFINITIONQUERY") else None,
                        }
                        for lyr in m.listLayers()
                    ],
                }
                for m in self.project.listMaps()
            ],
            "layouts": [
                {"name": lyt.name, "pageWidth": lyt.pageWidth, "pageHeight": lyt.pageHeight}
                for lyt in self.project.listLayouts()
            ],
        }

    def _cmd_manage_map(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        action = payload.get("action")
        handler = self._map_actions.get(action)
        if not handler:
            raise ClientError(f"Unsupported manage_map action: '{action}'")
        return handler(payload)

    def _cmd_query_features(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        target = self._resolve_target(payload.get("target", ""), payload.get("map_name"))
        fields = payload.get("fields") or ["*"]
        where = payload.get("where_clause")
        limit = min(int(payload.get("limit") or DEFAULT_QUERY_ROWS), MAX_QUERY_ROWS)

        with arcpy.da.SearchCursor(target, fields, where_clause=where) as cursor:
            field_names = list(cursor.fields)
            rows = [dict(zip(field_names, row)) for row in islice(cursor, limit)]

        return {"fields": field_names, "count": len(rows), "rows": rows}

    def _cmd_describe_data(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        target = self._resolve_target(payload.get("target", ""), payload.get("map_name"))
        desc = arcpy.Describe(target)

        info: Dict[str, Any] = {
            "name": getattr(desc, "name", None),
            "dataType": getattr(desc, "dataType", None),
            "catalogPath": getattr(desc, "catalogPath", None),
            "shapeType": getattr(desc, "shapeType", None),
        }

        sr = getattr(desc, "spatialReference", None)
        if sr:
            info["spatialReference"] = {"name": sr.name, "factoryCode": sr.factoryCode}

        ext = getattr(desc, "extent", None)
        if ext:
            info["extent"] = {"xmin": ext.XMin, "ymin": ext.YMin, "xmax": ext.XMax, "ymax": ext.YMax}

        if hasattr(desc, "fields"):
            info["fields"] = [
                {"name": f.name, "aliasName": f.aliasName, "type": f.type, "length": f.length}
                for f in desc.fields
            ]

        return info

    def _cmd_run_gp_tool(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        tool_name = payload.get("tool", "")
        params = payload.get("params", [])

        if ENABLE_BLOCKED_GP_TOOLS and tool_name in BLOCKED_GP_TOOLS:
            raise PermissionError(f"Geoprocessing tool '{tool_name}' is blocked by server policy.")

        parts = tool_name.split(".")
        if len(parts) != 2 or not all(p.isidentifier() for p in parts):
            raise ClientError(f"Expected 'toolbox.ToolName', got '{tool_name}'.")

        toolbox = getattr(arcpy, parts[0], None)
        tool_fn = getattr(toolbox, parts[1], None)
        if not callable(tool_fn):
            raise ClientError(f"ArcPy tool '{tool_name}' not found.")

        result = tool_fn(*params)
        return {
            "tool": tool_name,
            "outputs": [str(result.getOutput(i)) for i in range(result.outputCount)],
            "messages": result.getMessages(),
        }

    # --- Map Action Handlers ---

    def _action_set_basemap(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        value = payload.get("value")
        if not value:
            raise ClientError("'value' (basemap name) is required.")
        m = self._get_map(payload.get("map_name"))
        m.addBasemap(value)
        return {"map": m.name, "basemap": value}

    def _action_add_data(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        value = payload.get("value")
        if not isinstance(value, str) or not value:
            raise ClientError("'value' must be a dataset path or service URL string.")
        m = self._get_map(payload.get("map_name"))
        added = m.addDataFromPath(value)
        return {"map": m.name, "addedLayer": added.name if added else value}

    def _action_remove_layer(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        m = self._get_map(payload.get("map_name"))
        lyr = self._get_layer(m, payload.get("layer_name"))
        name = lyr.name
        m.removeLayer(lyr)
        return {"map": m.name, "removedLayer": name}

    def _action_set_visibility(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        m = self._get_map(payload.get("map_name"))
        lyr = self._get_layer(m, payload.get("layer_name"))
        lyr.visible = bool(payload.get("value"))
        return {"map": m.name, "layer": lyr.name, "visible": lyr.visible}

    def _action_set_definition_query(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        m = self._get_map(payload.get("map_name"))
        lyr = self._get_layer(m, payload.get("layer_name"))
        if not lyr.supports("DEFINITIONQUERY"):
            raise ClientError(f"Layer '{lyr.name}' does not support definition queries.")
        lyr.definitionQuery = str(payload.get("value") or "")
        return {"map": m.name, "layer": lyr.name, "definitionQuery": lyr.definitionQuery}

    def _action_repair_data_source(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        value = payload.get("value")
        if not isinstance(value, dict) or "old" not in value or "new" not in value:
            raise ClientError("'value' must be {'old': '<old_path>', 'new': '<new_path>'}.")

        layer_name = payload.get("layer_name")
        if layer_name:
            m = self._get_map(payload.get("map_name"))
            lyr = self._get_layer(m, layer_name)
            lyr.updateConnectionProperties(value["old"], value["new"])
            return {"scope": "layer", "layer": lyr.name}

        self.project.updateConnectionProperties(value["old"], value["new"])
        return {"scope": "project"}

    def _action_export_layout(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        value = payload.get("value")
        if not isinstance(value, dict) or "layout_name" not in value or "output_path" not in value:
            raise ClientError("'value' must be {'layout_name': '...', 'output_path': '...', 'format': 'PDF'}.")

        layouts = self.project.listLayouts(value["layout_name"])
        if not layouts:
            raise ClientError(f"Layout '{value['layout_name']}' not found.")

        lyt = layouts[0]
        fmt = str(value.get("format", "PDF")).upper()
        out_path = value["output_path"]

        exporters = {
            "PDF": lyt.exportToPDF,
            "PNG": lyt.exportToPNG,
            "JPEG": lyt.exportToJPEG,
        }
        exporter = exporters.get(fmt)
        if not exporter:
            raise ClientError(f"Unsupported export format: {fmt}")

        exporter(out_path)
        return {"layout": lyt.name, "format": fmt, "outputPath": out_path}

    def _action_save_project(self, _: Dict[str, Any]) -> Dict[str, Any]:
        self.project.save()
        return {"saved": self.project.filePath}

    def _action_zoom_to(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        view = self.project.activeView
        if view is None or not hasattr(view, "camera"):
            raise ClientError("No active map view is currently open to zoom.")

        layer_name = payload.get("layer_name")
        value = payload.get("value")

        if layer_name:
            m = self._get_map(payload.get("map_name"))
            lyr = self._get_layer(m, layer_name)
            extent = view.getLayerExtent(lyr, selection_only=False, symbolized_extent=True)
            view.camera.setExtent(extent)
            return {"view": view.name, "zoomedToLayer": lyr.name}

        if isinstance(value, dict) and all(k in value for k in ("xmin", "ymin", "xmax", "ymax")):
            sr = view.map.spatialReference if hasattr(view, "map") else None
            extent = arcpy.Extent(
                float(value["xmin"]),
                float(value["ymin"]),
                float(value["xmax"]),
                float(value["ymax"]),
                spatial_reference=sr,
            )
            view.camera.setExtent(extent)
            return {"view": view.name, "zoomedToExtent": value}

        view.zoomToAllLayers()
        return {"view": view.name, "zoomedTo": "all_layers"}

    def _action_publish_layer(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        try:
            from arcgis.gis import GIS
        except ImportError as exc:
            raise ClientError("The 'arcgis' Python package is not available in this environment.") from exc

        portal = arcpy.GetActivePortalURL()
        if not portal:
            raise ClientError("No active ArcGIS Online or Enterprise Portal sign-in detected in ArcGIS Pro.")

        m = self._get_map(payload.get("map_name"))
        opts = payload.get("value") if isinstance(payload.get("value"), dict) else {}

        layer_name = payload.get("layer_name")
        requested_layers = opts.get("layers")
        include_hidden = bool(opts.get("include_hidden", True))

        if layer_name:
            target_layers = [self._get_layer(m, layer_name)]
        elif isinstance(requested_layers, list) and requested_layers:
            target_layers = [self._get_layer(m, name) for name in requested_layers]
        else:
            target_layers = [
                lyr for lyr in m.listLayers()
                if not lyr.isBasemapLayer
                and getattr(lyr, "isFeatureLayer", False)
                and (include_hidden or lyr.visible)
            ]
            if not target_layers:
                raise ClientError(
                    f"No feature layers found in map '{m.name}'. Specify 'layer_name' or 'value.layers'."
                )

        for lyr in target_layers:
            if lyr.isBroken:
                raise ClientError(f"Layer '{lyr.name}' has a broken data source and cannot be published.")

        default_name = target_layers[0].name if len(target_layers) == 1 else m.name
        service_name = str(opts.get("service_name") or default_name).replace(" ", "_")
        summary = str(opts.get("summary") or f"Published from ArcGIS Pro map '{m.name}'")
        tags = str(opts.get("tags") or "ArcGISPro,MCP")
        folder_name = opts.get("folder_name")
        overwrite = bool(opts.get("overwrite", True))
        share_org = bool(opts.get("share_org", False))
        share_public = bool(opts.get("share_public", False))

        scratch_folder = arcpy.env.scratchFolder
        os.makedirs(scratch_folder, exist_ok=True)
        run_id = uuid.uuid4().hex[:8]
        gdb_name = f"{service_name}_{run_id}.gdb"
        temp_gdb = os.path.join(scratch_folder, gdb_name)
        zip_base = os.path.join(scratch_folder, f"{service_name}_{run_id}")
        zip_path = f"{zip_base}.zip"

        try:
            arcpy.management.CreateFileGDB(scratch_folder, gdb_name)

            exported_names = []
            for idx, lyr in enumerate(target_layers):
                clean_fc = arcpy.ValidateTableName(lyr.name, temp_gdb)
                if clean_fc in exported_names:
                    clean_fc = f"{clean_fc}_{idx}"
                out_fc = os.path.join(temp_gdb, clean_fc)
                arcpy.management.CopyFeatures(lyr, out_fc)
                exported_names.append(clean_fc)

            arcpy.management.ClearWorkspaceCache(temp_gdb)
            shutil.make_archive(zip_base, "zip", scratch_folder, gdb_name)

            gis = GIS("pro")

            if overwrite and gis.users.me:
                existing = gis.content.search(
                    query=f'title:"{service_name}" AND owner:{gis.users.me.username} AND type:"File Geodatabase"',
                    max_items=5,
                )
                for item in existing:
                    if item.title == service_name:
                        item.delete()

            item_props = {
                "title": service_name,
                "type": "File Geodatabase",
                "tags": tags,
                "snippet": summary,
            }

            add_kwargs: Dict[str, Any] = {"item_properties": item_props, "data": zip_path}
            if folder_name:
                add_kwargs["folder"] = str(folder_name)

            fgdb_item = gis.content.add(**add_kwargs)
            published_item = fgdb_item.publish(overwrite=overwrite)

            if share_public or share_org:
                published_item.share(everyone=share_public, org=share_org)

            return {
                "serviceName": service_name,
                "publishedLayers": exported_names,
                "portal": portal,
                "itemId": published_item.id,
                "url": published_item.url,
                "itemPage": f"{portal.rstrip('/')}/home/item.html?id={published_item.id}",
            }
        finally:
            if os.path.exists(zip_path):
                with suppress(OSError):
                    os.remove(zip_path)
            if os.path.exists(temp_gdb):
                with suppress(OSError):
                    shutil.rmtree(temp_gdb, ignore_errors=True)

# --- Module-Level Entry Points ---

_ACTIVE_SERVER: Optional[ArcPyMCPServer] = None

def is_server_running() -> bool:
    return bool(_ACTIVE_SERVER and _ACTIVE_SERVER.is_running)


def start_server(host: str, port: int, live_proj) -> Tuple[bool, str]:
    global _ACTIVE_SERVER
    if is_server_running():
        return False, f"MCP Listener is already running on {_ACTIVE_SERVER.host}:{_ACTIVE_SERVER.port}."
    _ACTIVE_SERVER = ArcPyMCPServer(host, port, live_proj)
    return _ACTIVE_SERVER.start()


def stop_server() -> Tuple[bool, str]:
    global _ACTIVE_SERVER
    if not _ACTIVE_SERVER:
        return False, "MCP Listener is not currently running."
    result = _ACTIVE_SERVER.stop()
    _ACTIVE_SERVER = None
    return result
