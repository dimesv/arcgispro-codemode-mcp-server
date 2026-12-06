import arcpy
import json
import socket
import threading
import traceback

ENABLE_BLOCKED_GP_TOOLS = True
BLOCKED_GP_TOOLS = {
    "management.Delete",
    "management.DeleteFeatures",
    "management.DeleteRows",
    "management.TruncateTable",
}
MAX_QUERY_ROWS = 500

_SERVER_THREAD = None
_SERVER_SOCKET = None
_STOP_EVENT = threading.Event()
_LIVE_PROJ = None


def _get_map(proj, map_name: str | None):
    if map_name:
        maps = proj.listMaps(map_name)
        if not maps:
            raise ValueError(f"Map '{map_name}' not found.")
        return maps[0]
    if proj.activeMap is not None:
        return proj.activeMap
    maps = proj.listMaps()
    if not maps:
        raise ValueError("No maps found in project.")
    return maps[0]


def _get_layer(target_map, layer_name: str):
    if not layer_name:
        raise ValueError("layer_name is required.")
    layers = target_map.listLayers(layer_name)
    if not layers:
        raise ValueError(f"Layer '{layer_name}' not found in map '{target_map.name}'.")
    return layers[0]


def _resolve_target(proj, target: str, map_name: str | None = None):
    try:
        m = _get_map(proj, map_name)
        layers = m.listLayers(target)
        if layers:
            return layers[0]
    except Exception:
        pass
    return target

def _snapshot(proj) -> dict:
    return {
        "projectPath": proj.filePath,
        "defaultGeodatabase": proj.defaultGeodatabase,
        "activeMap": proj.activeMap.name if proj.activeMap else None,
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
            for m in proj.listMaps()
        ],
        "layouts": [
            {"name": lyt.name, "pageWidth": lyt.pageWidth, "pageHeight": lyt.pageHeight}
            for lyt in proj.listLayouts()
        ],
    }

def _manage_map(proj, payload: dict) -> dict:
    action = payload.get("action")
    map_name = payload.get("map_name")
    layer_name = payload.get("layer_name")
    value = payload.get("value")

    if action == "set_basemap":
        m = _get_map(proj, map_name)
        m.addBasemap(value)
        return {"map": m.name, "basemap": value}

    elif action == "add_data_from_path":
        if not value or not isinstance(value, str):
            raise ValueError("value must be a dataset path or service URL string.")
        m = _get_map(proj, map_name)
        added = m.addDataFromPath(value)
        return {"map": m.name, "addedLayer": added.name if added else value}

    elif action == "remove_layer":
        m = _get_map(proj, map_name)
        lyr = _get_layer(m, layer_name)
        m.removeLayer(lyr)
        return {"map": m.name, "removedLayer": layer_name}

    elif action == "set_layer_visibility":
        m = _get_map(proj, map_name)
        lyr = _get_layer(m, layer_name)
        lyr.visible = bool(value)
        return {"map": m.name, "layer": lyr.name, "visible": lyr.visible}

    elif action == "set_definition_query":
        m = _get_map(proj, map_name)
        lyr = _get_layer(m, layer_name)
        if not lyr.supports("DEFINITIONQUERY"):
            raise ValueError(f"Layer '{lyr.name}' does not support definition queries.")
        lyr.definitionQuery = str(value or "")
        return {"map": m.name, "layer": lyr.name, "definitionQuery": lyr.definitionQuery}

    elif action == "repair_data_source":
        if not isinstance(value, dict) or "old" not in value or "new" not in value:
            raise ValueError("value must be {'old': '<old_path>', 'new': '<new_path>'}.")
        if layer_name:
            m = _get_map(proj, map_name)
            lyr = _get_layer(m, layer_name)
            lyr.updateConnectionProperties(value["old"], value["new"])
            return {"scope": "layer", "layer": lyr.name}
        proj.updateConnectionProperties(value["old"], value["new"])
        return {"scope": "project"}

    elif action == "export_layout":
        if not isinstance(value, dict) or "layout_name" not in value or "output_path" not in value:
            raise ValueError("value must be {'layout_name': '...', 'output_path': '...', 'format': 'PDF'}.")
        layouts = proj.listLayouts(value["layout_name"])
        if not layouts:
            raise ValueError(f"Layout '{value['layout_name']}' not found.")
        lyt = layouts[0]
        fmt = str(value.get("format", "PDF")).upper()
        out_path = value["output_path"]
        if fmt == "PDF":
            lyt.exportToPDF(out_path)
        elif fmt == "PNG":
            lyt.exportToPNG(out_path)
        elif fmt == "JPEG":
            lyt.exportToJPEG(out_path)
        else:
            raise ValueError(f"Unsupported export format: {fmt}")
        return {"layout": lyt.name, "format": fmt, "outputPath": out_path}

    elif action == "save_project":
        proj.save()
        return {"saved": proj.filePath}

    raise ValueError(f"Unsupported manage_map action: '{action}'")

def _query_features(proj, payload: dict) -> dict:
    target = _resolve_target(proj, payload["target"], payload.get("map_name"))
    fields = payload.get("fields") or ["*"]
    where = payload.get("where_clause")
    limit = min(int(payload.get("limit") or 100), MAX_QUERY_ROWS)

    rows = []
    with arcpy.da.SearchCursor(target, fields, where_clause=where) as cursor:
        field_names = list(cursor.fields)
        for idx, row in enumerate(cursor):
            if idx >= limit:
                break
            rows.append(dict(zip(field_names, row)))

    return {"fields": field_names, "count": len(rows), "rows": rows}

def _describe_data(proj, payload: dict) -> dict:
    target = _resolve_target(proj, payload["target"], payload.get("map_name"))
    desc = arcpy.Describe(target)

    info = {
        "name": getattr(desc, "name", None),
        "dataType": getattr(desc, "dataType", None),
        "catalogPath": getattr(desc, "catalogPath", None),
        "shapeType": getattr(desc, "shapeType", None),
    }
    if hasattr(desc, "spatialReference") and desc.spatialReference:
        info["spatialReference"] = {
            "name": desc.spatialReference.name,
            "factoryCode": desc.spatialReference.factoryCode,
        }
    if hasattr(desc, "extent") and desc.extent:
        ext = desc.extent
        info["extent"] = {"xmin": ext.XMin, "ymin": ext.YMin, "xmax": ext.XMax, "ymax": ext.YMax}
    if hasattr(desc, "fields"):
        info["fields"] = [
            {"name": f.name, "aliasName": f.aliasName, "type": f.type, "length": f.length}
            for f in desc.fields
        ]
    return info

def _run_gp_tool(payload: dict) -> dict:
    tool_name = payload.get("tool", "")
    params = payload.get("params", [])

    if ENABLE_BLOCKED_GP_TOOLS and tool_name in BLOCKED_GP_TOOLS:
        raise PermissionError(f"Geoprocessing tool '{tool_name}' is blocked by server policy.")

    parts = tool_name.split(".")
    if len(parts) != 2 or any(not p.isidentifier() for p in parts):
        raise ValueError(f"Expected 'toolbox.ToolName', got '{tool_name}'.")

    tool_fn = getattr(getattr(arcpy, parts[0], None), parts[1], None)
    if not callable(tool_fn):
        raise ValueError(f"ArcPy tool '{tool_name}' not found.")

    res = tool_fn(*params)
    return {
        "tool": tool_name,
        "outputs": [str(res.getOutput(i)) for i in range(res.outputCount)],
        "messages": res.getMessages(),
    }

def _handle_request(raw_msg: str) -> str:
    try:
        if _LIVE_PROJ is None:
            return json.dumps({"status": "error", "message": "No active project attached."})

        data = json.loads(raw_msg)
        command = data.get("command")
        payload = data.get("payload", {})

        if command == "ping":
            result = {"connected": True, "projectPath": _LIVE_PROJ.filePath}
        elif command == "get_project_snapshot":
            result = _snapshot(_LIVE_PROJ)
        elif command == "manage_map":
            result = _manage_map(_LIVE_PROJ, payload)
        elif command == "query_features":
            result = _query_features(_LIVE_PROJ, payload)
        elif command == "describe_data":
            result = _describe_data(_LIVE_PROJ, payload)
        elif command == "run_gp_tool":
            result = _run_gp_tool(payload)
        else:
            raise ValueError(f"Unsupported command: '{command}'")
        return json.dumps({"status": "success", "result": result}, default=str)
    except Exception as e:
        return json.dumps({"status": "error", "message": str(e), "traceback": traceback.format_exc()})

def _server_loop(host: str, port: int):
    global _SERVER_SOCKET
    _SERVER_SOCKET = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    _SERVER_SOCKET.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    _SERVER_SOCKET.bind((host, port))
    _SERVER_SOCKET.listen(5)
    _SERVER_SOCKET.settimeout(1.0)

    while not _STOP_EVENT.is_set():
        try:
            conn, _ = _SERVER_SOCKET.accept()
        except socket.timeout:
            continue
        except OSError:
            break

        with conn:
            try:
                line = conn.makefile("r", encoding="utf-8").readline()
                if line:
                    conn.sendall((_handle_request(line.strip()) + "\n").encode("utf-8"))
            except Exception:
                pass

    if _SERVER_SOCKET:
        try:
            _SERVER_SOCKET.close()
        except Exception:
            pass
        _SERVER_SOCKET = None

def start_server(host: str, port: int, live_proj) -> tuple[bool, str]:
    global _SERVER_THREAD, _LIVE_PROJ
    if _SERVER_THREAD and _SERVER_THREAD.is_alive():
        return False, f"MCP Listener is already running on {host}:{port}."

    _LIVE_PROJ = live_proj
    _STOP_EVENT.clear()
    _SERVER_THREAD = threading.Thread(target=_server_loop, args=(host, port), daemon=True)
    _SERVER_THREAD.start()
    return True, f"MCP Listener started on {host}:{port} attached to {live_proj.filePath}"

def stop_server() -> tuple[bool, str]:
    global _SERVER_THREAD, _SERVER_SOCKET, _LIVE_PROJ
    if not _SERVER_THREAD or not _SERVER_THREAD.is_alive():
        return False, "MCP Listener is not currently running."

    _STOP_EVENT.set()
    if _SERVER_SOCKET:
        try:
            _SERVER_SOCKET.close()
        except Exception:
            pass

    _SERVER_THREAD.join(timeout=3.0)
    _SERVER_THREAD = None
    _LIVE_PROJ = None
    return True, "MCP Listener stopped."
