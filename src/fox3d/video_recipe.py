"""Deterministic camera recipes. No provider pixels or hinge guesses are authority."""
from __future__ import annotations

import copy
import importlib.util
import math
from pathlib import Path

from fox3d.articulation_authority import AuthorityBlocked, parent_pose_matrix, verify_articulation_spec
from fox3d.ids import stable_hash

DURATIONS = {"HERO_ORBIT_8S": 8, "DOOR_OPEN_8S": 8, "ARTWORK_DETAIL_6S": 6,
             "SMALL_ROOM_10S": 10, "ASSEMBLY_EXPLODE_10S": 10}
# Stdlib-only: the Blender worker imports this module. Same millimetre cap as CabinetSpec.
MAX_EXTENT_MM = 5000.0
ROLES = {"beauty": "png", "depth": "exr", "normal": "exr", "product_mask": "png",
         "artwork_mask": "png", "alpha": "png"}


def finite(value, name="number"):
    if type(value) not in (float, int) or not math.isfinite(value):
        raise ValueError(f"strict_finite:{name}")
    return float(value)


def require_extent(value, name):
    number = finite(value, name)
    if not 0 < number <= MAX_EXTENT_MM:
        raise ValueError("engineering_dimensions")
    return number


def integer(value, lo, hi, name):
    if type(value) is not int or not lo <= value <= hi:
        raise ValueError(f"strict_integer:{name}")
    return value


def vector(value, n=3):
    if type(value) is not list or len(value) != n:
        raise ValueError("vector_shape")
    return [finite(v) for v in value]


def identity_matrix(location=None):
    loc = location or [0., 0., 0.]
    return [[1., 0., 0., loc[0]], [0., 1., 0., loc[1]],
            [0., 0., 1., loc[2]], [0., 0., 0., 1.]]


def camera_matrix(location, target):
    def norm(a):
        length = math.sqrt(sum(v*v for v in a))
        if length < 1e-9:
            raise ValueError("degenerate_camera")
        return [v/length for v in a]
    def cross(a, b):
        return [a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0]]
    z = norm([a-b for a, b in zip(location, target)])
    x = norm(cross([0., 0., 1.], z)); y = cross(z, x)
    return [[x[i], y[i], z[i], location[i]] for i in range(3)] + [[0., 0., 0., 1.]]


def compose_transform(parent, local):
    """Rigid product of two 4x4 row-major matrices. Parent coordinates map into world."""
    if type(parent) is not list or type(local) is not list or len(parent) != 4 or len(local) != 4:
        raise ValueError("transform_shape")
    return [[sum(parent[i][k]*local[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def close_numbers(actual, expected, tolerance=2e-5):
    if isinstance(expected, list):
        return type(actual) is list and len(actual) == len(expected) and all(
            close_numbers(a, b, tolerance) for a, b in zip(actual, expected))
    try:
        return abs(finite(actual)-finite(expected)) <= tolerance
    except (ValueError, TypeError):
        return False


def expected_objects(engineering):
    """Execute the existing geometry interpreter with a data-only box sink.

    This is pre-worker authority, independently derived from frozen CabinetSpec.
    It preserves existing main's rendering conventions without redefining mm truth.
    """
    for key in ("width", "height", "depth"):
        require_extent(engineering[key], key)
    for part in engineering["components"]:
        for key in ("length", "width", "thickness"):
            if key in part:
                finite(part[key], key)
        for key in ("location", "size"):
            if key in part:
                vector(part[key])
    script = Path(__file__).resolve().parents[2] / "scripts/blender_job.py"
    spec = importlib.util.spec_from_file_location("_video_geometry_authority", script)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    def box(name, size, location, material=None):
        return {"matrix": identity_matrix(location), "dimensions": [v/2 for v in size],
                "vertices": 8, "polygons": 6}
    module._add_box = box
    return module.add_cabinet_parts(copy.deepcopy(engineering))


def scene_context_objects(recipe):
    """Expected room context, derived only from SceneRecipe; never product parts."""
    room=recipe['scene']['room']
    if not room: return {}
    def obj(dimensions,location,vertices,polygons):
        matrix=identity_matrix()
        for i in range(3):matrix[i][3]=location[i]
        return {'matrix':matrix,'dimensions':dimensions,'vertices':vertices,'polygons':polygons,
                'passIndex':2,'materialIndices':[0]}
    return {'VideoRoomFloor':obj([room['width'],room['width'],0.],[0.,0.,-.01],4,1),
            'VideoRoomBack':obj([room['width'],.02,room['height']],[0.,room['depth']/2,room['height']/2],8,6)}


def make_recipe(kind, engineering, *, fps=12, width=128, height=128, artwork_object=None):
    if kind not in DURATIONS:
        raise ValueError("unknown_video_recipe")
    integer(fps, 1, 60, "fps"); integer(width, 32, 2048, "width"); integer(height, 32, 2048, "height")
    dimensions = [require_extent(engineering[k], k)/1000 for k in ("width", "depth", "height")]
    radius = max(dimensions)*2.5
    target = [0., 0., dimensions[2]*.5]
    angles = [-35., 35.] if kind != "ARTWORK_DETAIL_6S" else [-8., 8.]
    if kind == "ARTWORK_DETAIL_6S":
        objects=expected_objects(engineering)
        if artwork_object not in objects:raise ValueError("detail_artwork_surface_required")
        obj=objects[artwork_object]
        target=[row[3] for row in obj["matrix"][:3]]
        radius=max(obj["dimensions"])*3.
    camera = {"version": 1, "interpolation": "SMOOTHSTEP_ANGLE_DOLLY", "up": "+Z", "forward": "-Z",
              "lookAt": target, "focalLengthMm": 45., "sensorWidthMm": 36., "sensorFit": "HORIZONTAL",
              "clipStart": .01, "clipEnd": 100., "pixelAspect": [1., 1.],
              "keyframes": [{"t": 0., "angleDeg": angles[0], "radius": radius, "elevation": dimensions[2]*.72},
                            {"t": (DURATIONS[kind]*fps-1)/fps, "angleDeg": angles[1], "radius": radius*.94, "elevation": dimensions[2]*.72}]}
    scene = {"version": 1, "lighting": "EXISTING_CABINET_THREE_POINT", "worldColor": [.18, .18, .18],
             "worldStrength": .3, "transparent": True, "samples": 4, "engine": "CYCLES",
             "groundVisible": False, "colorManagement": "Standard", "geometryUnit": "METRE",
             "exposure": -1.5,
             "depthEncoding": "LINEAR_METRES_FLOAT32_EXR", "normalEncoding": "WORLD_XYZ_FLOAT32_EXR"}
    scene["room"] = {"width":max(dimensions)*6.,"depth":max(dimensions)*5.,"height":dimensions[2]*1.5} if kind=="SMALL_ROOM_10S" else None
    z=max(dimensions[2]*1.6,.8)
    scene["lights"]=[{"name":"Light.Key","type":"AREA","location":[1.4,-1.6,z],"energy":400.,"color":[1.,.98,.94]},
                     {"name":"Light.Fill","type":"AREA","location":[-1.6,-.9,z*.8],"energy":120.,"color":[.9,.95,1.]},
                     {"name":"Light.Rim","type":"SPOT","location":[.1,1.8,z],"energy":220.,"color":[1.,1.,1.]}]
    if scene["room"]:scene["transparent"]=False
    result = {"recipeId": kind, "version": 1, "duration": DURATIONS[kind], "fps": fps,
              "width": width, "height": height, "frameCount": DURATIONS[kind]*fps,
              "timestampConvention": "ZERO_BASED_FRAME_START_SECONDS_LAST_POSE_HELD_TO_DURATION",
              "camera": camera, "scene": scene,
              "productTimeline": [{"t": 0., "matrix": identity_matrix()},
                                  {"t": float(DURATIONS[kind]), "matrix": identity_matrix()}],
              "articulationTimeline": [], "cameraRecipeHash": stable_hash(camera), "sceneRecipeHash": stable_hash(scene)}
    result["detailObject"]=artwork_object if kind=="ARTWORK_DETAIL_6S" else None
    result["videoRecipeHash"] = stable_hash(result)
    return result


def validate_recipe(recipe, engineering):
    expected = make_recipe(recipe["recipeId"], engineering, fps=recipe["fps"], width=recipe["width"], height=recipe["height"],artwork_object=recipe.get("detailObject"))
    # Numeric coercion must not make a bool, string or NaN compare equal.
    def strict_types(a, b):
        if type(a) is not type(b):
            return False
        if isinstance(b, dict):
            return a.keys() == b.keys() and all(strict_types(a[k], b[k]) for k in b)
        if isinstance(b, list):
            return len(a) == len(b) and all(strict_types(x, y) for x, y in zip(a, b))
        return a == b
    if not strict_types(recipe, expected):
        raise ValueError("recipe_semantics_or_hash")


def _reject_real_door_claim(value):
    if type(value) is not dict:
        return
    if value.get("doorOpenReal") is True or value.get("liveProviderReady") is True:
        raise ValueError("BLOCKED_ARTICULATION_AUTHORITY")
    if value.get("liveH3MaxProviderReady") is True or value.get("liveLtx25ProviderReady") is True:
        raise ValueError("BLOCKED_ARTICULATION_AUTHORITY")
    if value.get("claim") == "REAL":
        raise ValueError("BLOCKED_ARTICULATION_AUTHORITY")
    kind = value.get("authorityKind")
    if type(kind) is str and kind != "FIXTURE_AUTHORITY":
        raise ValueError("BLOCKED_ARTICULATION_AUTHORITY")


def _fixture_record(authority):
    if authority.get("schema") == "ARTICULATION_SPEC_V1":
        return authority
    record = authority.get("articulationAuthority")
    if type(record) is dict and record.get("schema") == "ARTICULATION_SPEC_V1":
        return record
    return None


def validate_fixture_authority(authority):
    """Accept one sealed synthetic FIXTURE spec. Measured or real-door claims fail closed.

    A ready flag, pivot guess, or live-provider bit cannot opt in. The returned
    snapshot is planning authority only: doorOpenReal stays false.
    """
    if type(authority) is not dict:
        raise ValueError("BLOCKED_ARTICULATION_AUTHORITY")
    _reject_real_door_claim(authority)
    record = _fixture_record(authority)
    if type(record) is not dict:
        raise ValueError("BLOCKED_ARTICULATION_AUTHORITY")
    _reject_real_door_claim(record)
    try:
        verified = verify_articulation_spec(copy.deepcopy(record))
    except AuthorityBlocked as exc:
        raise ValueError("BLOCKED_ARTICULATION_AUTHORITY") from exc
    if verified["authoritySource"]["kind"] != "FIXTURE_AUTHORITY":
        raise ValueError("BLOCKED_ARTICULATION_AUTHORITY")
    if authority.get("schema") != "ARTICULATION_SPEC_V1":
        ident = authority.get("identity")
        if type(ident) is not dict:
            raise ValueError("BLOCKED_ARTICULATION_AUTHORITY")
        spec = verified["identity"]
        for key in ("tenantId", "productId", "sku", "productVersion", "engineeringHash"):
            if ident.get(key) != spec[key]:
                raise ValueError("BLOCKED_ARTICULATION_AUTHORITY")
    return verified


def require_fixture_closed_geometry(spec, engineering):
    """Closed fixture doors must be the frozen engineering objects, not a resealed pose.

    Matching tenant, sku and engineeringHash is not enough. Translating every pivot
    and closed/open transform, then resealing, keeps that hash and still moves frame zero.
    """
    if type(spec) is not dict or type(engineering) is not dict:
        raise ValueError("BLOCKED_ARTICULATION_AUTHORITY")
    parts = engineering.get("components")
    if type(parts) is not list:
        raise ValueError("BLOCKED_ARTICULATION_AUTHORITY")
    doors = {}
    for part in parts:
        if type(part) is not dict or part.get("role") != "door":
            continue
        name = part.get("partName")
        part_id = part.get("partId")
        if type(name) is not str or not name or type(part_id) is not str or not part_id or name in doors:
            raise ValueError("BLOCKED_ARTICULATION_AUTHORITY")
        doors[name] = part_id
    rows = spec.get("components")
    if type(rows) is not list or len(rows) != len(doors) or not doors:
        raise ValueError("BLOCKED_ARTICULATION_AUTHORITY")
    objects = expected_objects(engineering)
    seen = set()
    for row in rows:
        if type(row) is not dict:
            raise ValueError("BLOCKED_ARTICULATION_AUTHORITY")
        name = row.get("objectName")
        if name not in doors or name in seen or row.get("componentId") != doors[name] or row.get("role") != "door":
            raise ValueError("BLOCKED_ARTICULATION_AUTHORITY")
        rest = objects.get(name)
        matrix = rest.get("matrix") if type(rest) is dict else None
        if not close_numbers(row.get("closedLocalTransform"), matrix):
            raise ValueError("BLOCKED_ARTICULATION_AUTHORITY")
        seen.add(name)
    if seen != set(doors):
        raise ValueError("BLOCKED_ARTICULATION_AUTHORITY")
    return spec


def _door_poses(recipe, index, spec):
    u = index/max(1, recipe["frameCount"]-1)
    u = u*u*(3-2*u)
    poses = []
    for row in sorted(spec["components"], key=lambda item: item["componentId"]):
        angle = row["closedAngleDeg"]*(1-u)+row["openAngleDeg"]*u
        poses.append({
            "componentId": row["componentId"], "objectName": row["objectName"],
            "parentComponentId": row["parentComponentId"], "angleDeg": angle,
            "closedAngleDeg": row["closedAngleDeg"], "openAngleDeg": row["openAngleDeg"],
            "pivot": list(row["pivot"]), "axis": list(row["axis"]),
            "authorityKind": "FIXTURE_AUTHORITY", "doorOpenReal": False,
        })
    return poses


def door_world_matrix(product_matrix, row, angle_deg):
    """World matrix of one door: product root times the authority parent-local pose."""
    return compose_transform(product_matrix, parent_pose_matrix(row, angle_deg))


def _matrix_copy(value):
    if type(value) is not list or len(value) != 4 or any(type(row) is not list or len(row) != 4 for row in value):
        raise ValueError("transform_shape")
    return [[float(item) for item in row] for row in value]


def _invert_rigid(matrix):
    """Inverse of a rigid row-major 4x4. Rotation is transposed."""
    copied = _matrix_copy(matrix)
    inverse = [[copied[column][row] for column in range(3)] + [0.0] for row in range(3)]
    translation = [copied[row][3] for row in range(3)]
    for row in range(3):
        inverse[row][3] = -sum(inverse[row][column] * translation[column] for column in range(3))
    inverse.append([0.0, 0.0, 0.0, 1.0])
    return inverse


def attached_handle_matrix(row, angle_deg, handle_rest):
    """Parent-local handle pose: the door's rigid delta applied to the closed handle."""
    if close_numbers(angle_deg, row["closedAngleDeg"]):
        return _matrix_copy(handle_rest)
    closed = parent_pose_matrix(row, row["closedAngleDeg"])
    posed = parent_pose_matrix(row, angle_deg)
    return compose_transform(compose_transform(posed, _invert_rigid(closed)), handle_rest)


def handle_world_matrix(product_matrix, row, angle_deg, handle_rest):
    """World matrix of `<door>.HANDLE` after the authorized door motion."""
    return compose_transform(product_matrix, attached_handle_matrix(row, angle_deg, handle_rest))


def articulated_local_poses(poses, components, rests):
    """Parent-local matrices for each authorized door and its attached handle."""
    if type(poses) is not list or type(components) is not dict or type(rests) is not dict:
        raise ValueError("door_object_missing")
    planned = []
    for pose in poses:
        if type(pose) is not dict:
            raise ValueError("door_object_missing")
        name = pose.get("objectName")
        row = components.get(name)
        angle = pose.get("angleDeg")
        if type(name) is not str or type(row) is not dict or row.get("parentComponentId") != "PRODUCT_ROOT":
            raise ValueError("door_object_missing")
        if type(angle) not in (int, float) or type(angle) is bool:
            raise ValueError("door_object_missing")
        planned.append((name, parent_pose_matrix(row, angle)))
        handle_name = name + ".HANDLE"
        if handle_name not in rests:
            continue
        record = rests.get(handle_name)
        rest = record.get("matrix") if type(record) is dict else None
        if type(rest) is not list:
            raise ValueError("door_handle_missing")
        planned.append((handle_name, attached_handle_matrix(row, angle, rest)))
    return planned


def articulation_matches(actual, expected):
    if type(actual) is not list or len(actual) != len(expected):
        return False
    for got, want in zip(actual, expected):
        if type(got) is not dict or set(got) != set(want):
            return False
        for key, value in want.items():
            if key in ("angleDeg", "closedAngleDeg", "openAngleDeg", "pivot", "axis"):
                if not close_numbers(got[key], value):
                    return False
            elif got[key] != value:
                return False
    return True


def frame_plan(recipe, index, authority=None):
    integer(index, 0, recipe["frameCount"]-1, "frame")
    u = index/max(1, recipe["frameCount"]-1); u = u*u*(3-2*u)
    a, b = recipe["camera"]["keyframes"]
    mix = lambda k: a[k]*(1-u)+b[k]*u
    angle = math.radians(mix("angleDeg")); radius = mix("radius")
    location = [recipe["camera"]["lookAt"][0]+radius*math.sin(angle), recipe["camera"]["lookAt"][1]-radius*math.cos(angle), mix("elevation")]
    lens = recipe["camera"]["focalLengthMm"]; sensor = recipe["camera"]["sensorWidthMm"]
    f = recipe["width"]*lens/sensor
    articulation = []
    if recipe["recipeId"] == "DOOR_OPEN_8S" and authority is not None:
        articulation = _door_poses(recipe, index, validate_fixture_authority(authority))
    return {"index": index, "timestamp": index/recipe["fps"], "location": location,
            "cameraMatrix": camera_matrix(location, recipe["camera"]["lookAt"]),
            "intrinsics": [[f, 0., recipe["width"]/2], [0., f, recipe["height"]/2], [0., 0., 1.]],
            "productMatrix": identity_matrix(), "articulation": articulation}


def fixture_worker_metadata():
    """Worker/manifest marks for a fixture door plan. Never a real or live claim."""
    return {"doorOpenReal": False, "authorityKind": "FIXTURE_AUTHORITY", "liveProviderReady": False,
            "liveH3MaxProviderReady": False, "liveLtx25ProviderReady": False}


def articulation_gate(recipe, authority):
    # Assembly motion still has no independent authority. A guessed pivot, axis,
    # ready flag, or REAL claim cannot opt in. DOOR_OPEN_8S plans only from a
    # sealed synthetic FIXTURE spec; that plan is not a measured door open.
    if recipe["recipeId"] == "ASSEMBLY_EXPLODE_10S":
        raise ValueError("BLOCKED_ASSEMBLY_AUTHORITY")
    if recipe["recipeId"] == "DOOR_OPEN_8S":
        return validate_fixture_authority(authority)
    return None
