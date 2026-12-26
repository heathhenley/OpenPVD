"""A small deterministic GLB writer: one node per feature, with its ID in `extras.id`."""

import json
import struct
from pathlib import Path

import numpy as np

TRIANGLES, LINES = 4, 1


def write_glb(path: Path, nodes: list[dict]) -> int:
    """Each node has id, positions, indices and optional normals, uvs and mode. Returns the byte size."""
    views, accessors, meshes, chunks, offset = [], [], [], [], 0

    def add(array: np.ndarray, target: int, kind: str, bounds: bool = False) -> int:
        nonlocal offset
        data = array.tobytes()
        data += b"\0" * (-len(data) % 4)
        views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(data), "target": target})
        accessor = {
            "bufferView": len(views) - 1,
            "componentType": {"f": 5126, "H": 5123, "I": 5125}[array.dtype.char],
            "count": len(array),
            "type": kind,
        }
        if bounds:
            accessor |= {"min": array.min(axis=0).tolist(), "max": array.max(axis=0).tolist()}
        accessors.append(accessor)
        chunks.append(data)
        offset += len(data)
        return len(accessors) - 1

    for node in nodes:
        positions = node["positions"].astype("<f4")
        attributes = {"POSITION": add(positions, 34962, "VEC3", bounds=True)}
        if node.get("normals") is not None:
            attributes["NORMAL"] = add(node["normals"].astype("<f4"), 34962, "VEC3")
        for i, uv in enumerate(node.get("uvs", [])):
            attributes[f"TEXCOORD_{i}"] = add(uv.astype("<f4"), 34962, "VEC2")
        index_type = np.uint16 if len(positions) < 65535 else np.uint32
        indices = add(node["indices"].reshape(-1).astype(index_type), 34963, "SCALAR")
        meshes.append(
            {"primitives": [{"attributes": attributes, "indices": indices, "mode": node.get("mode", TRIANGLES)}]}
        )

    document = {
        "asset": {"version": "2.0", "generator": "OpenPVD pipeline"},
        "scene": 0,
        "scenes": [{"nodes": list(range(len(nodes)))}],
        "nodes": [{"mesh": i, "name": n["id"], "extras": {"id": n["id"]}} for i, n in enumerate(nodes)],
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
