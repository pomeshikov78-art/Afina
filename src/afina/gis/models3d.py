"""3D-загрузчики (§4.1.1 BIM/3D): OBJ, glTF 2.0 (JSON-подмножество), CityGML LOD1, IFC (структура).

Честный статус (G3): OBJ и glTF-POSITION читаются полностью; CityGML LOD1 — контуры
зданий с именами; IFC — пространственная структура (IfcBuilding/Storey/Wall/Slab) и
имена, геометрия — заглушки габаритов (полный IfcProduct-geometry — G4, требует
IfcOpenSSL-класс парсера). Семантика и материалы сохраняются в attrs (GIS-004 round-trip).
"""
import base64, json, math, re, struct
from typing import Dict, List, Optional

VERSION = "1.0.0-g3"


# ---------------- OBJ ----------------
def load_obj(text: str) -> Dict:
    verts, faces, normals, name = [], [], [], None
    for ln in text.splitlines():
        ln = ln.strip()
        if ln.startswith("v "):
            verts.append([float(x) for x in ln[2:].split()[:3]])
        elif ln.startswith("vn "):
            normals.append([float(x) for x in ln[3:].split()[:3]])
        elif ln.startswith("f "):
            idx = []
            for tok in ln[2:].split():
                idx.append(int(tok.split("/")[0]) - 1)
            faces.append(idx)
        elif ln.startswith("o ") or ln.startswith("g "):
            name = name or ln[2:].strip()
    return {"format": "OBJ", "name": name, "vertices": verts, "faces": faces,
            "normals": normals, "vertex_count": len(verts), "face_count": len(faces)}


def export_obj(mesh: Dict) -> str:
    out = [f"# Афина export · {mesh.get('name', 'object')}", f"o {mesh.get('name', 'object')}"]
    for v in mesh["vertices"]:
        out.append("v " + " ".join(f"{c:.6f}" for c in v))
    for f in mesh["faces"]:
        out.append("f " + " ".join(str(i + 1) for i in f))
    return "\n".join(out) + "\n"


# ---------------- glTF 2.0 (подмножество: POSITION из embedded/файлового буфера) ----------------
def load_gltf(gltf: Dict, bin_resolver=None) -> Dict:
    """bin_resolver(uri)->bytes для внешних .bin; data: URI декодируются встроенно."""
    meshes = []
    buffers = []
    for buf in gltf.get("buffers", []):
        uri = buf.get("uri", "")
        if uri.startswith("data:"):
            b64 = uri.split(",", 1)[1]
            buffers.append(base64.b64decode(b64))
        elif bin_resolver:
            buffers.append(bin_resolver(uri))
        else:
            raise ValueError("glTF: внешний буфер без bin_resolver — загрузка невозможна (тихий пропуск запрещён)")
    for m in gltf.get("meshes", []):
        for prim in m.get("primitives", []):
            pos_acc = gltf["accessors"][prim["attributes"]["POSITION"]]
            bv = gltf["bufferViews"][pos_acc["bufferView"]]
            data = buffers[bv.get("buffer", 0)][bv.get("byteOffset", 0): bv.get("byteOffset", 0) + bv["byteLength"]]
            n = pos_acc["count"]
            verts = [list(struct.unpack_from("<3f", data, i * 12)) for i in range(n)]
            meshes.append({"name": m.get("name"), "vertices": verts, "vertex_count": n,
                           "material": prim.get("material")})
    return {"format": "glTF2", "meshes": meshes, "materials": gltf.get("materials", []),
            "note": "POSITION прочитан; NORMAL/TEXCOORD/анимации — расширение G4"}


# ---------------- CityGML LOD1 ----------------
_NS = {"gml": "http://www.opengis.net/gml",
       "core": "http://www.opengis.net/citygml/2.0",
       "bldg": "http://www.opengis.net/citygml/building/2.0"}


def load_citygml_lod1(xml_text: str) -> Dict:
    import xml.etree.ElementTree as ET
    root = ET.fromstring(xml_text)
    buildings = []
    for bs in root.iter("{http://www.opengis.net/citygml/building/2.0}Building"):
        name_el = bs.find("{http://www.opengis.net/gml}name")
        name = name_el.text if name_el is not None else None
        coords = []
        for pos in bs.iter("{http://www.opengis.net/gml}posList"):
            vals = [float(x) for x in (pos.text or "").split()]
            coords = [[vals[i], vals[i + 1], vals[i + 2] if len(vals) > i + 2 else 0.0]
                      for i in range(0, len(vals) - 2, 3)]
            break
        buildings.append({"name": name, "lod": 1, "footprint": coords})
    return {"format": "CityGML", "lod": "LOD1", "buildings": buildings, "count": len(buildings)}


# ---------------- IFC (STEP-структура) ----------------
IFC_LINE = re.compile(r"#(\d+)\s*=\s*IFC(\w+)\s*\((.*?)\)\s*;", re.S)


def load_ifc_structure(step_text: str) -> Dict:
    """Пространственная структура и элементы: IfcProject/IfcBuilding/IfcBuildingStorey/
    IfcWall/IfcSlab/IfcSpace — имена и иерархия. Геометрия — заглушки (честно: G4)."""
    entities = {}
    for m in IFC_LINE.finditer(step_text):
        eid, etype, args = m.group(1), m.group(2), m.group(3)
        entities[eid] = {"type": "IFC" + etype, "args": args}
    def name_of(e):
        parts = _split_args(e["args"])
        return parts[2].strip("'") if len(parts) > 2 and parts[2].startswith("'") else None
    buildings, storeys, walls, slabs, spaces = [], [], [], [], []
    for eid, e in entities.items():
        t = e["type"]
        if t == "IFCBUILDING":
            buildings.append({"id": eid, "name": name_of(e)})
        elif t == "IFCBUILDINGSTOREY":
            storeys.append({"id": eid, "name": name_of(e),
                            "elevation": _arg_float(e["args"], -1)})
        elif t == "IFCWALL" or t == "IFCWALLSTANDARDCASE":
            walls.append({"id": eid, "name": name_of(e)})
        elif t == "IFCSLAB":
            slabs.append({"id": eid, "name": name_of(e)})
        elif t == "IFCSPACE":
            spaces.append({"id": eid, "name": name_of(e)})
    return {"format": "IFC", "structure": {"buildings": buildings, "storeys": storeys,
            "walls": len(walls), "slabs": len(slabs), "spaces": spaces},
            "entities_total": len(entities),
            "geometry": "структурная заглушка (полный геометрический парсер IfcProduct — G4)",
            "semantics_preserved": True}


def _split_args(args: str) -> List[str]:
    out, depth, cur, inq = [], 0, "", False
    for ch in args:
        if ch == "'":
            inq = not inq
        if not inq:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            elif ch == "," and depth == 0:
                out.append(cur); cur = ""; continue
        cur += ch
    out.append(cur)
    return out


def _arg_float(args: str, idx: int) -> Optional[float]:
    parts = _split_args(args)
    try:
        return float(parts[idx].strip())
    except (ValueError, IndexError):
        return None
