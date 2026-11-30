"""Synthetic GLB models built from boxes, in Tripo's native frame (+Y up, depicted front +X)."""
from __future__ import annotations

import io
import json
import struct

import numpy as np

Box = tuple[tuple[float, float, float], tuple[float, float, float]]

_FACES = np.array([[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4],
                   [1, 2, 6], [1, 6, 5], [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]])


def _box(low, high) -> np.ndarray:
    (x0, y0, z0), (x1, y1, z1) = low, high
    return np.array([[x0, y0, z0], [x1, y0, z0], [x1, y0, z1], [x0, y0, z1],
                     [x0, y1, z0], [x1, y1, z0], [x1, y1, z1], [x0, y1, z1]], dtype=np.float32)


def glb(boxes: list[Box], *, matrix: list[float] | None = None, skinned: bool = False,
        quantized: bool = False) -> bytes:
    """One mesh of boxes; optionally Tripo's scale matrix, a one-joint skin, or int16 positions."""
    positions = np.concatenate([_box(*box) for box in boxes])
    indices = np.concatenate([_FACES + 8 * k for k in range(len(boxes))]).astype(np.uint32).reshape(-1)
    chunks: list[bytes] = []
    views, accessors = [], []

    def add(data: bytes, **accessor) -> int:
        offset = sum(len(c) for c in chunks)
        chunks.append(data + b"\0" * (-len(data) % 4))
        views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(data)})
        accessors.append({"bufferView": len(views) - 1, **accessor})
        return len(accessors) - 1

    node_scale = None
    if quantized:  # KHR_mesh_quantization style: normalized int16 positions, scale on the node.
        extent = float(np.abs(positions).max())
        values = np.round(positions / extent * 32767).astype("<i2")
        padded = np.zeros((len(values), 4), dtype="<i2")
        padded[:, :3] = values
        position = add(padded.tobytes(), componentType=5122, normalized=True, count=len(values), type="VEC3",
                       min=values.min(axis=0).tolist(), max=values.max(axis=0).tolist())
        views[-1]["byteStride"] = 8
        node_scale = [extent] * 3
    else:
        position = add(positions.astype("<f4").tobytes(), componentType=5126, count=len(positions), type="VEC3",
                       min=positions.min(axis=0).tolist(), max=positions.max(axis=0).tolist())
    index = add(indices.astype("<u4").tobytes(), componentType=5125, count=len(indices), type="SCALAR")
    attributes = {"POSITION": position}
    gltf: dict = {"asset": {"version": "2.0", "generator": "glb_samples"}, "scene": 0}
    mesh_node: dict = {"name": "mesh", "mesh": 0}
    if matrix is not None:
        mesh_node["matrix"] = matrix
    if node_scale is not None:
        mesh_node["scale"] = node_scale
    if skinned:
        joints = np.zeros((len(positions), 4), dtype=np.uint8)
        weights = np.zeros((len(positions), 4), dtype=np.float32)
        weights[:, 0] = 1
        attributes["JOINTS_0"] = add(joints.tobytes(), componentType=5121, count=len(joints), type="VEC4")
        attributes["WEIGHTS_0"] = add(weights.astype("<f4").tobytes(), componentType=5126, count=len(weights),
                                      type="VEC4")
        inverse = np.eye(4, dtype=np.float32)
        inverse[1, 3] = -1.0  # The joint sits at y = 1; column-major below.
        bind = add(inverse.T.astype("<f4").tobytes(), componentType=5126, count=1, type="MAT4")
        gltf["nodes"] = [{"name": "Armature", "children": [1, 2]}, {**mesh_node, "skin": 0},
                         {"name": "mixamorig:Hips", "translation": [0, 1, 0]}]
        gltf["skins"] = [{"joints": [2], "inverseBindMatrices": bind}]
        gltf["scenes"] = [{"nodes": [0]}]
    else:
        gltf["nodes"] = [mesh_node]
        gltf["scenes"] = [{"nodes": [0]}]
    gltf["meshes"] = [{"primitives": [{"attributes": attributes, "indices": index}]}]
    gltf["accessors"], gltf["bufferViews"] = accessors, views
    binary = b"".join(chunks)
    gltf["buffers"] = [{"byteLength": len(binary)}]
    if quantized:
        gltf["extensionsUsed"] = gltf["extensionsRequired"] = ["KHR_mesh_quantization"]
    payload = json.dumps(gltf).encode()
    payload += b" " * (-len(payload) % 4)
    body = struct.pack("<II", len(payload), 0x4E4F534A) + payload + struct.pack("<II", len(binary), 0x004E4942) + binary
    return struct.pack("<4sII", b"glTF", 2, 12 + len(body)) + body


# Muzzle toward +Z, grip hanging below the rear (-Z) end: a pistol shown side-on.
PISTOL = [((-.015, .08, -.10), (.015, .12, .10)), ((-.014, 0, -.095), (.014, .08, -.05)),
          ((-.004, .055, -.04), (.004, .08, -.01))]
# T-pose facing +X: arms span Z, toes reach forward along +X.
CHARACTER = [((-.12, .9, -.2), (.12, 1.5, .2)), ((-.1, 1.5, -.1), (.1, 1.75, .1)),
             ((-.05, 1.35, -.9), (.05, 1.45, .9)), ((-.08, .08, -.18), (.08, .9, -.05)),
             ((-.08, .08, .05), (.08, .9, .18)), ((-.06, 0, -.18), (.2, .08, -.05)), ((-.06, 0, .05), (.2, .08, .18))]
# A car whose length lies along X with its nose (+X) toward Tripo's preview camera.
CAR = [((-2.1, .3, -.9), (2.1, 1.0, .9)), ((-1.0, 1.0, -.8), (.8, 1.5, .8))]
CRATE = [((-.5, 0, -.5), (.5, 1.0, .5))]
# An L-shaped sign: its silhouette from +X is the mirror image of the one from -X.
SIGN = [((-.05, 0, -.5), (.05, 2.0, -.3)), ((-.05, 0, -.5), (.05, .3, .5))]
TRIPO_SCALE = [.5, 0, 0, 0, 0, .5, 0, 0, 0, 0, .5, 0, 0, 0, 0, 1]


def preview_png(boxes: list[Box], camera: str, elevation: float = 15) -> bytes:
    """An RGBA 'rendered preview' of boxes seen from a DIRECTIONS key, like Tripo's."""
    from PIL import Image

    from bench_builder import glb_normalize

    triangles = np.concatenate([_box(*box)[_FACES] for box in boxes]).astype(float)
    mask = glb_normalize._render(triangles, camera, elevation)
    image = Image.new("RGBA", mask.shape[::-1], (0, 0, 0, 0))
    image.putalpha(Image.fromarray(mask.astype(np.uint8) * 255))
    stream = io.BytesIO()
    image.save(stream, "PNG")
    return stream.getvalue()
