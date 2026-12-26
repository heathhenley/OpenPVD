"""A small deterministic GLB writer: one node per feature, with its ID in `extras.id`."""

import json
import struct
from pathlib import Path

import numpy as np

TRIANGLES, LINES = 4, 1


def write_glb(path: Path, nodes: list[dict]) -> int:
    """Each node has id, positions, indices and optional normals, uvs, info, colors, extras, step and mode.

    info holds small whole numbers per vertex and colors holds bytes. With a step in meters, positions are
    rounded to it. Returns the byte size.
    """
    views, accessors, meshes, chunks, offset = [], [], [], [], 0

    def add(array: np.ndarray, target: int, kind: str, bounds: bool = False) -> int:
        nonlocal offset
        view = {"buffer": 0, "byteOffset": offset, "target": target}
        if array.ndim > 1 and array[0].nbytes % 4:
            # Vertex data must start every element on four bytes.
            padding = -array[0].nbytes % 4 // array.itemsize
            view["byteStride"] = array[0].nbytes + padding * array.itemsize
            array = np.pad(array, ((0, 0), (0, padding)))
        data = array.tobytes()
        data += b"\0" * (-len(data) % 4)
        views.append({**view, "byteLength": len(data)})
        accessor = {
            "bufferView": len(views) - 1,
            "componentType": {"b": 5120, "B": 5121, "h": 5122, "f": 5126, "H": 5123, "I": 5125}[array.dtype.char],
            **({"normalized": True} if array.dtype.char in "bB" else {}),
            "count": len(array),
            "type": kind,
        }
        if bounds:
            accessor |= {"min": array.min(axis=0).tolist(), "max": array.max(axis=0).tolist()}
        accessors.append(accessor)
        chunks.append(data)
        offset += len(data)
        return len(accessors) - 1

    placements = []
    for node in nodes:
        if step := node.get("step"):
            # Whole steps from the middle of the node fit in 16 bits and take half the space.
            middle = np.rint((node["positions"].min(axis=0) + node["positions"].max(axis=0)) / 2)
            whole = np.rint((node["positions"] - middle) / step)
            if np.abs(whole).max() > 32767:
                raise ValueError(f"{node['id']} is too large for steps of {step} m")
            positions = whole.astype("<i2")
            placements.append({"translation": middle.tolist(), "scale": [step] * 3})
        else:
            positions = node["positions"].astype("<f4")
            placements.append({})
        attributes = {"POSITION": add(positions, 34962, "VEC3", bounds=True)}
        if node.get("normals") is not None:
            attributes["NORMAL"] = add(np.rint(node["normals"] * 127).astype(np.int8), 34962, "VEC3")
        if node.get("uvs") is not None:
            attributes["TEXCOORD_0"] = add(node["uvs"].astype("<f4"), 34962, "VEC2")
        if node.get("info") is not None:
            attributes["_INFO"] = add(np.rint(node["info"]).astype("<i2"), 34962, "VEC4")
        if node.get("colors") is not None:
            attributes["COLOR_0"] = add(node["colors"].astype(np.uint8), 34962, "VEC4")
        index_type = np.uint16 if len(positions) < 65535 else np.uint32
        indices = add(node["indices"].reshape(-1).astype(index_type), 34963, "SCALAR")
        meshes.append(
            {"primitives": [{"attributes": attributes, "indices": indices, "mode": node.get("mode", TRIANGLES)}]}
        )

    document = {
        "asset": {"version": "2.0", "generator": "OpenPVD pipeline"},
        "scene": 0,
        "scenes": [{"nodes": list(range(len(nodes)))}],
        "extensionsUsed": ["KHR_mesh_quantization"],
        "extensionsRequired": ["KHR_mesh_quantization"],
        "nodes": [
            {"mesh": i, "name": n["id"], "extras": {"id": n["id"], **n.get("extras", {})}, **placements[i]}
            for i, n in enumerate(nodes)
        ],
        "meshes": meshes,
        "accessors": accessors,
        "bufferViews": views,
        "buffers": [{"byteLength": offset}],
    }
    text = json.dumps(document, separators=(",", ":")).encode()
    text += b" " * (-len(text) % 4)
    body = b"".join(chunks)
    size = 12 + 8 + len(text) + 8 + len(body)
    path.write_bytes(
        struct.pack("<4sII", b"glTF", 2, size)
        + struct.pack("<I4s", len(text), b"JSON")
        + text
        + struct.pack("<I4s", len(body), b"BIN\0")
        + body
    )
    return size
