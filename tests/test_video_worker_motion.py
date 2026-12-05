"""Worker motion contract. No Blender process and no live provider."""
from __future__ import annotations

from pathlib import Path

import pytest

from fox3d.parametric import CabinetEngine
from fox3d.video_recipe import (
    close_numbers,
    compose_transform,
    fixture_worker_metadata,
    identity_matrix,
    make_recipe,
    worker_rigid_locals,
)
from test_video_recipe import _assembly_spec


@pytest.fixture(scope="module")
def cabinet():
    spec, _ = CabinetEngine().create(
        "STORAGE_CABINET", tenant_id="worker-motion", width=2400, height=1800, doorCount=4
    )
    return spec.model_dump(mode="json")


def test_worker_script_keys_assembly_and_door_from_the_same_rigid_plan():
    source = Path(__file__).resolve().parents[1].joinpath("scripts", "blender_video_job.py").read_text(encoding="utf-8")
    assert "pairs = worker_rigid_locals(" in source
    assert "ASSEMBLY_EXPLODE_10S" in source
    assert "apply_rigid_keyframes(" in source
    assert "fixture_worker_metadata()" in source
    assert "assembly_attachment_pose_not_applied" in source
    assert "door_pose_not_applied" in source


def test_worker_plan_carries_handle_and_hinge_by_the_door_delta(cabinet):
    spec, objects = _assembly_spec(cabinet)
    recipe = make_recipe("ASSEMBLY_EXPLODE_10S", cabinet, fps=1, width=32, height=32)
    door = next(row for row in spec["components"] if row["role"] == "door")
    name = door["objectName"]
    opened = dict(worker_rigid_locals(recipe, recipe["frameCount"] - 1, spec, objects))
    root = identity_matrix()
    for attached in (name, name + ".HANDLE", name + ".HINGE"):
        world = compose_transform(root, opened[attached])
        delta = [world[index][3] - objects[attached]["matrix"][index][3] for index in range(3)]
        assert delta == pytest.approx(door["delta"])
        assert close_numbers(world, opened[attached])
    meta = fixture_worker_metadata()
    assert meta["assemblyExplodeReal"] is False
    assert meta["doorOpenReal"] is False
    assert meta["authorityKind"] == "FIXTURE_AUTHORITY"
    assert meta["liveProviderReady"] is False
    assert meta["liveH3MaxProviderReady"] is False
    assert meta["liveLtx25ProviderReady"] is False
    assert worker_rigid_locals(make_recipe("HERO_ORBIT_8S", cabinet, fps=1, width=32, height=32), 0, None, objects) == []
