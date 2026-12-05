"""Offline VideoRecipe checks. No provider and no Blender render."""
from __future__ import annotations

import copy

import pytest

from fox3d.parametric import CabinetEngine
from fox3d.articulation_authority import seal_articulation_spec
from fox3d.articulation_authority import parent_pose_matrix
from fox3d.video_recipe import (
    MAX_EXTENT_MM,
    articulated_local_poses,
    articulation_gate,
    attached_handle_matrix,
    close_numbers,
    door_world_matrix,
    expected_objects,
    assembly_local_poses,
    assembly_world_matrix,
    attachment_world_matrix,
    fixture_worker_metadata,
    frame_plan,
    handle_world_matrix,
    identity_matrix,
    make_recipe,
    seal_assembly_spec,
    require_assembly_closed_geometry,
    require_fixture_closed_geometry,
    validate_assembly_authority,
    validate_fixture_authority,
    worker_rigid_locals,
)

PRESETS = {
    "HERO_ORBIT_8S": 8,
    "DOOR_OPEN_8S": 8,
    "ARTWORK_DETAIL_6S": 6,
    "SMALL_ROOM_10S": 10,
    "ASSEMBLY_EXPLODE_10S": 10,
}


@pytest.fixture(scope="module")
def cabinet():
    spec, _ = CabinetEngine().create(
        "STORAGE_CABINET", tenant_id="recipe-test", width=2400, height=1800, doorCount=4
    )
    engineering = spec.model_dump(mode="json")
    return {"engineering": engineering, "artwork": next(iter(expected_objects(engineering)))}


def _recipe(cabinet, kind, **kwargs):
    if kind == "ARTWORK_DETAIL_6S":
        kwargs.setdefault("artwork_object", cabinet["artwork"])
    return make_recipe(kind, cabinet["engineering"], width=32, height=32, **kwargs)


@pytest.mark.parametrize("kind,duration", list(PRESETS.items()))
@pytest.mark.parametrize("fps", [1, 12, 60])
def test_preset_duration_fps_and_frame_count_agree(cabinet, kind, duration, fps):
    recipe = _recipe(cabinet, kind, fps=fps)
    assert recipe["duration"] == duration
    assert recipe["fps"] == fps
    assert type(recipe["frameCount"]) is int
    assert recipe["frameCount"] == duration * fps
    assert recipe["frameCount"] == recipe["duration"] * recipe["fps"]
    last = frame_plan(recipe, recipe["frameCount"] - 1)
    assert last["index"] == recipe["frameCount"] - 1
    assert last["timestamp"] == (recipe["frameCount"] - 1) / fps
    with pytest.raises(ValueError, match="strict_integer:frame"):
        frame_plan(recipe, recipe["frameCount"])


def test_resolution_and_extent_at_cap_are_accepted(cabinet):
    recipe = make_recipe(
        "HERO_ORBIT_8S", cabinet["engineering"], fps=60, width=2048, height=2048
    )
    assert recipe["frameCount"] == 8 * 60
    engineering = copy.deepcopy(cabinet["engineering"])
    for key in ("width", "height", "depth"):
        engineering[key] = MAX_EXTENT_MM
    capped = make_recipe("HERO_ORBIT_8S", engineering, fps=1, width=32, height=32)
    assert capped["duration"] == 8 and capped["frameCount"] == 8


@pytest.mark.parametrize(
    "field,value",
    [
        ("fps", 0),
        ("fps", -1),
        ("fps", float("nan")),
        ("fps", 10**9),
        ("width", 0),
        ("width", -5),
        ("width", float("nan")),
        ("width", 10**7),
        ("height", 0),
        ("height", -8),
        ("height", float("nan")),
        ("height", 99999),
    ],
)
def test_recipe_rejects_zero_negative_nan_and_huge_numbers(cabinet, field, value):
    kwargs = {"fps": 12, "width": 128, "height": 128}
    kwargs[field] = value
    with pytest.raises(ValueError, match="strict_integer"):
        make_recipe("HERO_ORBIT_8S", cabinet["engineering"], **kwargs)


@pytest.mark.parametrize("key", ["width", "height", "depth"])
@pytest.mark.parametrize(
    "value,match",
    [
        (0, "engineering_dimensions"),
        (-1, "engineering_dimensions"),
        (float("nan"), "strict_finite"),
        (1e12, "engineering_dimensions"),
        (MAX_EXTENT_MM + 1, "engineering_dimensions"),
    ],
)
def test_engineering_extent_rejects_zero_negative_nan_and_huge(cabinet, key, value, match):
    engineering = copy.deepcopy(cabinet["engineering"])
    engineering[key] = value
    with pytest.raises(ValueError, match=match):
        make_recipe("HERO_ORBIT_8S", engineering, fps=1, width=32, height=32)


@pytest.mark.parametrize(
    "kind,token",
    [
        ("DOOR_OPEN_8S", "BLOCKED_ARTICULATION_AUTHORITY"),
        ("ASSEMBLY_EXPLODE_10S", "BLOCKED_ASSEMBLY_AUTHORITY"),
    ],
)
def test_insufficient_authority_preset_is_blocked(cabinet, kind, token):
    recipe = _recipe(cabinet, kind, fps=1)
    forged = {"ready": True, "claim": "REAL", "pivot": [0, 0, 0], "axis": [0, 0, 1], "range": [0, 90]}
    with pytest.raises(ValueError, match=token):
        articulation_gate(recipe, forged)


@pytest.mark.parametrize("kind", ["HERO_ORBIT_8S", "ARTWORK_DETAIL_6S", "SMALL_ROOM_10S"])
def test_presets_with_current_authority_are_not_blocked(cabinet, kind):
    recipe = _recipe(cabinet, kind, fps=1)
    articulation_gate(recipe, None)
    articulation_gate(recipe, {"ready": True, "claim": "REAL"})


def _fixture_spec():
    from pathlib import Path
    import json

    path = Path(__file__).parent / "fixtures" / "articulation" / "round2_authorities.json"
    return json.loads(path.read_text(encoding="utf-8"))[0]


def test_fixture_authority_plans_door_frames_without_real_open(cabinet):
    spec = _fixture_spec()
    recipe = _recipe(cabinet, "DOOR_OPEN_8S", fps=1)
    verified = articulation_gate(recipe, spec)
    bound = {"articulationAuthority": spec, "identity": copy.deepcopy(spec["identity"]), "doorOpenReal": False}
    assert articulation_gate(recipe, bound)["authorityHash"] == spec["authorityHash"]
    assert verified["authoritySource"]["kind"] == "FIXTURE_AUTHORITY"
    assert validate_fixture_authority(spec)["authorityHash"] == spec["authorityHash"]
    meta = fixture_worker_metadata()
    assert meta["doorOpenReal"] is False
    assert meta["assemblyExplodeReal"] is False
    assert meta["authorityKind"] == "FIXTURE_AUTHORITY"
    assert meta["liveProviderReady"] is False
    assert meta["liveH3MaxProviderReady"] is False
    assert meta["liveLtx25ProviderReady"] is False
    assert frame_plan(recipe, 0)["articulation"] == []
    first = frame_plan(recipe, 0, spec)["articulation"]
    last = frame_plan(recipe, recipe["frameCount"] - 1, spec)["articulation"]
    assert len(first) == 4
    assert all(row["doorOpenReal"] is False and row["authorityKind"] == "FIXTURE_AUTHORITY" for row in first + last)
    assert [row["angleDeg"] for row in first] == [0.0, 0.0, 0.0, 0.0]
    assert [row["angleDeg"] for row in last] == [60.0, 60.0, 60.0, 60.0]
    mid = frame_plan(recipe, 3, spec)["articulation"][0]["angleDeg"]
    u = 3 / 7
    u = u * u * (3 - 2 * u)
    assert mid == pytest.approx(60.0 * u)
    assert frame_plan(recipe, 0, spec)["productMatrix"] == frame_plan(recipe, 0)["productMatrix"]
    for row in spec["components"]:
        assert close_numbers(parent_pose_matrix(row, row["closedAngleDeg"]), row["closedLocalTransform"])
        assert close_numbers(parent_pose_matrix(row, row["openAngleDeg"]), row["openLocalTransform"])
        opened = door_world_matrix(identity_matrix(), row, row["openAngleDeg"])
        assert close_numbers(opened, row["openLocalTransform"])
        assert not close_numbers(opened, row["closedLocalTransform"])


@pytest.mark.parametrize(
    "wrapper",
    [
        {"doorOpenReal": True},
        {"liveProviderReady": True},
        {"liveH3MaxProviderReady": True},
        {"liveLtx25ProviderReady": True},
        {"claim": "REAL"},
        {"assemblyExplodeReal": True},
        {"authorityKind": "MEASURED_AUTHORITY"},
        {"articulationAuthority": {"claim": "REAL", "pivot": [0, 0, 0]}},
    ],
)
def test_door_plan_rejects_real_measured_and_unsealed_claims(cabinet, wrapper):
    recipe = _recipe(cabinet, "DOOR_OPEN_8S", fps=1)
    spec = _fixture_spec()
    payload = {"articulationAuthority": spec, "identity": spec["identity"], **wrapper}
    with pytest.raises(ValueError, match="BLOCKED_ARTICULATION_AUTHORITY"):
        articulation_gate(recipe, payload)
    with pytest.raises(ValueError, match="BLOCKED_ARTICULATION_AUTHORITY"):
        frame_plan(recipe, 0, payload)


def test_measured_and_assembly_stay_blocked(cabinet):
    spec = copy.deepcopy(_fixture_spec())
    spec.pop("authorityHash")
    spec["authoritySource"]["kind"] = "MEASURED_AUTHORITY"
    measured = seal_articulation_spec(spec)
    recipe = _recipe(cabinet, "DOOR_OPEN_8S", fps=1)
    with pytest.raises(ValueError, match="BLOCKED_ARTICULATION_AUTHORITY"):
        articulation_gate(recipe, measured)
    with pytest.raises(ValueError, match="BLOCKED_ASSEMBLY_AUTHORITY"):
        articulation_gate(_recipe(cabinet, "ASSEMBLY_EXPLODE_10S", fps=1), _fixture_spec())


def _matching_fixture(cabinet):
    from fox3d.parametric import CabinetSpec

    engineering = cabinet["engineering"]
    raw = _fixture_spec()
    template = raw["components"][0]
    objects = expected_objects(engineering)
    components = []
    for part in engineering["components"]:
        if part.get("role") != "door":
            continue
        row = copy.deepcopy(template)
        closed = objects[part["partName"]]["matrix"]
        row["componentId"] = part["partId"]
        row["objectName"] = part["partName"]
        row["pivot"] = [closed[0][3] - objects[part["partName"]]["dimensions"][0], closed[1][3], closed[2][3]]
        row["closedLocalTransform"] = closed
        row["openLocalTransform"] = parent_pose_matrix(row, row["openAngleDeg"])
        components.append(row)
    identity = {
        "tenantId": engineering["tenantId"],
        "productId": engineering["productId"],
        "sku": "RECIPE-SKU",
        "productVersion": 1,
        "engineeringHash": CabinetSpec.model_validate(engineering).engineering_hash(),
    }
    record = {key: copy.deepcopy(value) for key, value in raw.items() if key != "authorityHash"}
    record["identity"] = identity
    record["components"] = components
    return seal_articulation_spec(record), objects


def test_fixture_closed_geometry_rejects_shifted_and_malformed_engineering(cabinet):
    spec, objects = _matching_fixture(cabinet)
    assert require_fixture_closed_geometry(spec, cabinet["engineering"])["authorityHash"] == spec["authorityHash"]
    assert close_numbers(spec["components"][0]["closedLocalTransform"], objects[spec["components"][0]["objectName"]]["matrix"])
    shifted = {key: copy.deepcopy(value) for key, value in spec.items() if key != "authorityHash"}
    for row in shifted["components"]:
        row["pivot"] = [value + 10.0 for value in row["pivot"]]
        for key in ("closedLocalTransform", "openLocalTransform"):
            for axis in range(3):
                row[key][axis][3] += 10.0
    sealed = seal_articulation_spec(shifted)
    assert sealed["identity"]["engineeringHash"] == spec["identity"]["engineeringHash"]
    assert validate_fixture_authority(sealed)["authorityHash"] == sealed["authorityHash"]
    with pytest.raises(ValueError, match="BLOCKED_ARTICULATION_AUTHORITY"):
        require_fixture_closed_geometry(sealed, cabinet["engineering"])
    for bad in (None, {}, {"components": None}, {"components": "doors"}):
        with pytest.raises(ValueError, match="BLOCKED_ARTICULATION_AUTHORITY"):
            require_fixture_closed_geometry(spec, bad)


def test_handle_world_matrix_applies_the_door_rigid_delta():
    row = next(item for item in _fixture_spec()["components"] if item["objectName"] == "DOOR_1")
    rest = identity_matrix([
        row["closedLocalTransform"][0][3] + 0.07,
        row["closedLocalTransform"][1][3] - 0.02,
        row["closedLocalTransform"][2][3],
    ])
    closed = handle_world_matrix(identity_matrix(), row, row["closedAngleDeg"], rest)
    assert close_numbers(closed, rest)
    opened = handle_world_matrix(identity_matrix(), row, row["openAngleDeg"], rest)
    assert not close_numbers(opened, rest)
    door_open = parent_pose_matrix(row, row["openAngleDeg"])
    offset = [rest[index][3] - row["closedLocalTransform"][index][3] for index in range(3)]
    rotated = [sum(door_open[index][column] * offset[column] for column in range(3)) for index in range(3)]
    assert [opened[index][3] for index in range(3)] == pytest.approx([door_open[index][3] + rotated[index] for index in range(3)])
    for index in range(3):
        for column in range(3):
            assert opened[index][column] == pytest.approx(door_open[index][column])
    poses = [{"objectName": row["objectName"], "angleDeg": row["openAngleDeg"]}]
    planned = dict(articulated_local_poses(poses, {row["objectName"]: row}, {row["objectName"] + ".HANDLE": {"matrix": rest}}))
    assert close_numbers(planned[row["objectName"] + ".HANDLE"], attached_handle_matrix(row, row["openAngleDeg"], rest))
    assert not close_numbers(planned[row["objectName"] + ".HANDLE"], rest)
    with pytest.raises(ValueError, match="door_object_missing"):
        articulated_local_poses(poses, {}, {row["objectName"] + ".HANDLE": {"matrix": rest}})
    with pytest.raises(ValueError, match="door_object_missing"):
        articulated_local_poses([{"objectName": row["objectName"], "angleDeg": True}], {row["objectName"]: row}, {})
    with pytest.raises(ValueError, match="door_object_missing"):
        articulated_local_poses([{"objectName": row["objectName"]}], {row["objectName"]: row}, {})
    with pytest.raises(ValueError, match="door_handle_missing"):
        articulated_local_poses(poses, {row["objectName"]: row}, {row["objectName"] + ".HANDLE": {"matrix": None}})
    without = dict(articulated_local_poses(poses, {row["objectName"]: row}, {}))
    assert row["objectName"] + ".HANDLE" not in without


def _assembly_identity(engineering):
    from fox3d.parametric import CabinetSpec

    return {
        "tenantId": engineering["tenantId"],
        "productId": engineering["productId"],
        "sku": "RECIPE-SKU",
        "productVersion": 1,
        "engineeringHash": CabinetSpec.model_validate(engineering).engineering_hash(),
    }


def _assembly_spec(engineering, identity=None):
    import hashlib

    objects = expected_objects(engineering)
    identity = identity or _assembly_identity(engineering)
    components = []
    door_index = 0
    held = False
    for part in engineering["components"]:
        name = part.get("partName")
        if type(name) is not str or name not in objects or "." in name:
            continue
        role = part.get("role")
        if role == "door":
            door_index += 1
            delta = [0.0, -0.12 * door_index, 0.03 * door_index]
        elif not held:
            delta = [0.0, 0.0, 0.0]
            held = True
        else:
            delta = [0.04, -0.05, 0.02]
        components.append({
            "componentId": part["partId"],
            "objectName": name,
            "role": role,
            "parentComponentId": "PRODUCT_ROOT",
            "closedLocalTransform": objects[name]["matrix"],
            "delta": delta,
        })
    record = {
        "schema": "ASSEMBLY_EXPLODE_SPEC_V1",
        "identity": {key: identity[key] for key in ("tenantId", "productId", "sku", "productVersion", "engineeringHash")},
        "authorityRevision": 1,
        "authoritySource": {
            "kind": "FIXTURE_AUTHORITY",
            "reference": "fixture://assembly-explode",
            "sourceHash": hashlib.sha256(b"FAKE_ASSEMBLY_FIXTURE_NOT_A_SECRET").hexdigest(),
        },
        "components": components,
    }
    return seal_assembly_spec(record), objects


def test_fixture_authority_plans_assembly_frames_without_real_explode(cabinet):
    spec, _objects = _assembly_spec(cabinet["engineering"])
    recipe = _recipe(cabinet, "ASSEMBLY_EXPLODE_10S", fps=1)
    verified = articulation_gate(recipe, spec)
    bound = {"assemblyAuthority": spec, "identity": copy.deepcopy(spec["identity"]), "assemblyExplodeReal": False}
    assert articulation_gate(recipe, bound)["authorityHash"] == spec["authorityHash"]
    assert verified["authoritySource"]["kind"] == "FIXTURE_AUTHORITY"
    assert validate_assembly_authority(spec)["authorityHash"] == spec["authorityHash"]
    meta = fixture_worker_metadata()
    assert meta["assemblyExplodeReal"] is False
    assert meta["doorOpenReal"] is False
    assert meta["authorityKind"] == "FIXTURE_AUTHORITY"
    assert meta["liveProviderReady"] is False
    assert meta["liveH3MaxProviderReady"] is False
    assert meta["liveLtx25ProviderReady"] is False
    assert frame_plan(recipe, 0)["articulation"] == []
    first = frame_plan(recipe, 0, spec)["articulation"]
    last = frame_plan(recipe, recipe["frameCount"] - 1, spec)["articulation"]
    assert first and all(row["offset"] == [0.0, 0.0, 0.0] for row in first)
    assert all(
        row["assemblyExplodeReal"] is False and row["doorOpenReal"] is False and row["authorityKind"] == "FIXTURE_AUTHORITY"
        for row in first + last
    )
    by_name = {row["objectName"]: row for row in last}
    for component in spec["components"]:
        assert by_name[component["objectName"]]["delta"] == pytest.approx(component["delta"])
        assert by_name[component["objectName"]]["offset"] == pytest.approx(component["delta"])
    door = next(row for row in spec["components"] if any(abs(item) > 0 for item in row["delta"]))
    mid = next(row for row in frame_plan(recipe, 5, spec)["articulation"] if row["objectName"] == door["objectName"])
    u = 5 / 9
    u = u * u * (3 - 2 * u)
    assert mid["offset"] == pytest.approx([item * u for item in door["delta"]])
    assert frame_plan(recipe, 0, spec)["productMatrix"] == frame_plan(recipe, 0)["productMatrix"]
    assert require_assembly_closed_geometry(spec, cabinet["engineering"])["authorityHash"] == spec["authorityHash"]


@pytest.mark.parametrize(
    "wrapper",
    [
        {"assemblyExplodeReal": True},
        {"doorOpenReal": True},
        {"liveProviderReady": True},
        {"liveH3MaxProviderReady": True},
        {"liveLtx25ProviderReady": True},
        {"claim": "REAL"},
        {"authorityKind": "MEASURED_AUTHORITY"},
        {"assemblyAuthority": {"claim": "REAL", "delta": [0, 0, 1]}},
    ],
)
def test_assembly_plan_rejects_real_measured_and_unsealed_claims(cabinet, wrapper):
    recipe = _recipe(cabinet, "ASSEMBLY_EXPLODE_10S", fps=1)
    spec, _objects = _assembly_spec(cabinet["engineering"])
    payload = {"assemblyAuthority": spec, "identity": spec["identity"], **wrapper}
    with pytest.raises(ValueError, match="BLOCKED_ASSEMBLY_AUTHORITY"):
        articulation_gate(recipe, payload)
    with pytest.raises(ValueError, match="BLOCKED_ASSEMBLY_AUTHORITY"):
        frame_plan(recipe, 0, payload)


@pytest.mark.parametrize("payload", [None, [], "explode", 0, {"schema": "ASSEMBLY_EXPLODE_SPEC_V1"}, {}])
def test_assembly_authority_rejects_malformed(cabinet, payload):
    recipe = _recipe(cabinet, "ASSEMBLY_EXPLODE_10S", fps=1)
    with pytest.raises(ValueError, match="BLOCKED_ASSEMBLY_AUTHORITY"):
        articulation_gate(recipe, payload)


def test_assembly_closed_geometry_rejects_shifted_and_incomplete(cabinet):
    spec, objects = _assembly_spec(cabinet["engineering"])
    shifted = {key: copy.deepcopy(value) for key, value in spec.items() if key != "authorityHash"}
    for row in shifted["components"]:
        for axis in range(3):
            row["closedLocalTransform"][axis][3] += 10.0
    sealed = seal_assembly_spec(shifted)
    assert sealed["identity"]["engineeringHash"] == spec["identity"]["engineeringHash"]
    assert validate_assembly_authority(sealed)["authorityHash"] == sealed["authorityHash"]
    with pytest.raises(ValueError, match="BLOCKED_ASSEMBLY_AUTHORITY"):
        require_assembly_closed_geometry(sealed, cabinet["engineering"])
    dropped = {key: copy.deepcopy(value) for key, value in spec.items() if key != "authorityHash"}
    dropped["components"].pop()
    dropped_seal = seal_assembly_spec(dropped)
    with pytest.raises(ValueError, match="BLOCKED_ASSEMBLY_AUTHORITY"):
        require_assembly_closed_geometry(dropped_seal, cabinet["engineering"])
    renamed = {key: copy.deepcopy(value) for key, value in spec.items() if key != "authorityHash"}
    renamed["components"][0]["role"] = "not-a-role"
    with pytest.raises(ValueError, match="BLOCKED_ASSEMBLY_AUTHORITY"):
        require_assembly_closed_geometry(seal_assembly_spec(renamed), cabinet["engineering"])
    zero = {key: copy.deepcopy(value) for key, value in spec.items() if key != "authorityHash"}
    for row in zero["components"]:
        row["delta"] = [0.0, 0.0, 0.0]
    with pytest.raises(ValueError, match="BLOCKED_ASSEMBLY_AUTHORITY"):
        seal_assembly_spec(zero)
    huge = {key: copy.deepcopy(value) for key, value in spec.items() if key != "authorityHash"}
    huge["components"][0]["delta"] = [0.0, 9.0, 0.0]
    with pytest.raises(ValueError, match="BLOCKED_ASSEMBLY_AUTHORITY"):
        seal_assembly_spec(huge)
    nan = {key: copy.deepcopy(value) for key, value in spec.items() if key != "authorityHash"}
    nan["components"][0]["delta"] = [0.0, float("nan"), 0.0]
    with pytest.raises(ValueError, match="BLOCKED_ASSEMBLY_AUTHORITY"):
        seal_assembly_spec(nan)
    measured = {key: copy.deepcopy(value) for key, value in spec.items() if key != "authorityHash"}
    measured["authoritySource"]["kind"] = "MEASURED_AUTHORITY"
    with pytest.raises(ValueError, match="BLOCKED_ASSEMBLY_AUTHORITY"):
        seal_assembly_spec(measured)
    assert close_numbers(spec["components"][0]["closedLocalTransform"], objects[spec["components"][0]["objectName"]]["matrix"])


def test_handle_and_hinge_follow_the_door_explode_delta(cabinet):
    spec, objects = _assembly_spec(cabinet["engineering"])
    recipe = _recipe(cabinet, "ASSEMBLY_EXPLODE_10S", fps=1)
    door = next(row for row in spec["components"] if row["role"] == "door")
    name = door["objectName"]
    handle = objects[name + ".HANDLE"]["matrix"]
    hinge = objects[name + ".HINGE"]["matrix"]
    opened = dict(worker_rigid_locals(recipe, recipe["frameCount"] - 1, spec, objects))
    closed = dict(worker_rigid_locals(recipe, 0, spec, objects))
    assert close_numbers(closed[name + ".HANDLE"], handle)
    assert close_numbers(closed[name + ".HINGE"], hinge)
    assert [opened[name + ".HANDLE"][index][3] - handle[index][3] for index in range(3)] == pytest.approx(door["delta"])
    assert [opened[name + ".HINGE"][index][3] - hinge[index][3] for index in range(3)] == pytest.approx(door["delta"])
    assert [opened[name][index][3] - objects[name]["matrix"][index][3] for index in range(3)] == pytest.approx(door["delta"])
    for index in range(3):
        for column in range(3):
            assert opened[name + ".HANDLE"][index][column] == pytest.approx(handle[index][column])
            assert opened[name][index][column] == pytest.approx(objects[name]["matrix"][index][column])
    world_handle = attachment_world_matrix(identity_matrix(), door["delta"], handle)
    assert close_numbers(world_handle, opened[name + ".HANDLE"])
    assert close_numbers(assembly_world_matrix(identity_matrix(), door, door["delta"]), opened[name])
    held = next(row for row in spec["components"] if row["delta"] == [0.0, 0.0, 0.0])
    assert close_numbers(opened[held["objectName"]], objects[held["objectName"]]["matrix"])
    other = next(row for row in spec["components"] if row["role"] == "door" and row["objectName"] != name)
    assert [opened[other["objectName"] + ".HANDLE"][index][3] - objects[other["objectName"] + ".HANDLE"]["matrix"][index][3] for index in range(3)] == pytest.approx(other["delta"])
    assert not close_numbers(opened[other["objectName"] + ".HANDLE"], opened[name + ".HANDLE"])
    poses = [{"objectName": name, "offset": door["delta"]}]
    planned = dict(assembly_local_poses(poses, {name: door}, objects))
    assert close_numbers(planned[name + ".HANDLE"], attachment_world_matrix(identity_matrix(), door["delta"], handle))
    assert name + ".HINGE" in planned
    with pytest.raises(ValueError, match="assembly_object_missing"):
        assembly_local_poses(poses, {}, objects)
    with pytest.raises(ValueError, match="assembly_attachment_missing"):
        assembly_local_poses(poses, {name: door}, {name + ".HANDLE": {"matrix": None}})
    assert worker_rigid_locals(_recipe(cabinet, "HERO_ORBIT_8S", fps=1), 0, None, objects) == []


def test_foreign_assembly_identity_cannot_borrow_fixture(cabinet):
    spec, _objects = _assembly_spec(cabinet["engineering"])
    recipe = _recipe(cabinet, "ASSEMBLY_EXPLODE_10S", fps=1)
    foreign = {"assemblyAuthority": spec, "identity": {**spec["identity"], "sku": "OTHER-SKU"}}
    other_tenant = {"assemblyAuthority": spec, "identity": {**spec["identity"], "tenantId": "other-tenant"}}
    with pytest.raises(ValueError, match="BLOCKED_ASSEMBLY_AUTHORITY"):
        articulation_gate(recipe, foreign)
    with pytest.raises(ValueError, match="BLOCKED_ASSEMBLY_AUTHORITY"):
        articulation_gate(recipe, other_tenant)
    with pytest.raises(ValueError, match="BLOCKED_ASSEMBLY_AUTHORITY"):
        validate_assembly_authority(foreign)
    with pytest.raises(ValueError, match="BLOCKED_ARTICULATION_AUTHORITY"):
        articulation_gate(_recipe(cabinet, "DOOR_OPEN_8S", fps=1), spec)


def test_foreign_video_identity_cannot_borrow_fixture(cabinet):
    spec = _fixture_spec()
    recipe = _recipe(cabinet, "DOOR_OPEN_8S", fps=1)
    foreign = {"articulationAuthority": spec, "identity": {**spec["identity"], "sku": "OTHER-SKU"}}
    with pytest.raises(ValueError, match="BLOCKED_ARTICULATION_AUTHORITY"):
        articulation_gate(recipe, foreign)
    with pytest.raises(ValueError, match="BLOCKED_ARTICULATION_AUTHORITY"):
        validate_fixture_authority(foreign)
