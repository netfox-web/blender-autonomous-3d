"""Frame manifest and sealed pre-worker authority on existing Platform/DAM ports."""
from __future__ import annotations
import copy
import json
import re
from dataclasses import asdict
from pathlib import Path

from fox3d.artwork import decode_png_rgb, placement_payload, png_size
from fox3d.ids import new_id, sha256_bytes, stable_hash
from fox3d.product_truth import derive_canonical_expected_identity, validate_product_truth_render_pack, validate_frozen_authority_semantics
from fox3d.video_recipe import ROLES, expected_objects, make_recipe, validate_recipe, frame_plan, close_numbers, articulation_gate, articulation_matches, integer,finite, scene_context_objects, fixture_worker_metadata, validate_fixture_authority, require_fixture_closed_geometry, door_world_matrix, handle_world_matrix, validate_assembly_authority, require_assembly_closed_geometry, assembly_world_matrix, attachment_world_matrix


def write_json(path, value):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, sort_keys=True, indent=2, allow_nan=False, default=str)+"\n", encoding="utf-8")


def safe_id(value):
    if type(value) is not str or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", value) or value in (".", ".."):
        raise ValueError("unsafe_identity")
    return value


def freeze_authority(plat, source, *, sku, product_version, instruction_sha, code_sha, generation_id,
                     kind="HERO_ORBIT_8S", fps=12, width=128, height=128, allow_mock=False,
                     code_tree_clean=False,development_only=True, fixture_authority=None):
    if type(code_tree_clean) is not bool or type(development_only) is not bool:raise ValueError("strict_evidence_flags")
    for v in (sku, generation_id): safe_id(v)
    integer(product_version, 1, 1000000, "product_version")
    for v in (instruction_sha, code_sha):
        if type(v) is not str or not re.fullmatch(r"[0-9a-f]{40}", v): raise ValueError("commit_identity")
    frozen = copy.deepcopy(source["frozenAuthorityContext"])
    if validate_frozen_authority_semantics(frozen): raise ValueError("source_frozen_semantics")
    canonical = derive_canonical_expected_identity(plat, tenant_id=frozen["tenant_id"], placement=frozen["placement"],
                engineering=frozen["engineering"], camera=frozen["camera"], scene=frozen["scene"], view_recipes=frozen["view_recipes"], strict=True)
    if canonical.get("canonicalAuthorityValid") is not True: raise ValueError("source_canonical_authority")
    pack = source["pack"]
    if product_version != pack.get("version") or frozen["engineering"].get("tenantId") != frozen["tenant_id"]:
        raise ValueError("source_tenant_or_product_version")
    failures = validate_product_truth_render_pack(pack, expected_identity=canonical, plat=plat)
    if failures: raise ValueError("source_pack:"+",".join(failures))
    mock = pack.get("usedMock") is not False or pack.get("productTruthRenderPackReady") is not True
    if mock and not allow_mock: raise ValueError("BLOCKED_REAL_PRODUCT_TRUTH")
    engineering = frozen["engineering"]
    recipe = make_recipe(kind, engineering, fps=fps, width=width, height=height,artwork_object=canonical["objectName"])
    tenant = safe_id(frozen["tenant_id"])
    identity = {k: canonical[k] for k in ("engineeringHash", "artworkHash", "artworkId", "artworkSha256", "placementHash", "placementId", "finalUvHash", "surfaceHash", "componentId", "objectName")}
    identity.update(tenantId=tenant, sku=sku, productId=engineering["productId"], productVersion=product_version,
                    artworkVersion=plat.artwork.artworks[canonical["artworkId"]].get("version", 1),
                    productTruthHash=stable_hash(pack), productTruthGeneration=pack["renderPackId"],
                    cameraRecipeHash=recipe["cameraRecipeHash"], sceneRecipeHash=recipe["sceneRecipeHash"], videoRecipeHash=recipe["videoRecipeHash"])
    try:
        source_artwork = copy.deepcopy(plat.artwork.require_artwork(canonical["artworkId"], tenant_id=tenant))
    except Exception as exc:
        raise ValueError("source_artwork") from exc
    if _verified_artwork_hash(source_artwork) != canonical.get("artworkHash"):
        raise ValueError("source_artwork")
    if type(frozen.get("placement")) is not dict or stable_hash(placement_payload(frozen["placement"])) != canonical.get("placementHash"):
        raise ValueError("source_placement")
    payload = plat.artwork.blender_job_payload(tenant_id=tenant, engineering=engineering, placement_ids=[canonical["placementId"]])
    articulation = None
    if fixture_authority is not None:
        if kind == "DOOR_OPEN_8S":
            verified = validate_fixture_authority(fixture_authority)
            validate_fixture_authority({"articulationAuthority": verified, "identity": identity, "doorOpenReal": False,
                                        "assemblyExplodeReal": False, "liveProviderReady": False,
                                        "authorityKind": "FIXTURE_AUTHORITY"})
            require_fixture_closed_geometry(verified, engineering)
            articulation = verified
        elif kind == "ASSEMBLY_EXPLODE_10S":
            verified = validate_assembly_authority(fixture_authority)
            validate_assembly_authority({"assemblyAuthority": verified, "identity": identity, "doorOpenReal": False,
                                         "assemblyExplodeReal": False, "liveProviderReady": False,
                                         "authorityKind": "FIXTURE_AUTHORITY"})
            require_assembly_closed_geometry(verified, engineering)
            articulation = verified
        else:
            raise ValueError("BLOCKED_ARTICULATION_AUTHORITY")
    authority = {"instructionSha": instruction_sha, "codeSha": code_sha, "generationId": generation_id,
                 "sourceFrozen": frozen, "sourcePack": copy.deepcopy(pack), "sourceArtwork": source_artwork, "identity": identity,
                 "engineering": engineering, "recipe": recipe, "objects": expected_objects(engineering),
                 "payload": payload, "sourceUsedMock": mock, "articulationAuthority": articulation}
    authority.update(codeTreeClean=code_tree_clean,developmentOnly=development_only)
    authority["authorityHash"] = stable_hash(authority)
    return authority


def _require_same(actual, expected, code):
    if type(actual) is not str or not actual or actual != expected:
        raise ValueError(code)


def _artwork_hash(record):
    """Same preimage as ArtworkFactory.register_artwork, ignoring the stored hash and path."""
    return stable_hash({k: record[k] for k in record if k not in {"artworkId", "path", "artworkHash"}})


def _read_artwork_file(path):
    if type(path) is not str or not path:
        raise ValueError("artwork_hash_mismatch")
    file = Path(path)
    if file.is_symlink() or not file.is_file():
        raise ValueError("artwork_hash_mismatch")
    return file.read_bytes()


def _verified_artwork_hash(record):
    """Recompute the artwork hash from the sealed record and the bytes it names."""
    if type(record) is not dict:
        raise ValueError("artwork_hash_mismatch")
    data = _read_artwork_file(record.get("path"))
    digest = sha256_bytes(data)
    size = record.get("size")
    if type(size) is not int or digest != record.get("sha256") or len(data) != size:
        raise ValueError("artwork_hash_mismatch")
    if record.get("assetId") != record.get("artworkId"):
        raise ValueError("artwork_hash_mismatch")
    if record.get("mime") == "image/png":
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            raise ValueError("artwork_hash_mismatch")
        width, height = png_size(data)
        if type(record.get("pixelWidth")) is not int or type(record.get("pixelHeight")) is not int:
            raise ValueError("artwork_hash_mismatch")
        if width != record["pixelWidth"] or height != record["pixelHeight"]:
            raise ValueError("artwork_hash_mismatch")
    return _artwork_hash(record)


def _bind_hash_row(row, *, artwork_hash, placement_hash):
    if type(row) is not dict:
        raise ValueError("artwork_hash_mismatch")
    _require_same(row.get("artworkHash"), artwork_hash, "artwork_hash_mismatch")
    _require_same(row.get("placementHash"), placement_hash, "placement_hash_mismatch")


def _bind_identity(a):
    """Fail closed when SKU or product hashes disagree with the frozen source."""
    ident = a["identity"]
    frozen = a["sourceFrozen"]
    place = frozen.get("placement") if type(frozen.get("placement")) is dict else {}
    if type(ident.get("sku")) is not str or not ident.get("sku"):
        raise ValueError("sku_mismatch")
    _require_same(ident.get("engineeringHash"), frozen.get("engineeringHash"), "engineering_hash_mismatch")
    _require_same(place.get("engineeringHash"), ident.get("engineeringHash"), "engineering_hash_mismatch")
    eng = a.get("engineering")
    if type(eng) is not dict:
        raise ValueError("engineering_hash_mismatch")
    from fox3d.parametric import CabinetSpec
    try:
        recomputed = CabinetSpec.model_validate(eng).engineering_hash()
    except Exception as exc:
        raise ValueError("engineering_hash_mismatch") from exc
    if recomputed != ident.get("engineeringHash"):
        raise ValueError("engineering_hash_mismatch")
    pack = a.get("sourcePack")
    expected = pack.get("expectedIdentity") if type(pack) is dict else None
    worker = pack.get("workerEvidence") if type(pack) is dict else None
    payload = a.get("payload") if type(a.get("payload")) is dict else {}
    items = payload.get("artworkPlacements")
    item = items[0] if type(items) is list and len(items) == 1 and type(items[0]) is dict else None
    source_artwork = a.get("sourceArtwork")
    artwork_hash = _verified_artwork_hash(source_artwork)
    if type(item) is not dict or type(source_artwork) is not dict:
        raise ValueError("artwork_hash_mismatch")
    payload_bytes = _read_artwork_file(item.get("imagePath"))
    if sha256_bytes(payload_bytes) != source_artwork.get("sha256"):
        raise ValueError("artwork_hash_mismatch")
    artwork_sha = source_artwork.get("sha256")
    artwork_id = source_artwork.get("artworkId")
    for row in (ident, pack, expected, worker, item):
        if type(row) is not dict:
            raise ValueError("artwork_hash_mismatch")
        _require_same(row.get("artworkSha256"), artwork_sha, "artwork_hash_mismatch")
        _require_same(row.get("artworkId"), artwork_id, "artwork_hash_mismatch")
    _require_same(place.get("artworkId"), artwork_id, "artwork_hash_mismatch")
    _require_same(source_artwork.get("tenantId"), ident.get("tenantId"), "artwork_hash_mismatch")
    placement_hash = stable_hash(placement_payload(place))
    placement_id = place.get("placementId")
    for row in (ident, pack, expected, worker, item):
        _require_same(row.get("placementId"), placement_id, "placement_hash_mismatch")
    for row in (ident, place, pack, expected, worker, item):
        _bind_hash_row(row, artwork_hash=artwork_hash, placement_hash=placement_hash)


def check_authority(a, seal):
    if a.get("authorityHash") != seal or stable_hash({k:v for k,v in a.items() if k != "authorityHash"}) != seal:
        raise ValueError("authority_seal")
    _bind_identity(a)
    validate_recipe(a["recipe"], a["engineering"])
    if a["recipe"]["recipeId"]=="ARTWORK_DETAIL_6S" and a["recipe"]["detailObject"]!=a["identity"]["objectName"]:raise ValueError("detail_wrong_artwork_component")
    if a["objects"] != expected_objects(a["engineering"]): raise ValueError("geometry_authority")
    if stable_hash(a["sourcePack"]) != a["identity"]["productTruthHash"]: raise ValueError("product_truth_hash")
    for key in ("cameraRecipeHash", "sceneRecipeHash", "videoRecipeHash"):
        if a["identity"][key] != a["recipe"][key]: raise ValueError("identity_recipe")
    verified_motion = articulation_gate(a["recipe"], a)
    if a["recipe"]["recipeId"] == "DOOR_OPEN_8S":
        require_fixture_closed_geometry(verified_motion, a.get("engineering"))
    if a["recipe"]["recipeId"] == "ASSEMBLY_EXPLODE_10S":
        require_assembly_closed_geometry(verified_motion, a.get("engineering"))


def _door_rows(authority):
    spec = validate_fixture_authority(authority)
    require_fixture_closed_geometry(spec, authority.get("engineering") if type(authority) is dict else None)
    rows = {row["objectName"]: row for row in spec["components"]}
    if any(row["parentComponentId"] != "PRODUCT_ROOT" for row in rows.values()):
        raise ValueError("door_parent")
    return rows


def _door_matrix_errors(rows, poses, product_matrix, objects, rest, *, reopen=False):
    """Compare scene matrices with the authority pose. A resting panel is not a pass."""
    errors = []
    observed = objects if type(objects) is dict else {}
    for name, row in rows.items():
        pose = poses.get(name)
        got = observed.get(name) if type(observed.get(name)) is dict else {}
        matrix = got.get("matrix")
        if pose is None:
            errors.append("door_unmoved")
            continue
        closed = door_world_matrix(product_matrix, row, row["closedAngleDeg"])
        expected = door_world_matrix(product_matrix, row, pose["angleDeg"])
        original = (rest.get(name) or {}).get("matrix")
        moved = not close_numbers(pose["angleDeg"], row["closedAngleDeg"])
        if moved and (close_numbers(matrix, closed) or close_numbers(matrix, original)):
            errors.append("door_unmoved")
        if not close_numbers(matrix, expected):
            errors.append("reopen_door" if reopen else "object_matrix")
    return errors


def _assembly_rows(authority):
    spec = validate_assembly_authority(authority)
    require_assembly_closed_geometry(spec, authority.get("engineering") if type(authority) is dict else None)
    rows = {row["objectName"]: row for row in spec["components"]}
    if any(row["parentComponentId"] != "PRODUCT_ROOT" for row in rows.values()):
        raise ValueError("BLOCKED_ASSEMBLY_AUTHORITY")
    return rows


def _attachment_names(rows, rest):
    frozen = rest if type(rest) is dict else {}
    names = set()
    for name in rows:
        prefix = name + "."
        names.update(item for item in frozen if type(item) is str and item.startswith(prefix))
    return names


def _assembly_matrix_errors(rows, poses, product_matrix, objects, rest, *, reopen=False):
    """A moved part must sit on the authored translation, not the closed rest pose."""
    errors = []
    observed = objects if type(objects) is dict else {}
    frozen = rest if type(rest) is dict else {}
    for name, row in rows.items():
        pose = poses.get(name)
        got = observed.get(name) if type(observed.get(name)) is dict else {}
        matrix = got.get("matrix")
        original = (frozen.get(name) or {}).get("matrix") if type(frozen.get(name)) is dict else None
        if pose is None or type(pose.get("offset")) is not list:
            errors.append("assembly_unmoved")
            continue
        expected = assembly_world_matrix(product_matrix, row, pose["offset"])
        closed = assembly_world_matrix(product_matrix, row, [0.0, 0.0, 0.0])
        moved = not close_numbers(pose["offset"], [0.0, 0.0, 0.0])
        if moved and (close_numbers(matrix, closed) or close_numbers(matrix, original)):
            errors.append("assembly_unmoved")
        if not close_numbers(matrix, expected):
            errors.append("reopen_assembly" if reopen else "assembly_matrix")
    return errors


def _attachment_matrix_errors(rows, poses, product_matrix, objects, rest, *, reopen=False):
    """Handles, hinges, and other attachments take the same delta as their parent part."""
    errors = []
    observed = objects if type(objects) is dict else {}
    frozen = rest if type(rest) is dict else {}
    for name in rows:
        pose = poses.get(name)
        offset = pose.get("offset") if type(pose) is dict else None
        prefix = name + "."
        for attached, record in frozen.items():
            if type(attached) is not str or not attached.startswith(prefix):
                continue
            got = observed.get(attached) if type(observed.get(attached)) is dict else {}
            matrix = got.get("matrix")
            original = record.get("matrix") if type(record) is dict else None
            if type(offset) is not list or type(original) is not list:
                errors.append("attachment_unmoved")
                continue
            expected = attachment_world_matrix(product_matrix, offset, original)
            closed = attachment_world_matrix(product_matrix, [0.0, 0.0, 0.0], original)
            moved = not close_numbers(offset, [0.0, 0.0, 0.0])
            if moved and close_numbers(matrix, closed):
                errors.append("attachment_unmoved")
            if not close_numbers(matrix, expected):
                errors.append("reopen_attachment" if reopen else "attachment_matrix")
    return errors


def _handle_matrix_errors(rows, poses, product_matrix, objects, rest, *, reopen=False):
    """A door handle must take the same rigid delta as its door, including at rest."""
    errors = []
    observed = objects if type(objects) is dict else {}
    frozen = rest if type(rest) is dict else {}
    for name, row in rows.items():
        handle = name + ".HANDLE"
        if handle not in frozen:
            continue
        pose = poses.get(name)
        got = observed.get(handle) if type(observed.get(handle)) is dict else {}
        matrix = got.get("matrix")
        original = (frozen.get(handle) or {}).get("matrix") if type(frozen.get(handle)) is dict else None
        if pose is None or type(original) is not list:
            errors.append("handle_unmoved")
            continue
        closed = handle_world_matrix(product_matrix, row, row["closedAngleDeg"], original)
        expected = handle_world_matrix(product_matrix, row, pose["angleDeg"], original)
        moved = not close_numbers(pose["angleDeg"], row["closedAngleDeg"])
        if moved and close_numbers(matrix, closed):
            errors.append("handle_unmoved")
        if not close_numbers(matrix, expected):
            errors.append("reopen_handle" if reopen else "handle_matrix")
    return errors


def validate_observation(a, observation, *, job_id):
    errors = []; r = a["recipe"]
    if observation.get("identity") != a["identity"]: errors.append("worker_identity")
    if observation.get("authorityHash") != a["authorityHash"]: errors.append("worker_authority")
    if observation.get("blenderJobId") != job_id: errors.append("worker_job")
    if observation.get("usedMock") is False:
        camera=observation.get("cameraObserved",{});scene=observation.get("sceneObserved",{})
        for key,expected in {"lens":r["camera"]["focalLengthMm"],"sensor":r["camera"]["sensorWidthMm"],"clipStart":r["camera"]["clipStart"],
                             "clipEnd":r["camera"]["clipEnd"],"width":r["width"],"height":r["height"],"fps":r["fps"]}.items():
            if not close_numbers(camera.get(key),expected):errors.append("camera_optics")
        if camera.get("sensorFit")!="HORIZONTAL":errors.append("camera_sensor_fit")
        for key in ("engine","samples","transparent","colorManagement"):
            if type(scene.get(key)) is not type(r["scene"][key]) or scene[key]!=r["scene"][key]:errors.append("scene_configuration")
        for key in ("worldColor","worldStrength","exposure"):
            if not close_numbers(scene.get(key),r["scene"][key]):errors.append("scene_world")
        lights=scene.get("lights",[])
        if len(lights)!=len(r["scene"]["lights"]):errors.append("scene_lights")
        for actual,expected in zip(lights,r["scene"]["lights"]):
            if any(actual.get(k)!=expected[k] for k in ("name","type")):errors.append("scene_lights")
            if any(not close_numbers(actual.get(k),expected[k]) for k in ("location","energy","color")):errors.append("scene_lights")
    frames = observation.get("frames", [])
    if type(frames) is not list or len(frames) != r["frameCount"]: return errors+["frame_count"]
    applied = observation.get("appliedPlacements", [])
    if len(applied) != 1: errors.append("artwork_application")
    else:
        for k in ("objectName", "componentId", "artworkHash", "placementHash", "finalUvHash", "artworkSha256"):
            if applied[0].get(k) != a["identity"][k]: errors.append("applied_"+k)
    door_rows = None
    assembly_rows = None
    if r["recipeId"] in ("DOOR_OPEN_8S", "ASSEMBLY_EXPLODE_10S"):
        meta = fixture_worker_metadata()
        for key, expected in meta.items():
            if observation.get(key) != expected:
                errors.append("fixture_authority_metadata")
    if r["recipeId"] == "DOOR_OPEN_8S":
        door_rows = _door_rows(a)
    elif r["recipeId"] == "ASSEMBLY_EXPLODE_10S":
        assembly_rows = _assembly_rows(a)
    handle_names = set()
    attachment_names = set()
    frozen = a.get("objects") if type(a.get("objects")) is dict else {}
    if door_rows is not None:
        handle_names = {name + ".HANDLE" for name in door_rows if name + ".HANDLE" in frozen}
    if assembly_rows is not None:
        attachment_names = _attachment_names(assembly_rows, frozen)
    for i, frame in enumerate(frames):
        p = frame_plan(r, i, a if door_rows is not None or assembly_rows is not None else None)
        if type(frame.get("index")) is not int or frame["index"] != i: errors.append("frame_order")
        if not close_numbers(frame.get("timestamp"), p["timestamp"], 1e-9): errors.append("timestamp")
        for key in ("cameraMatrix", "intrinsics", "productMatrix"):
            if not close_numbers(frame.get(key), p[key]): errors.append(key)
        if not articulation_matches(frame.get("articulation"), p["articulation"]): errors.append("articulation")
        if frame.get("identity") != a["identity"] or frame.get("blenderJobId") != job_id: errors.append("frame_identity_job")
        if observation.get("usedMock") is False and any(not frame.get("artifacts",{}).get(role,{}).get("decoded") for role in ("depth","normal")):
            errors.append("missing_decoded_EXR")
        objects = frame.get("objects", {})
        expected_context=scene_context_objects(r)
        context=frame.get('sceneContextObjects',{})
        if context.keys()!=expected_context.keys():errors.append('scene_context_objects')
        for name,expected in expected_context.items():
            actual=context.get(name,{})
            if any(not close_numbers(actual.get(k),expected[k]) for k in ('matrix','dimensions')):errors.append('scene_context_geometry')
            if any(type(actual.get(k)) is not type(expected[k]) or actual[k]!=expected[k] for k in ('vertices','polygons','passIndex','materialIndices')):errors.append('scene_context_mask_assignment')
        if objects.keys() != a["objects"].keys(): errors.append("object_topology")
        for name, expected in a["objects"].items():
            obj = objects.get(name, {})
            # Moved parts and their attachments come from the authority pose, not the closed rest.
            moving = (door_rows is not None and (name in door_rows or name in handle_names)
                      or assembly_rows is not None and (name in assembly_rows or name in attachment_names))
            compared = ("dimensions",) if moving else ("matrix", "dimensions")
            for key in compared:
                if not close_numbers(obj.get(key), expected[key]): errors.append("object_"+key)
            for key in ("vertices", "polygons"):
                if type(obj.get(key)) is not int or obj[key] != expected[key]: errors.append("object_topology")
        if door_rows is not None:
            poses = {pose["objectName"]: pose for pose in p["articulation"]}
            errors.extend(_door_matrix_errors(door_rows, poses, p["productMatrix"], objects, a["objects"]))
            errors.extend(_handle_matrix_errors(door_rows, poses, p["productMatrix"], objects, a["objects"]))
        if assembly_rows is not None:
            poses = {pose["objectName"]: pose for pose in p["articulation"]}
            errors.extend(_assembly_matrix_errors(assembly_rows, poses, p["productMatrix"], objects, a["objects"]))
            errors.extend(_attachment_matrix_errors(assembly_rows, poses, p["productMatrix"], objects, a["objects"]))
    reopened = observation.get("reopened", [])
    want = sorted({0, r["frameCount"]//2, r["frameCount"]-1})
    if [v.get("index") for v in reopened] != want: errors.append("reopen_frames")
    else:
        for item in reopened:
            if not close_numbers(item.get("cameraMatrix"), frame_plan(r,item["index"])["cameraMatrix"]): errors.append("reopen_camera")
            if item.get("objects") != frames[item["index"]].get("objects"): errors.append("reopen_objects")
            if item.get('sceneContextObjects',{})!=frames[item['index']].get('sceneContextObjects',{}):errors.append('reopen_scene_context')
            if door_rows is not None:
                plan = frame_plan(r, item["index"], a)
                poses = {pose["objectName"]: pose for pose in plan["articulation"]}
                errors.extend(_door_matrix_errors(door_rows, poses, plan["productMatrix"], item.get("objects"), a["objects"], reopen=True))
                errors.extend(_handle_matrix_errors(door_rows, poses, plan["productMatrix"], item.get("objects"), a["objects"], reopen=True))
            if assembly_rows is not None:
                plan = frame_plan(r, item["index"], a)
                poses = {pose["objectName"]: pose for pose in plan["articulation"]}
                errors.extend(_assembly_matrix_errors(assembly_rows, poses, plan["productMatrix"], item.get("objects"), a["objects"], reopen=True))
                errors.extend(_attachment_matrix_errors(assembly_rows, poses, plan["productMatrix"], item.get("objects"), a["objects"], reopen=True))
    return sorted(set(errors))


def artifact_bytes(record):
    path = Path(record["path"])
    if path.is_symlink() or not path.is_file(): raise ValueError("artifact_path")
    data = path.read_bytes()
    if type(record.get("size")) is not int or len(data) != record["size"] or sha256_bytes(data) != record["sha256"]:
        raise ValueError("artifact_bytes")
    return data


def check_frame_pixels(frame, recipe):
    art = frame["artifacts"]; masks = {}
    if set(art) != set(ROLES): raise ValueError("artifact_roles")
    if len({v["path"] for v in art.values()}) != len(ROLES): raise ValueError("artifact_alias")
    for role, ext in ROLES.items():
        data = artifact_bytes(art[role])
        if ext == "exr":
            if data[:4] != b'v/1\x01': raise ValueError("exr_header")
            decoded=art[role].get("decoded")
            if decoded:
                if decoded.get("finite") is not True or (decoded.get("width"),decoded.get("height"))!=(recipe["width"],recipe["height"]):raise ValueError("exr_decoded_shape")
                lo,hi=finite(decoded.get("min")),finite(decoded.get("max"))
                if lo>hi or role=="normal" and (lo < -1.001 or hi > 1.001) or role=="depth" and lo<0:raise ValueError("exr_encoding_range")
        else:
            w,h,rgb = decode_png_rgb(data)
            if (w,h) != (recipe["width"],recipe["height"]): raise ValueError("frame_resolution")
            if role.endswith("mask"): masks[role] = [max(rgb[j:j+3])>127 for j in range(0,len(rgb),3)]
    prod, artmask = masks["product_mask"], masks["artwork_mask"]
    if not any(prod) or not any(artmask) or prod == artmask: raise ValueError("mask_empty_or_alias")
    if any(v and not p for v,p in zip(artmask,prod)): raise ValueError("artwork_outside_product")
    if recipe['scene']['room']:
        context=frame['sceneContextMask']
        if context['path'] in {v['path'] for v in frame['artifacts'].values()}:raise ValueError('context_mask_alias')
        w,h,rgb=decode_png_rgb(artifact_bytes(context))
        if (w,h)!=(recipe['width'],recipe['height']):raise ValueError('context_resolution')
        mask=[max(rgb[j:j+3])>127 for j in range(0,len(rgb),3)]
        if not any(mask) or any(c and (p or a) for c,p,a in zip(mask,prod,artmask)):
            raise ValueError('room_pixels_enter_product_mask')
    elif 'sceneContextMask' in frame:raise ValueError('unexpected_scene_context')


def frame_artifacts(frame):
    return {**frame['artifacts'],**({'context_mask':frame['sceneContextMask']} if 'sceneContextMask' in frame else {})}


def validate_manifest(manifest, *, authority, authority_seal, receipt, receipt_seal, dam=None):
    try:
        check_authority(authority, authority_seal)
        ident = manifest.get("identity")
        if type(ident) is not dict:
            raise ValueError("identity_mismatch")
        for key, code in (("sku", "sku_mismatch"), ("engineeringHash", "engineering_hash_mismatch"),
                          ("artworkHash", "artwork_hash_mismatch"), ("placementHash", "placement_hash_mismatch")):
            if ident.get(key) != authority["identity"].get(key):
                raise ValueError(code)
        if stable_hash(receipt) != receipt_seal: raise ValueError("receipt_seal")
        if receipt["authorityHash"] != authority_seal: raise ValueError("receipt_authority")
        expected = {"schema": "VIDEO_GROUND_TRUTH_MANIFEST_V1", "authorityHash": authority_seal,
                    "instructionSha": authority["instructionSha"], "codeSha": authority["codeSha"],
                    "generationId": authority["generationId"], "identity": authority["identity"],
                    "recipe": authority["recipe"], "receiptHash": receipt_seal, **receipt["manifestBody"]}
        expected["manifestHash"] = stable_hash(expected)
        if stable_hash(manifest) != stable_hash(expected): raise ValueError("manifest_receipt_or_identity")
        for flag in ("doorOpenReal","visionQaReady","liveProviderReady","globalProductionReady"):
            if manifest.get(flag) is not False:raise ValueError("unsupported_readiness_promotion")
        if manifest.get("assemblyExplodeReal") is True:
            raise ValueError("unsupported_readiness_promotion")
        if authority["recipe"]["recipeId"] in ("DOOR_OPEN_8S", "ASSEMBLY_EXPLODE_10S"):
            for key, expected in fixture_worker_metadata().items():
                if manifest.get(key) != expected:
                    raise ValueError("fixture_authority_metadata")
        if type(manifest.get("videoGroundTruthReady")) is not bool or type(manifest.get("usedMock")) is not bool:raise ValueError("strict_readiness_bool")
        errors = validate_observation(authority, receipt["observation"], job_id=receipt["jobId"])
        if errors: raise ValueError(",".join(errors))
        for frame in manifest["frames"]:
            check_frame_pixels(frame, authority["recipe"])
            for role, rec in frame_artifacts(frame).items():
                ref = rec["dam"]
                kind='video_scene_context' if role=='context_mask' else 'video_ground_truth'
                if ref["tenant_id"] != authority["identity"]["tenantId"] or ref["kind"] != kind: raise ValueError("dam_tenant_kind")
                meta = ref["metadata"]
                if meta != {"jobId": receipt["jobId"], "identity": authority["identity"], "frame": frame["index"], "role": role, "authorityHash": authority_seal}: raise ValueError("dam_lineage")
                if ref["path"] != rec["path"] or ref["sha256"] != rec["sha256"]: raise ValueError("dam_path_hash")
                if dam is not None and asdict(dam.get(ref["asset_id"], tenant_id=ref["tenant_id"])) != ref: raise ValueError("dam_index")
        for rec in receipt["supportArtifacts"].values(): artifact_bytes(rec)
        if manifest["videoGroundTruthReady"] and (authority["sourceUsedMock"] or not authority["codeTreeClean"] or authority["developmentOnly"] or receipt["observation"]["usedMock"] is not False or receipt["observation"]["realBlender"] is not True): raise ValueError("mock_or_development_promotion")
        return []
    except (ValueError, KeyError, TypeError, OSError, IndexError) as exc:
        return [str(exc)]


def video_job_payload(authority):
    a=authority;payload=copy.deepcopy(a['payload'])
    payload.update(videoAuthority=a,render={'width':a['recipe']['width'],'height':a['recipe']['height'],
                   'samples':4,'device':'OPTIX','videoRecipeHash':a['recipe']['videoRecipeHash'],
                   'videoAuthorityHash':a['authorityHash']},timeoutSeconds=14400,
                   recipeId=a['recipe']['recipeId'],idempotencyKey=a['generationId'],mode='VIDEO_GROUND_TRUTH',jobId=new_id())
    return payload


def execute_sequence(plat, authority, directory):
    a = copy.deepcopy(authority); seal = a["authorityHash"]; check_authority(a, seal)
    if plat.mock_blender: raise ValueError("BLOCKED_REAL_BLENDER_SEQUENCE")
    directory = Path(directory); directory.mkdir(parents=True,exist_ok=True)
    if (directory/"authority.json").exists(): raise ValueError("generation_already_exists")
    write_json(directory/"authority.json", a)
    payload = video_job_payload(a)
    job = plat.submit_job(payload); job_id = job["jobId"]
    write_json(directory/"submitted-job.json",job)
    old = plat.runtime.script_path
    plat.runtime.script_path = Path(__file__).resolve().parents[2]/"scripts/blender_video_job.py"
    try: done = plat.execute_job(job, timeout_seconds=14400)
    finally: plat.runtime.script_path = old
    write_json(directory/"completed-job.json",done)
    if done.get("usedMock") is not False or done.get("status") not in ("completed","succeeded") or done.get("cacheHit"):
        raise ValueError("sequence_job_failed:"+str(done.get("error")))
    obs = json.loads(Path(done["outputs"]["worker_sequence.json"]).read_text(encoding="utf-8"))
    errors = validate_observation(a,obs,job_id=job_id)
    if errors: raise ValueError("worker_validation:"+",".join(errors))
    frames = copy.deepcopy(obs["frames"])
    worker_root = (plat.runtime.work_dir/job_id).resolve()
    for frame in frames:
        check_frame_pixels(frame,a["recipe"])
        for role, rec in frame_artifacts(frame).items():
            ext='png' if role=='context_mask' else ROLES[role]
            expected = worker_root/"frames"/f'{frame["index"]:04d}'/f'{role}.{ext}'
            if Path(rec["path"]).resolve() != expected: raise ValueError("worker_artifact_path")
            data = artifact_bytes(rec)
            kind='video_scene_context' if role=='context_mask' else 'video_ground_truth'
            obj = plat.dam.put(tenant_id=a["identity"]["tenantId"],kind=kind,name=f'{frame["index"]:04d}_{role}.{ext}', data=data,
                              metadata={"jobId":job_id,"identity":a["identity"],"frame":frame["index"],"role":role,"authorityHash":seal})
            rec.update(path=obj.path,dam=asdict(obj))
    supports = {}
    for name in ("sequence.blend","worker_sequence.json"):
        asset=plat.dam.get(done["output"]["files"][name],tenant_id=a["identity"]["tenantId"])
        if asset.metadata.get("jobId")!=job_id:raise ValueError("support_job_lineage")
        path=Path(asset.path);data=path.read_bytes()
        supports[name]={"path":str(path),"sha256":sha256_bytes(data),"size":len(data),"dam":asdict(asset)}
    ready = not a["sourceUsedMock"] and a["codeTreeClean"] and not a["developmentOnly"] and obs["usedMock"] is False and obs["realBlender"] is True
    body={"frames":frames,"blenderJobId":job_id,"blenderVersion":obs["blenderVersion"],"device":obs["device"],
          "usedMock":obs["usedMock"],"videoGroundTruthReady":ready,"heroOrbitReal":ready and a["recipe"]["recipeId"]=="HERO_ORBIT_8S",
          "doorOpenReal":False,"visionQaReady":False,"liveProviderReady":False,"globalProductionReady":False}
    if a["recipe"]["recipeId"] in ("DOOR_OPEN_8S", "ASSEMBLY_EXPLODE_10S"):
        body.update(fixture_worker_metadata())
    receipt={"authorityHash":seal,"jobId":job_id,"observation":obs,"supportArtifacts":supports,"manifestBody":body}
    receipt_seal=stable_hash(receipt)
    manifest={"schema":"VIDEO_GROUND_TRUTH_MANIFEST_V1","authorityHash":seal,"instructionSha":a["instructionSha"],"codeSha":a["codeSha"],
              "generationId":a["generationId"],"identity":a["identity"],"recipe":a["recipe"],"receiptHash":receipt_seal,**body}
    manifest["manifestHash"]=stable_hash(manifest)
    errors=validate_manifest(manifest,authority=a,authority_seal=seal,receipt=receipt,receipt_seal=receipt_seal,dam=plat.dam)
    if errors: raise ValueError("manifest_validation:"+",".join(errors))
    write_json(directory/"receipt.json",receipt);write_json(directory/"VIDEO_GROUND_TRUTH_MANIFEST.json",manifest)
    return {"manifest":manifest,"authoritySeal":seal,"receiptSeal":receipt_seal,"directory":str(directory)}


def reopen_sequence(directory, *, authority_seal, receipt_seal):
    directory=Path(directory)
    load=lambda name:json.loads((directory/name).read_text(encoding="utf-8"))
    m=load("VIDEO_GROUND_TRUTH_MANIFEST.json")
    errors=validate_manifest(m,authority=load("authority.json"),authority_seal=authority_seal,receipt=load("receipt.json"),receipt_seal=receipt_seal)
    if errors: raise ValueError("persisted_sequence:"+",".join(errors))
    return m
