from collections.abc import Callable
import json
import os
from pathlib import Path
import tempfile
from typing import Any

from factory_engine.constants import (
    MAX_SAVE_BYTES,
    MAX_SAVE_ENTITIES,
    MAX_WORLD_CELLS,
    MAX_WORLD_DIM,
    MINER_TIME_TICKS,
    SAVE_FORMAT_VERSION,
    EntityType,
    InserterState,
    LaneSide,
    get_recipe,
    needs_direction,
    parse_entity_type,
    parse_lane_side_name,
    require_strict_int,
    supports_tier,
    ticks_to_progress,
    validate_item_name,
)
from factory_engine.entities import (
    Assembler,
    BeltItem,
    Chest,
    ConveyorTile,
    Deposit,
    Entity,
    Inserter,
    Lane,
    Miner,
    Splitter,
    UndergroundBelt,
    create_entity,
)
from factory_engine.inserters import HeldItem, build_inserter_state
from factory_engine.world import World

_MINER_NEEDED_PROGRESS = ticks_to_progress(MINER_TIME_TICKS)

_ROOT_KEYS = frozenset(
    ("version", "width", "height", "tick", "next_item_uid", "deposits", "entities")
)
_DEPOSIT_KEYS = frozenset(("x", "y", "item_type", "amount"))
_BELT_ITEM_KEYS = frozenset(("uid", "item_type", "pos"))
_ENTITY_KEYS: dict[EntityType, frozenset[str]] = {
    EntityType.BELT: frozenset(("type", "x", "y", "direction", "tier", "lanes")),
    EntityType.UNDERGROUND_BELT: frozenset(
        ("type", "x", "y", "direction", "tier", "mode", "lanes")
    ),
    EntityType.SPLITTER: frozenset(
        (
            "type",
            "x",
            "y",
            "direction",
            "tier",
            "priority_input",
            "priority_output",
            "filter_item",
            "next_input_side",
            "next_output_side",
            "sides",
        )
    ),
    EntityType.INSERTER: frozenset(
        (
            "type",
            "x",
            "y",
            "direction",
            "tier",
            "state",
            "held_item",
            "held_uid",
            "progress",
        )
    ),
    EntityType.MINER: frozenset(("type", "x", "y", "progress", "output_buffer")),
    EntityType.ASSEMBLER: frozenset(
        ("type", "x", "y", "recipe_id", "progress", "input_buffer", "output_buffer")
    ),
    EntityType.CHEST: frozenset(("type", "x", "y", "inventory")),
    EntityType.POLE: frozenset(("type", "x", "y")),
    EntityType.GENERATOR: frozenset(("type", "x", "y")),
}


class PersistenceError(Exception):
    """Raised when saving, loading, decoding, or validating world state fails."""


def _require_key(mapping: dict[str, Any], key: str, context: str) -> Any:
    if key not in mapping:
        raise ValueError(f"Missing required key {key!r} in {context}")
    return mapping[key]


def _require_exact_keys(
    mapping: dict[str, Any], expected: frozenset[str], context: str
) -> None:
    actual = set(mapping.keys())
    if actual != expected:
        missing = sorted(expected - actual)
        extra = sorted(actual - expected)
        parts: list[str] = []
        if missing:
            parts.append(f"missing {missing}")
        if extra:
            parts.append(f"unexpected {extra}")
        raise ValueError(f"Invalid keys in {context}: {', '.join(parts)}")


def _require_dict(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"Expected object for {name}")
    return value


def _require_list(value: Any, name: str) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError(f"Expected list for {name}")
    return value


def _serialize_lane(lane: Lane) -> list[dict[str, Any]]:
    return [
        {
            "uid": item.uid,
            "item_type": item.item_type,
            "pos": item.pos,
        }
        for item in lane.items
    ]


def _serialize_lane_pair(lanes: tuple[Lane, Lane]) -> dict[str, Any]:
    return {
        LaneSide.LEFT.json_key: _serialize_lane(lanes[LaneSide.LEFT.index]),
        LaneSide.RIGHT.json_key: _serialize_lane(lanes[LaneSide.RIGHT.index]),
    }


def _deserialize_lane(raw: Any, name: str, seen_uids: set[int]) -> Lane:
    raw_items = _require_list(raw, name)
    items: list[BeltItem] = []
    for i, entry in enumerate(raw_items):
        ctx = f"{name}[{i}]"
        item_data = _require_dict(entry, ctx)
        _require_exact_keys(item_data, _BELT_ITEM_KEYS, ctx)
        uid = require_strict_int(item_data["uid"], f"{ctx}.uid")
        item_type = validate_item_name(item_data["item_type"])
        pos = require_strict_int(item_data["pos"], f"{ctx}.pos")

        if uid in seen_uids:
            raise ValueError(f"Duplicate item uid in save: {uid}")
        belt_item = BeltItem(uid=uid, item_type=item_type, pos=pos)
        seen_uids.add(uid)
        items.append(belt_item)

    return Lane(items)


def _deserialize_lane_pair(
    raw: Any, name: str, seen_uids: set[int]
) -> tuple[Lane, Lane]:
    lanes_raw = _require_dict(raw, name)
    expected_keys = frozenset((LaneSide.LEFT.json_key, LaneSide.RIGHT.json_key))
    _require_exact_keys(lanes_raw, expected_keys, name)
    left_lane = _deserialize_lane(
        lanes_raw[LaneSide.LEFT.json_key], f"{name}.left", seen_uids
    )
    right_lane = _deserialize_lane(
        lanes_raw[LaneSide.RIGHT.json_key], f"{name}.right", seen_uids
    )
    return (left_lane, right_lane)


def _serialize_entity(entity: Entity) -> dict[str, Any]:
    data: dict[str, Any] = {
        "type": entity.entity_type.value,
        "x": entity.x,
        "y": entity.y,
    }
    if entity.direction is not None:
        data["direction"] = entity.direction.value
    if supports_tier(entity.entity_type):
        data["tier"] = entity.tier

    if isinstance(entity, ConveyorTile):
        if isinstance(entity, UndergroundBelt):
            data["mode"] = entity.mode.value
        data["lanes"] = _serialize_lane_pair(entity.lanes)
    elif isinstance(entity, Splitter):
        data["priority_input"] = (
            entity.priority_input.json_key
            if entity.priority_input is not None
            else None
        )
        data["priority_output"] = (
            entity.priority_output.json_key
            if entity.priority_output is not None
            else None
        )
        data["filter_item"] = entity.filter_item
        data["next_input_side"] = entity.next_input_side.json_key
        data["next_output_side"] = entity.next_output_side.json_key
        data["sides"] = {
            LaneSide.LEFT.json_key: _serialize_lane_pair(
                entity.sides[LaneSide.LEFT.index]
            ),
            LaneSide.RIGHT.json_key: _serialize_lane_pair(
                entity.sides[LaneSide.RIGHT.index]
            ),
        }
    elif isinstance(entity, Inserter):
        data["state"] = entity.state.value
        data["held_item"] = entity.held.item_type if entity.held is not None else None
        data["held_uid"] = entity.held.uid if entity.held is not None else None
        data["progress"] = entity.progress
    elif isinstance(entity, Miner):
        data["progress"] = entity.progress
        data["output_buffer"] = entity.output_buffer.as_dict()
    elif isinstance(entity, Assembler):
        data["recipe_id"] = entity.recipe_id
        data["progress"] = entity.progress
        data["input_buffer"] = entity.input_buffer.as_dict()
        data["output_buffer"] = entity.output_buffer.as_dict()
    elif isinstance(entity, Chest):
        data["inventory"] = entity.inventory.as_dict()

    return data


def _deserialize_entity(raw: Any, seen_uids: set[int]) -> Entity:
    data = _require_dict(raw, "entity")
    entity_type = parse_entity_type(_require_key(data, "type", "entity"))
    _require_exact_keys(data, _ENTITY_KEYS[entity_type], entity_type.value)

    x = require_strict_int(data["x"], "entity.x")
    y = require_strict_int(data["y"], "entity.y")
    direction = data["direction"] if needs_direction(entity_type) else None
    tier = (
        require_strict_int(data["tier"], "entity.tier")
        if supports_tier(entity_type)
        else 1
    )
    underground_mode = (
        data["mode"] if entity_type is EntityType.UNDERGROUND_BELT else None
    )

    entity = create_entity(
        entity_type,
        x,
        y,
        direction,
        tier=tier,
        underground_mode=underground_mode,
    )

    if isinstance(entity, ConveyorTile):
        ctx = entity.entity_type.value
        entity.lanes = _deserialize_lane_pair(
            data["lanes"], f"{ctx}.lanes", seen_uids
        )

    elif isinstance(entity, Splitter):
        raw_pin = data["priority_input"]
        raw_pout = data["priority_output"]
        raw_filter = data["filter_item"]
        pin = parse_lane_side_name(raw_pin) if raw_pin is not None else None
        pout = parse_lane_side_name(raw_pout) if raw_pout is not None else None
        flt = validate_item_name(raw_filter) if raw_filter is not None else None
        entity.configure(
            priority_input=pin,
            priority_output=pout,
            filter_item=flt,
        )
        entity.next_input_side = parse_lane_side_name(data["next_input_side"])
        entity.next_output_side = parse_lane_side_name(data["next_output_side"])
        sides_raw = _require_dict(data["sides"], "splitter.sides")
        expected_sides = frozenset((LaneSide.LEFT.json_key, LaneSide.RIGHT.json_key))
        _require_exact_keys(sides_raw, expected_sides, "splitter.sides")
        left_side = _deserialize_lane_pair(
            sides_raw[LaneSide.LEFT.json_key], "splitter.sides.left", seen_uids
        )
        right_side = _deserialize_lane_pair(
            sides_raw[LaneSide.RIGHT.json_key], "splitter.sides.right", seen_uids
        )
        entity.sides = (left_side, right_side)

    elif isinstance(entity, Inserter):
        state_raw = data["state"]
        if not isinstance(state_raw, str):
            raise ValueError(f"Expected string for inserter.state, got {state_raw!r}")
        try:
            state_label = InserterState(state_raw)
        except ValueError as exc:
            raise ValueError(f"Unknown inserter state: {state_raw!r}") from exc

        held_item = data["held_item"]
        held_uid = data["held_uid"]
        if held_item is None and held_uid is None:
            held: HeldItem | None = None
        elif held_item is not None and held_uid is not None:
            uid = require_strict_int(held_uid, "inserter.held_uid")
            if uid in seen_uids:
                raise ValueError(f"Duplicate item uid in save: {uid}")
            held = HeldItem(uid=uid, item_type=validate_item_name(held_item))
            seen_uids.add(uid)
        else:
            raise ValueError(
                "Inserter held_item and held_uid must both be set or both be null"
            )

        progress = require_strict_int(data["progress"], "inserter.progress")
        max_swing_progress = ticks_to_progress(entity.swing_ticks)
        if progress >= max_swing_progress:
            raise ValueError(
                f"Inserter progress {progress} must be < {max_swing_progress}"
            )
        entity.fsm_state = build_inserter_state(state_label, held, progress)

    elif isinstance(entity, Miner):
        progress = require_strict_int(data["progress"], "miner.progress")
        if progress < 0 or progress >= _MINER_NEEDED_PROGRESS:
            raise ValueError(
                f"Miner progress {progress} out of range 0..{_MINER_NEEDED_PROGRESS - 1}"
            )
        entity.progress = progress
        entity.output_buffer.load_counts(
            _require_dict(data["output_buffer"], "miner.output_buffer")
        )

    elif isinstance(entity, Assembler):
        recipe_id = data["recipe_id"]
        if recipe_id is not None:
            if not isinstance(recipe_id, str):
                raise ValueError(
                    f"Expected string or null for assembler.recipe_id: {recipe_id!r}"
                )
            entity.set_recipe(recipe_id)
        progress = require_strict_int(data["progress"], "assembler.progress")
        if progress < 0:
            raise ValueError(f"Negative assembler progress: {progress}")
        if recipe_id is None:
            if progress != 0:
                raise ValueError("Assembler without recipe cannot have non-zero progress")
        else:
            needed = get_recipe(recipe_id).total_progress()
            if progress >= needed:
                raise ValueError(
                    f"Assembler progress {progress} must be < {needed} for recipe {recipe_id!r}"
                )
        entity.progress = progress
        entity.input_buffer.load_counts(
            _require_dict(data["input_buffer"], "assembler.input_buffer")
        )
        entity.output_buffer.load_counts(
            _require_dict(data["output_buffer"], "assembler.output_buffer")
        )

    elif isinstance(entity, Chest):
        entity.inventory.load_counts(
            _require_dict(data["inventory"], "chest.inventory")
        )

    return entity


def world_to_dict(world: World) -> dict[str, Any]:
    entities_list = [_serialize_entity(entity) for entity in world.get_all_entities()]
    deposits_list = [
        {
            "x": deposit.x,
            "y": deposit.y,
            "item_type": deposit.item_type,
            "amount": deposit.amount,
        }
        for deposit in world.query_deposits()
    ]
    return {
        "version": SAVE_FORMAT_VERSION,
        "width": world.width,
        "height": world.height,
        "tick": world.tick,
        "next_item_uid": world.next_item_uid,
        "deposits": deposits_list,
        "entities": entities_list,
    }


def _parse_world_dict(data: Any) -> World:
    root = _require_dict(data, "save root")
    _require_exact_keys(root, _ROOT_KEYS, "save root")

    version = require_strict_int(root["version"], "version")
    if version != SAVE_FORMAT_VERSION:
        raise ValueError(
            f"Unsupported save version {version} (expected {SAVE_FORMAT_VERSION})"
        )

    width = require_strict_int(root["width"], "width")
    height = require_strict_int(root["height"], "height")
    tick = require_strict_int(root["tick"], "tick")
    next_item_uid = require_strict_int(root["next_item_uid"], "next_item_uid")

    if width <= 0 or height <= 0 or width > MAX_WORLD_DIM or height > MAX_WORLD_DIM:
        raise ValueError(
            f"World dimensions out of allowed range 1..{MAX_WORLD_DIM}: {width}x{height}"
        )
    if width * height > MAX_WORLD_CELLS:
        raise ValueError(
            f"World cell count {width * height} exceeds limit {MAX_WORLD_CELLS}"
        )
    if tick < 0:
        raise ValueError(f"Tick cannot be negative: {tick}")
    if next_item_uid <= 0:
        raise ValueError(f"next_item_uid must be positive: {next_item_uid}")

    deposits_raw = _require_list(root["deposits"], "deposits")
    entities_raw = _require_list(root["entities"], "entities")
    if len(deposits_raw) > width * height:
        raise ValueError(f"Too many deposits in save: {len(deposits_raw)}")
    if len(entities_raw) > MAX_SAVE_ENTITIES:
        raise ValueError(
            f"Entity count {len(entities_raw)} exceeds limit {MAX_SAVE_ENTITIES}"
        )

    world = World(width, height)
    world.tick = tick
    world.next_item_uid = next_item_uid

    for i, entry in enumerate(deposits_raw):
        ctx = f"deposits[{i}]"
        dep_data = _require_dict(entry, ctx)
        _require_exact_keys(dep_data, _DEPOSIT_KEYS, ctx)
        dx = require_strict_int(dep_data["x"], f"{ctx}.x")
        dy = require_strict_int(dep_data["y"], f"{ctx}.y")
        item_type = validate_item_name(dep_data["item_type"])
        amount = require_strict_int(dep_data["amount"], f"{ctx}.amount")

        if not world.in_bounds(dx, dy):
            raise ValueError(f"Deposit out of bounds: {(dx, dy)}")
        if (dx, dy) in world.deposits:
            raise ValueError(f"Duplicate deposit at {(dx, dy)}")

        world.deposits[(dx, dy)] = Deposit(
            x=dx, y=dy, item_type=item_type, amount=amount
        )

    seen_uids: set[int] = set()
    for entry in entities_raw:
        entity = _deserialize_entity(entry, seen_uids)
        if not world.add_entity(entity):
            raise ValueError(
                f"Cannot place {entity.entity_type.value} at {(entity.x, entity.y)} "
                f"(out of bounds or overlapping)"
            )

    if seen_uids and max(seen_uids) >= world.next_item_uid:
        raise ValueError(
            f"next_item_uid ({world.next_item_uid}) must be greater than "
            f"existing item uid ({max(seen_uids)})"
        )

    world.validate_spatial_index()
    return world


def world_from_dict(data: Any) -> World:
    try:
        return _parse_world_dict(data)
    except (ValueError, TypeError) as exc:
        raise PersistenceError(f"Schema validation failed: {exc}") from exc


def world_to_json(world: World) -> str:
    return json.dumps(world_to_dict(world), sort_keys=True, separators=(",", ":"))


def world_from_json(raw_json: str) -> World:
    if not isinstance(raw_json, str):
        raise PersistenceError(f"Expected JSON string, got {type(raw_json).__name__}")
    if len(raw_json) > MAX_SAVE_BYTES:
        raise PersistenceError(
            f"Save payload exceeds maximum size of {MAX_SAVE_BYTES} bytes"
        )
    try:
        encoded_len = len(raw_json.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise PersistenceError(f"Invalid Unicode in JSON string: {exc}") from exc
    if encoded_len > MAX_SAVE_BYTES:
        raise PersistenceError(
            f"Save payload exceeds maximum size of {MAX_SAVE_BYTES} bytes"
        )
    try:
        parsed = json.loads(raw_json)
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise PersistenceError(f"JSON parsing failed: {exc}") from exc
    return world_from_dict(parsed)


def _write_text_fsync(path: Path, content: str) -> None:
    with path.open("w", encoding="utf-8") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())


def _replace_file(src: Path, dst: Path) -> None:
    os.replace(src, dst)


def save_world_to_file(
    world: World,
    path: str | Path,
    *,
    write_fn: Callable[[Path, str], None] = _write_text_fsync,
    replace_fn: Callable[[Path, Path], None] = _replace_file,
) -> None:
    try:
        file_path = Path(path)
    except (TypeError, ValueError) as exc:
        raise PersistenceError(f"Invalid save path {path!r}: {exc}") from exc

    payload = world_to_json(world)
    tmp_path: Path | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            dir=file_path.parent,
            prefix=f".{file_path.name}.",
            suffix=".tmp",
        )
        os.close(fd)
        tmp_path = Path(tmp_name)
        write_fn(tmp_path, payload)
        replace_fn(tmp_path, file_path)
    except (OSError, ValueError) as exc:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise PersistenceError(f"Failed to save world to {file_path}: {exc}") from exc
    except BaseException:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise


def load_world_from_file(path: str | Path) -> World:
    try:
        file_path = Path(path)
    except (TypeError, ValueError) as exc:
        raise PersistenceError(f"Invalid save path {path!r}: {exc}") from exc

    try:
        with file_path.open("rb") as handle:
            raw_bytes = handle.read(MAX_SAVE_BYTES + 1)
    except (OSError, ValueError) as exc:
        raise PersistenceError(f"Failed to read save file {file_path}: {exc}") from exc

    if len(raw_bytes) > MAX_SAVE_BYTES:
        raise PersistenceError(
            f"Save file exceeds maximum size of {MAX_SAVE_BYTES} bytes"
        )

    try:
        raw_json = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PersistenceError(
            f"Invalid UTF-8 in save file {file_path}: {exc}"
        ) from exc

    return world_from_json(raw_json)