import copy
from dataclasses import FrozenInstanceError
import json
from pathlib import Path
from typing import Any

import pytest

import factory_engine.persistence as persistence_mod
from factory_engine import (
    Direction,
    EntityType,
    FactoryEngine,
    LaneSide,
    PersistenceError,
)
from factory_engine.constants import (
    CHEST_ITEM_LIMIT,
    DROP_POS,
    MAX_POS,
    SAVE_FORMAT_VERSION,
)
from factory_engine.persistence import save_world_to_file
from factory_engine.views import belt_item_world_coords


def _build_sample_factory() -> FactoryEngine:
    e = FactoryEngine(14, 10)
    e.add_resource_patch(1, 2, 2, 2, "iron-ore", 15)

    assert e.place_entity("generator", 0, 6)
    assert e.place_entity("pole", 2, 4)
    assert e.place_entity("pole", 7, 4)
    assert e.place_entity("miner", 1, 2)
    assert e.place_entity("inserter", 3, 2, "E", tier=2)
    assert e.place_entity("belt", 4, 2, "E", tier=2)
    assert e.place_entity("inserter", 5, 2, "E")
    assert e.place_entity("assembler", 6, 1)
    assert e.set_recipe(6, 1, "iron-plate")
    assert e.place_entity("inserter", 9, 2, "E")
    assert e.place_entity("chest", 10, 2)

    assert e.drop_item_on_belt(4, 2, "iron-ore", LaneSide.LEFT)
    e.tick(180)
    return e


def _valid_base_payload() -> dict[str, Any]:
    return {
        "version": SAVE_FORMAT_VERSION,
        "width": 5,
        "height": 5,
        "tick": 0,
        "next_item_uid": 10,
        "deposits": [],
        "entities": [],
    }


def test_json_round_trip_schema_v2_and_determinism(tmp_path: Path):
    e1 = _build_sample_factory()
    payload = e1.to_dict()
    assert payload["version"] == SAVE_FORMAT_VERSION
    assert "deposits" in payload
    belt_entry = next(ent for ent in payload["entities"] if ent["type"] == "belt")
    assert set(belt_entry["lanes"].keys()) == {"left", "right"}
    assert belt_entry["tier"] == 2

    save_file = tmp_path / "factory.json"
    e1.save(save_file)

    e2 = FactoryEngine.load(save_file)
    assert e2.to_json() == e1.to_json()
    assert e2.snapshot() == e1.snapshot()
    assert e2.count_all_items() == e1.count_all_items()
    e2.validate_state()

    e1.tick(300)
    e2.tick(300)
    assert e2.to_json() == e1.to_json()
    assert e2.snapshot() == e1.snapshot()
    e2.validate_state()


def test_round_trip_preserves_pos_zero_and_single_item_buffers(tmp_path: Path):
    """Kill persistence buffer/boundary mutants: pos=0, count=1 across chest, miner, and assembler."""
    payload = {
        "version": SAVE_FORMAT_VERSION,
        "width": 10,
        "height": 6,
        "tick": 0,
        "next_item_uid": 10,
        "deposits": [{"x": 0, "y": 0, "item_type": "iron-ore", "amount": 1}],
        "entities": [
            {"type": "miner", "x": 0, "y": 0, "progress": 0, "output_buffer": {"iron-ore": 1}},
            {
                "type": "assembler",
                "x": 3,
                "y": 0,
                "recipe_id": "iron-plate",
                "progress": 0,
                "input_buffer": {"iron-ore": 1},
                "output_buffer": {"iron-plate": 1},
            },
            {"type": "chest", "x": 7, "y": 0, "inventory": {"gear": 1}},
            {
                "type": "belt",
                "x": 0,
                "y": 3,
                "direction": "E",
                "tier": 1,
                "lanes": {
                    "left": [
                        {"uid": 1, "item_type": "iron-ore", "pos": 128},
                        {"uid": 2, "item_type": "iron-ore", "pos": 0},
                    ],
                    "right": [{"uid": 3, "item_type": "iron-plate", "pos": 255}],
                },
            },
        ],
    }

    e1 = FactoryEngine.from_dict(payload)
    assert e1.count_all_items() == {"gear": 1, "iron-ore": 4, "iron-plate": 2}
    save_file = tmp_path / "edge_counts.json"
    e1.save(save_file)
    e2 = FactoryEngine.load(save_file)
    assert e2.snapshot() == e1.snapshot()
    assert e2.count_all_items() == {"gear": 1, "iron-ore": 4, "iron-plate": 2}
    e2.validate_state()


def test_corrupted_saves_raise_persistence_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    base = _build_sample_factory().to_dict()

    with pytest.raises(PersistenceError):
        FactoryEngine.from_json("{not valid json")
    with pytest.raises(PersistenceError):
        FactoryEngine.from_json("[]")
    with pytest.raises(PersistenceError):
        FactoryEngine.from_json("[" * 2000 + "]" * 2000)
    with pytest.raises(PersistenceError):
        FactoryEngine.from_json("1" * 5000)

    bad_utf8 = tmp_path / "bad_utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe\xfd")
    with pytest.raises(PersistenceError):
        FactoryEngine.load(bad_utf8)

    with pytest.raises(PersistenceError):
        FactoryEngine.load(tmp_path / "missing.json")

    monkeypatch.setattr(persistence_mod, "MAX_SAVE_BYTES", 64)
    with pytest.raises(PersistenceError):
        FactoryEngine.from_json(" " * 65)
    oversized = tmp_path / "oversized.json"
    oversized.write_text(" " * 65, encoding="utf-8")
    with pytest.raises(PersistenceError):
        FactoryEngine.load(oversized)
    monkeypatch.undo()

    bad_ver = copy.deepcopy(base)
    bad_ver["version"] = SAVE_FORMAT_VERSION + 99
    with pytest.raises(PersistenceError):
        FactoryEngine.from_dict(bad_ver)

    bad_bool = copy.deepcopy(base)
    bad_bool["tick"] = True
    with pytest.raises(PersistenceError):
        FactoryEngine.from_dict(bad_bool)

    dup_uid = copy.deepcopy(base)
    for ent in dup_uid["entities"]:
        if ent["type"] == "belt":
            ent["lanes"]["right"] = [
                {"uid": 1, "item_type": "iron-ore", "pos": 100},
                {"uid": 1, "item_type": "iron-ore", "pos": 200},
            ]
            break
    with pytest.raises(PersistenceError):
        FactoryEngine.from_dict(dup_uid)

    overlap = copy.deepcopy(base)
    overlap["entities"].append({"type": "chest", "x": 1, "y": 2, "inventory": {}})
    with pytest.raises(PersistenceError):
        FactoryEngine.from_dict(overlap)

    # Cross-tile spacing violation caught by Stage 6 validation in _from_loaded_world.
    cross_tile = _valid_base_payload()
    cross_tile["entities"] = [
        {
            "type": "belt",
            "x": 0,
            "y": 0,
            "direction": "E",
            "tier": 1,
            "lanes": {"left": [{"uid": 1, "item_type": "iron-ore", "pos": 250}], "right": []},
        },
        {
            "type": "belt",
            "x": 1,
            "y": 0,
            "direction": "E",
            "tier": 1,
            "lanes": {"left": [{"uid": 2, "item_type": "iron-ore", "pos": 10}], "right": []},
        },
    ]
    with pytest.raises(PersistenceError):
        FactoryEngine.from_dict(cross_tile)


@pytest.mark.parametrize(
    "patch",
    [
        {"tick": -1},
        {"next_item_uid": 0},
        {"deposits": [{"x": 99, "y": 0, "item_type": "iron-ore", "amount": 5}]},
        {"deposits": [{"x": 1, "y": 1, "item_type": "iron-ore", "amount": 0}]},
        {"deposits": [{"x": 1, "y": 1, "item_type": 123, "amount": 5}]},
        {
            "deposits": [
                {"x": 1, "y": 1, "item_type": "iron-ore", "amount": 5},
                {"x": 1, "y": 1, "item_type": "iron-ore", "amount": 5},
            ]
        },
        {
            "entities": [
                {"type": "belt", "x": 0, "y": 0, "direction": "E", "lanes": {"left": [], "right": []}}
            ]
        },
        {
            "entities": [
                {"type": "belt", "x": 0, "y": 0, "direction": "E", "tier": 1, "lanes": [[], []]}
            ]
        },
        {
            "entities": [
                {"type": "belt", "x": 0, "y": 0, "direction": "E", "tier": 1, "lanes": {"left": []}}
            ]
        },
        {
            "entities": [
                {
                    "type": "belt",
                    "x": 0,
                    "y": 0,
                    "direction": "E",
                    "tier": 1,
                    "lanes": {
                        "left": [{"uid": 1, "item_type": "iron-ore", "pos": "100"}],
                        "right": [],
                    },
                }
            ]
        },
        {
            "entities": [
                {
                    "type": "inserter",
                    "x": 0,
                    "y": 0,
                    "direction": "E",
                    "tier": 1,
                    "state": "BAD",
                    "held_item": None,
                    "held_uid": None,
                    "progress": 0,
                }
            ]
        },
        {
            "entities": [
                {
                    "type": "inserter",
                    "x": 0,
                    "y": 0,
                    "direction": "E",
                    "tier": 1,
                    "state": "IDLE",
                    "held_item": None,
                    "held_uid": 7,
                    "progress": 0,
                }
            ]
        },
        {
            "entities": [
                {
                    "type": "inserter",
                    "x": 0,
                    "y": 0,
                    "direction": "E",
                    "tier": 1,
                    "state": "IDLE",
                    "held_item": "iron-ore",
                    "held_uid": 1,
                    "progress": 0,
                }
            ]
        },
        {
            "entities": [
                {
                    "type": "inserter",
                    "x": 0,
                    "y": 0,
                    "direction": "E",
                    "tier": 1,
                    "state": "WAIT_DROP",
                    "held_item": "iron-ore",
                    "held_uid": 1,
                    "progress": 100,
                }
            ]
        },
        {
            "entities": [
                {"type": "miner", "x": 0, "y": 0, "progress": -5, "output_buffer": {}}
            ]
        },
        {
            "entities": [
                {"type": "miner", "x": 0, "y": 0, "progress": 0, "output_buffer": {"iron-ore": "1"}}
            ]
        },
        {
            "entities": [
                {
                    "type": "assembler",
                    "x": 0,
                    "y": 0,
                    "recipe_id": None,
                    "progress": 100,
                    "input_buffer": {},
                    "output_buffer": {},
                }
            ]
        },
        {
            "entities": [
                {
                    "type": "assembler",
                    "x": 0,
                    "y": 0,
                    "recipe_id": "gear",
                    "progress": 0,
                    "input_buffer": {"iron-plate": -1},
                    "output_buffer": {},
                }
            ]
        },
        {
            "entities": [
                {
                    "type": "assembler",
                    "x": 0,
                    "y": 0,
                    "recipe_id": "gear",
                    "progress": 0,
                    "input_buffer": {},
                    "output_buffer": {"gear": "2"},
                }
            ]
        },
        {
            "entities": [
                {"type": "chest", "x": 0, "y": 0, "inventory": {"iron-ore": -1}}
            ]
        },
        {
            "entities": [
                {
                    "type": "chest",
                    "x": 0,
                    "y": 0,
                    "inventory": {"iron-ore": CHEST_ITEM_LIMIT + 1},
                }
            ]
        },
        {
            "next_item_uid": 5,
            "entities": [
                {
                    "type": "belt",
                    "x": 0,
                    "y": 0,
                    "direction": "E",
                    "tier": 1,
                    "lanes": {
                        "left": [{"uid": 5, "item_type": "iron-ore", "pos": 100}],
                        "right": [],
                    },
                }
            ],
        },
    ],
)
def test_invalid_save_payloads(patch: dict[str, Any], tmp_path: Path):
    # First prove the tick=0 base save itself loads cleanly so tick-0 bugs cannot mask failures.
    base_engine = FactoryEngine.from_dict(_valid_base_payload())
    assert base_engine.get_tick() == 0

    data = _valid_base_payload()
    data.update(patch)
    raw = json.dumps(data)
    save_file = tmp_path / "invalid.json"
    save_file.write_text(raw, encoding="utf-8")

    with pytest.raises(PersistenceError):
        FactoryEngine.from_dict(data)
    with pytest.raises(PersistenceError):
        FactoryEngine.from_json(raw)
    with pytest.raises(PersistenceError):
        FactoryEngine.load(save_file)


def test_missing_required_root_keys_rejected():
    for key in ("version", "width", "height", "tick", "next_item_uid", "deposits", "entities"):
        data = _valid_base_payload()
        del data[key]
        with pytest.raises(PersistenceError):
            FactoryEngine.from_dict(data)


def test_atomic_save_fault_injection(tmp_path: Path):
    save_file = tmp_path / "world.json"

    e_good = _build_sample_factory()
    e_good.save(save_file)
    original_json = save_file.read_text(encoding="utf-8")

    e_new = _build_sample_factory()
    e_new.tick(50)
    expected_new_json = e_new.to_json()

    def fail_mid_write(path: Path, content: str) -> None:
        path.write_text(content[:25], encoding="utf-8")
        raise OSError("simulated write failure")

    def fail_replace(src: Path, dst: Path) -> None:
        raise OSError("simulated replace failure")

    with pytest.raises(PersistenceError):
        save_world_to_file(e_new._world, save_file, write_fn=fail_mid_write)
    assert list(tmp_path.iterdir()) == [save_file]
    assert save_file.read_text(encoding="utf-8") == original_json
    assert e_new.to_json() == expected_new_json

    with pytest.raises(PersistenceError):
        save_world_to_file(e_new._world, save_file, replace_fn=fail_replace)
    assert list(tmp_path.iterdir()) == [save_file]
    assert save_file.read_text(encoding="utf-8") == original_json
    assert e_new.to_json() == expected_new_json

    # Real OS fault: attempting to replace an existing directory raises PersistenceError cleanly.
    dir_target = tmp_path / "dir_target"
    dir_target.mkdir()
    with pytest.raises(PersistenceError):
        e_new.save(dir_target)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["dir_target", "world.json"]
    assert e_new.to_json() == expected_new_json

    # Old file still loads intact before retry, and retry succeeds cleanly.
    restored_old = FactoryEngine.load(save_file)
    assert restored_old.get_tick() == e_good.get_tick()

    e_new.save(save_file)
    restored_new = FactoryEngine.load(save_file)
    assert restored_new.to_json() == expected_new_json
    assert restored_new.snapshot() == e_new.snapshot()


def test_save_load_preserves_inserter_mid_swing():
    e1 = FactoryEngine(8, 8)
    assert e1.place_entity("generator", 0, 4)
    assert e1.place_entity("pole", 2, 2)
    assert e1.place_entity("chest", 1, 1)
    assert e1.place_entity("inserter", 2, 1, "E")
    assert e1.place_entity("belt", 3, 1, "E")
    assert e1.insert_into_chest(1, 1, "iron-ore", 1)

    e1.tick(4)
    ins1 = e1.get_entity_at(2, 1)
    assert ins1 is not None
    assert ins1.held_item == "iron-ore"
    assert ins1.progress > 0

    e2 = FactoryEngine.from_json(e1.to_json())
    assert e2.to_json() == e1.to_json()
    assert e2.snapshot() == e1.snapshot()

    e1.tick(40)
    e2.tick(40)
    assert e2.to_json() == e1.to_json()
    assert e2.count_all_items() == {"iron-ore": 1}
    e2.validate_state()


def test_views_snapshot_immutability_and_rect_filtering():
    e = _build_sample_factory()
    snap = e.snapshot()

    assert snap.tick == e.get_tick()
    assert len(snap.entities) == len(e.get_entities())
    assert len(snap.belt_items) == len(e.get_belt_items())

    with pytest.raises(FrozenInstanceError):
        snap.tick = 999  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        snap.entities[0].x = 99  # type: ignore[misc]

    sub_ents = e.get_entities(rect=(0, 5, 2, 3))
    assert {ent.entity_type for ent in sub_ents} == {EntityType.GENERATOR}

    # Empty region filters out entities, networks, and wire edges.
    empty_snap = e.snapshot(rect=(12, 8, 2, 2))
    assert empty_snap.entities == ()
    assert empty_snap.belt_items == ()
    assert empty_snap.deposits == ()
    assert empty_snap.power_networks == ()
    assert empty_snap.wire_edges == ()

    # Region containing a pole keeps its network and incident wire edge.
    pole_snap = e.snapshot(rect=(2, 4, 1, 1))
    assert len(pole_snap.power_networks) == 1
    assert len(pole_snap.wire_edges) == 1


@pytest.mark.parametrize(
    ("direction", "lane", "pos", "expected_x", "expected_y"),
    [
        (Direction.E, LaneSide.LEFT, DROP_POS, 2.5, 3.25),
        (Direction.E, LaneSide.RIGHT, DROP_POS, 2.5, 3.75),
        (Direction.E, LaneSide.LEFT, 0, 2.0, 3.25),
        (Direction.W, LaneSide.LEFT, DROP_POS, 2.5, 3.75),
        (Direction.W, LaneSide.RIGHT, DROP_POS, 2.5, 3.25),
        (Direction.W, LaneSide.LEFT, 0, 3.0, 3.75),
        (Direction.S, LaneSide.LEFT, DROP_POS, 2.75, 3.5),
        (Direction.S, LaneSide.RIGHT, DROP_POS, 2.25, 3.5),
        (Direction.S, LaneSide.LEFT, 0, 2.75, 3.0),
        (Direction.N, LaneSide.LEFT, DROP_POS, 2.25, 3.5),
        (Direction.N, LaneSide.RIGHT, DROP_POS, 2.75, 3.5),
        (Direction.N, LaneSide.LEFT, 0, 2.25, 4.0),
    ],
)
def test_belt_world_coords_exact_for_all_directions(
    direction: Direction,
    lane: LaneSide,
    pos: int,
    expected_x: float,
    expected_y: float,
):
    wx, wy = belt_item_world_coords(2, 3, direction, lane, pos)
    assert wx == pytest.approx(expected_x)
    assert wy == pytest.approx(expected_y)


def test_view_queries_and_coord_guards():
    e = FactoryEngine(10, 10)
    assert e.get_entity_at(9, 9) is None

    e.add_resource_patch(0, 0, 2, 2, "iron-ore", 10)
    e.add_resource_patch(7, 7, 2, 2, "iron-ore", 10)
    deposits = e.get_deposits(rect=(0, 0, 2, 2))
    assert len(deposits) == 4
    assert all(d.item_type == "iron-ore" for d in deposits)

    for x, direction in ((0, "E"), (2, "W"), (4, "S"), (6, "N")):
        assert e.place_entity("belt", x, 3, direction)
        assert e.drop_item_on_belt(x, 3, "iron-ore", LaneSide.LEFT)
        assert e.drop_item_on_belt(x, 3, "iron-plate", LaneSide.RIGHT)

    assert len(e.get_belt_items()) == 8
    assert e.get_entities(entity_type="belt") == e.get_entities()
    assert e.get_entities(entity_type="chest") == ()
    assert e.get_power_summary() == {
        "network_count": 0,
        "wire_count": 0,
        "total_production_kw": 0,
        "total_consumption_kw": 0,
    }

    with pytest.raises(ValueError):
        belt_item_world_coords(0, 0, Direction.E, LaneSide.LEFT, MAX_POS + 1)
    with pytest.raises(ValueError):
        belt_item_world_coords(0, 0, Direction.E, LaneSide.LEFT, -1)