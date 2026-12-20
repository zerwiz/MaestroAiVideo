#!/usr/bin/env python3
"""comfy-graph.py — build a ComfyUI workflow (the format the browser opens and saves)
from a compact Python spec, using the running ComfyUI's own node definitions.

    scripts/comfy-graph.py <spec.py> <out.json> [--api http://127.0.0.1:8188] [--api-out prompt.json]

The spec file defines NODES, a list of dicts, in the order they should be laid out:

    NODES = [
      {"id": "unet", "type": "UNETLoader", "w": {"unet_name": "x.safetensors"}},
      {"id": "enc",  "type": "CLIPTextEncode", "w": {"text": "..."}, "in": {"clip": ("clip", 0)}},
      {"id": "note", "type": "MarkdownNote", "text": "# read me", "size": [420, 300]},
      ...
    ]
    TITLE = "optional workflow note"
    COLUMNS = 6          # optional, nodes per row in the layout

- "w" sets widget values by input name; anything left out takes ComfyUI's default.
- "in" links an input to (source node id, output slot).
- "title" sets the title shown on the node; "group" puts nodes in a labelled box.

It writes the UI workflow (so it appears in the workflow list when saved under
user/default/workflows/) and, with --api-out, the same graph in API format, which
is what POST /prompt takes.
"""
import argparse
import json
import runpy
import sys
import urllib.request

NOTE_TYPES = {"MarkdownNote", "Note"}


def object_info(api):
    with urllib.request.urlopen(api + "/object_info", timeout=60) as r:
        return json.load(r)


def is_widget(spec):
    """An input is a widget when its type is a list of choices or a primitive."""
    kind = spec[0]
    return isinstance(kind, list) or kind in ("INT", "FLOAT", "STRING", "BOOLEAN", "COMBO")


def default_of(spec):
    kind, opts = spec[0], (spec[1] if len(spec) > 1 else {})
    if isinstance(kind, list):
        return kind[0] if kind else ""
    if kind == "COMBO":
        return (opts.get("options") or [""])[0]
    return opts.get("default", {"INT": 0, "FLOAT": 0.0, "STRING": "", "BOOLEAN": False}.get(kind))


def build(nodes, info, title="", columns=6):
    ids = {n["id"]: i + 1 for i, n in enumerate(nodes)}
    ui_nodes, links, api = [], [], {}
    link_id = 0
    out_links = {}  # (node, slot) -> [link ids]
    col_w, row_h = 460, 420
    for i, n in enumerate(nodes):
        nid = ids[n["id"]]
        pos = n.get("pos") or [40 + (i % columns) * col_w, 40 + (i // columns) * row_h]
        if n["type"] in NOTE_TYPES:
            ui_nodes.append({"id": nid, "type": n["type"], "pos": pos, "size": n.get("size", [420, 320]),
                             "flags": {}, "order": i, "mode": 0, "inputs": [], "outputs": [],
                             "properties": {}, "widgets_values": [n["text"]],
                             **({"title": n["title"]} if n.get("title") else {}),
                             "color": "#432", "bgcolor": "#653"})
            continue
        d = info.get(n["type"])
        if d is None:
            sys.exit(f"comfy-graph: ComfyUI has no node type {n['type']!r}")
        spec = {**d["input"].get("required", {}), **d["input"].get("optional", {})}
        order = d.get("input_order", {})
        names = order.get("required", []) + order.get("optional", []) or list(spec)
        wanted = n.get("w", {})
        linked = n.get("in", {})
        unknown = (set(wanted) | set(linked)) - set(names)
        if unknown:
            sys.exit(f"comfy-graph: {n['type']} has no input(s) {sorted(unknown)}")
        inputs, widgets, api_inputs = [], [], {}
        for name in names:
            s = spec[name]
            if name in linked:
                src, slot = linked[name]
                link_id += 1
                typ = s[0] if not isinstance(s[0], list) else "COMBO"
                inp = {"name": name, "type": typ, "link": link_id}
                if is_widget(s):
                    inp["widget"] = {"name": name}
                inputs.append(inp)
                links.append([link_id, ids[src], slot, nid, len(inputs) - 1, typ])
                out_links.setdefault((ids[src], slot), []).append(link_id)
                api_inputs[name] = [str(ids[src]), slot]
                if is_widget(s):
                    widgets.append(default_of(s))
                continue
            if is_widget(s):
                value = wanted.get(name, default_of(s))
                widgets.append(value)
                api_inputs[name] = value
                if len(s) > 1 and isinstance(s[1], dict) and s[1].get("control_after_generate"):
                    widgets.append(n.get("control", "fixed"))
            else:
                inputs.append({"name": name, "type": s[0], "link": None})
        outs = [{"name": nm, "type": t, "slot_index": k, "links": []}
                for k, (t, nm) in enumerate(zip(d["output"], d.get("output_name", d["output"])))]
        node = {"id": nid, "type": n["type"], "pos": pos, "size": n.get("size", [400, 200]), "flags": {},
                "order": i, "mode": 0, "inputs": inputs, "outputs": outs,
                "properties": {"Node name for S&R": n["type"]}, "widgets_values": widgets}
        if n.get("title"):
            node["title"] = n["title"]
        ui_nodes.append(node)
        api[str(nid)] = {"class_type": n["type"], "inputs": api_inputs,
                         **({"_meta": {"title": n["title"]}} if n.get("title") else {})}
    for node in ui_nodes:
        for o in node["outputs"]:
            o["links"] = out_links.get((node["id"], o["slot_index"]), [])
    groups = []
    for g in {n["group"] for n in nodes if n.get("group")}:
        members = [u for u, n in zip(ui_nodes, nodes) if n.get("group") == g]
        x0 = min(u["pos"][0] for u in members) - 20
        y0 = min(u["pos"][1] for u in members) - 50
        x1 = max(u["pos"][0] + u["size"][0] for u in members) + 20
        y1 = max(u["pos"][1] + u["size"][1] for u in members) + 20
        groups.append({"title": g, "bounding": [x0, y0, x1 - x0, y1 - y0], "color": "#3f789e", "font_size": 24})
    wf = {"last_node_id": len(nodes), "last_link_id": link_id, "nodes": ui_nodes, "links": links,
          "groups": groups, "config": {}, "extra": {"ds": {"scale": 0.6, "offset": [0, 0]}}, "version": 0.4}
    if title:
        wf["extra"]["ymir_title"] = title
    return wf, api


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("spec")
    ap.add_argument("out")
    ap.add_argument("--api", default="http://127.0.0.1:8188")
    ap.add_argument("--api-out")
    a = ap.parse_args()
    s = runpy.run_path(a.spec)
    wf, api = build(s["NODES"], object_info(a.api), s.get("TITLE", ""), s.get("COLUMNS", 6))
    if "EXTRA" in s:
        wf["extra"].update(s["EXTRA"])
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(wf, f, indent=1, ensure_ascii=False)
    if a.api_out:
        with open(a.api_out, "w", encoding="utf-8") as f:
            json.dump(api, f, indent=1, ensure_ascii=False)
    print(f"{a.out}: {len(wf['nodes'])} nodes, {len(wf['links'])} links")


if __name__ == "__main__":
    main()
