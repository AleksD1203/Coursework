import copy
import math

import pytest

from factory_engine import (
    Direction,
    FactoryEngine,
    InserterState,
    LaneSide,
    PersistenceError,
)
from factory_engine.constants import (
    DROP_POS,
    ITEM_SPACING,
    MAX_POS,
    SATISFACTION_ONE,
    SAVE_FORMAT_VERSION,
    get_inserter_swing_ticks,
    get_recipe,
)
from factory_engine.entities import DeadEndLink, StraightLink
from factory_engine.views import belt_item_world_coords


def _build_overloaded_grid(width: int = 28, height: int = 10) -> FactoryEngine:
    """Create a single power network with 1 generator (900 kW) and 16 miners (1440 kW)."""
    e = FactoryEngine(width, height)
    assert e.place_entity("generator", 0, 0)
    assert e.place_entity("pole", 2, 2)

    for px in (7, 12, 17, 22):
        assert e.place_entity("pole", px, 2)
        assert e.place_entity("miner", px - 2, 0)
        assert e.place_entity("miner", px + 1, 0)
        assert e.place_entity("miner", px - 2, 3)
        assert e.place_entity("miner", px + 1, 3)
    return e


def test_s1_world_coords_monotonic_and_handedness_all_directions():
    for direction in Direction:
        dx, dy = direction.delta()
        lx, ly = direction.turn_left().delta()

        x0, y0 = belt_item_world_coords(5, 5, direction, LaneSide.LEFT, 0)
        x1, y1 = belt_item_world_coords(5, 5, direction, LaneSide.LEFT, MAX_POS)
        rx0, ry0 = belt_item_world_coords(5, 5, direction, LaneSide.RIGHT, 0)

        # Forward progress must project positively onto the travel vector (dx, dy).
        forward_proj = (x1 - x0) * dx + (y1 - y0) * dy
        assert forward_proj > 0.9

        # LEFT lane must lie strictly on the turn_left() side relative to RIGHT lane.
        left_proj = (x0 - rx0) * lx + (y0 - ry0) * ly
        assert left_proj == pytest.approx(0.5)


def test_s2_schema_v2_rejects_legacy_v1_layout_and_preserves_lane_keys():
    e = FactoryEngine(4, 4)
    assert e.place_entity("belt", 0, 0, "E")
    assert e.drop_item_on_belt(0, 0, "iron-ore", LaneSide.LEFT)
    e.tick(10)
    assert e.drop_item_on_belt(0, 0, "iron-plate", LaneSide.LEFT)

    payload = e.to_dict()
    assert payload["version"] == SAVE_FORMAT_VERSION
    assert "deposits" in payload and "resources" not in payload

    belt_data = payload["entities"][0]
    assert set(belt_data["lanes"].keys()) == {"left", "right"}
    positions = [it["pos"] for it in belt_data["lanes"]["left"]]
    assert positions == sorted(positions, reverse=True)

    # Legacy v1 shape ("resources" + list-based lanes) must be rejected.
    legacy = copy.deepcopy(payload)
    legacy["resources"] = legacy.pop("deposits")
    with pytest.raises(PersistenceError):
        FactoryEngine.from_dict(legacy)

    list_lanes = copy.deepcopy(payload)
    list_lanes["entities"][0]["lanes"] = [[], []]
    with pytest.raises(PersistenceError):
        FactoryEngine.from_dict(list_lanes)


def test_s3_partial_satisfaction_scales_inserter_and_assembler_exactly():
    # Part A: Inserter under partial power accumulates progress == k * sat without losing ticks.
    e_ins = _build_overloaded_grid()
    assert e_ins.place_entity("chest", 0, 4)
    assert e_ins.place_entity("inserter", 1, 4, "E")
    assert e_ins.place_entity("chest", 2, 4)
    assert e_ins.insert_into_chest(0, 4, "iron-ore", 1)

    ins = e_ins.get_entity_at(1, 4)
    assert ins is not None
    sat = ins.satisfaction
    assert 0 < sat < SATISFACTION_ONE

    swing_ticks = get_inserter_swing_ticks(1)
    e_ins.tick(1)
    ins = e_ins.get_entity_at(1, 4)
    assert ins is not None and ins.state is InserterState.SWING_TO_DROP

    # At full power this would already have dropped; under partial power it must still swing.
    e_ins.tick(swing_ticks)
    ins = e_ins.get_entity_at(1, 4)
    dst = e_ins.get_entity_at(2, 4)
    assert ins is not None and dst is not None
    assert ins.state is InserterState.SWING_TO_DROP
    assert ins.progress == swing_ticks * sat
    assert dst.inventory_dict() == {}

    total_swing_ticks = math.ceil((swing_ticks * SATISFACTION_ONE) / sat)
    e_ins.tick(total_swing_ticks - swing_ticks)
    dst = e_ins.get_entity_at(2, 4)
    assert dst is not None and dst.inventory_dict() == {"iron-ore": 1}
    e_ins.validate_state()

    # Part B: Assembler under partial power crafts on the exact ceiling tick.
    e_asm = _build_overloaded_grid()
    assert e_asm.place_entity("chest", 0, 4)
    assert e_asm.place_entity("inserter", 1, 4, "E")
    assert e_asm.place_entity("assembler", 2, 3)
    assert e_asm.set_recipe(2, 3, "gear")
    assert e_asm.insert_into_chest(0, 4, "iron-plate", 2)

    asm = e_asm.get_entity_at(2, 3)
    assert asm is not None
    asm_sat = asm.satisfaction
    assert 0 < asm_sat < SATISFACTION_ONE

    for _ in range(200):
        e_asm.tick(1)
        asm = e_asm.get_entity_at(2, 3)
        assert asm is not None
        if asm.input_dict().get("iron-plate", 0) == 2:
            break
    else:
        pytest.fail("Inserter failed to feed 2 iron-plates into assembler")

    assert asm is not None
    start_progress = asm.progress
    total_needed = get_recipe("gear").total_progress()
    remaining_ticks = math.ceil((total_needed - start_progress) / asm_sat)
    assert remaining_ticks > 1

    e_asm.tick(remaining_ticks - 1)
    asm = e_asm.get_entity_at(2, 3)
    assert asm is not None
    assert asm.output_dict() == {}
    assert asm.progress == start_progress + (remaining_ticks - 1) * asm_sat

    e_asm.tick(1)
    asm = e_asm.get_entity_at(2, 3)
    assert asm is not None
    assert asm.output_dict() == {"gear": 1}
    e_asm.validate_state()


def test_s4_t_junction_side_load_yields_to_straight_and_resumes_on_gap():
    e = FactoryEngine(6, 4)
    for x in range(4):
        assert e.place_entity("belt", x, 1, "E")
    assert e.place_entity("belt", 1, 2, "N")

    # Fill straight RIGHT lane so side-loader at (1, 2) must wait, then resume once gap opens.
    assert e.drop_item_on_belt(0, 1, "iron-ore", LaneSide.RIGHT)
    assert e.drop_item_on_belt(1, 2, "iron-plate", LaneSide.LEFT)

    entered = False
    for _ in range(80):
        e.tick(1)
        e.validate_state()
        by_type = {it.item_type: it for it in e.get_belt_items()}
        assert len(by_type) == 2
        if (by_type["iron-plate"].tile_x, by_type["iron-plate"].tile_y) == (1, 1):
            if not entered:
                assert by_type["iron-plate"].lane is LaneSide.RIGHT
                assert by_type["iron-plate"].pos == DROP_POS
                entered = True
            if (by_type["iron-ore"].tile_x, by_type["iron-ore"].tile_y) == (1, 1):
                assert abs(by_type["iron-ore"].pos - by_type["iron-plate"].pos) >= ITEM_SPACING

    assert entered


def test_s5_topology_invalidation_clears_dangling_links_and_power_immediately():
    e = FactoryEngine(6, 4)
    assert e.place_entity("belt", 0, 0, "E")
    assert e.place_entity("belt", 1, 0, "E")
    assert e.place_entity("belt", 2, 0, "E")
    assert e.drop_item_on_belt(0, 0, "iron-ore", LaneSide.LEFT)
    e.tick(1)

    b0 = e._world.get_belt_at(0, 0)
    b1_old = e._world.get_belt_at(1, 0)
    assert b0 is not None and b1_old is not None
    assert b0.link == StraightLink(b1_old)

    # Remove middle belt: b0 must unlink cleanly and stall at MAX_POS instead of feeding ghost b1_old.
    assert e.remove_entity(1, 0)
    e.tick(40)
    e.validate_state()
    assert isinstance(b0.link, DeadEndLink)
    front = b0.get_lane(LaneSide.LEFT).front_item()
    assert front is not None and front.pos == MAX_POS

    # Re-place a new belt at (1, 0) facing S: b0 must relink to the NEW object and transfer the item.
    assert e.place_entity("belt", 1, 0, "S")
    b1_new = e._world.get_belt_at(1, 0)
    assert b1_new is not None and b1_new is not b1_old
    e.tick(1)
    e.validate_state()
    assert b0.link == StraightLink(b1_new)
    assert b1_new.get_lane(LaneSide.LEFT).count() == 1

    # Power invalidation must reflect immediately on query without waiting for a tick.
    assert e.place_entity("generator", 0, 2)
    assert e.place_entity("pole", 2, 2)
    assert e.place_entity("miner", 3, 2)
    miner = e.get_entity_at(3, 2)
    assert miner is not None and miner.satisfaction == SATISFACTION_ONE

    assert e.remove_entity(2, 2)
    miner = e.get_entity_at(3, 2)
    assert miner is not None and miner.satisfaction == 0


def test_s6_persistence_rejects_lane_clumping_curve_overlap_and_cross_entity_uid_dup():
    base = {
        "version": SAVE_FORMAT_VERSION,
        "width": 5,
        "height": 5,
        "tick": 0,
        "next_item_uid": 20,
        "deposits": [],
        "entities": [],
    }

    # 1. Intra-tile spacing violation (200 - 140 = 60 < ITEM_SPACING).
    clumped = copy.deepcopy(base)
    clumped["entities"] = [
        {
            "type": "belt",
            "x": 0,
            "y": 0,
            "direction": "E",
            "tier": 1,
            "lanes": {
                "left": [
                    {"uid": 1, "item_type": "iron-ore", "pos": 200},
                    {"uid": 2, "item_type": "iron-ore", "pos": 200 - ITEM_SPACING + 1},
                ],
                "right": [],
            },
        }
    ]
    with pytest.raises(PersistenceError):
        FactoryEngine.from_dict(clumped)

    # 2. Cross-tile spacing violation around a 90-degree curve.
    curve_overlap = copy.deepcopy(base)
    curve_overlap["entities"] = [
        {
            "type": "belt",
            "x": 0,
            "y": 0,
            "direction": "E",
            "tier": 1,
            "lanes": {
                "left": [{"uid": 1, "item_type": "iron-ore", "pos": 240}],
                "right": [],
            },
        },
        {
            "type": "belt",
            "x": 1,
            "y": 0,
            "direction": "S",
            "tier": 1,
            "lanes": {
                "left": [{"uid": 2, "item_type": "iron-ore", "pos": 20}],
                "right": [],
            },
        },
    ]
    with pytest.raises(PersistenceError):
        FactoryEngine.from_dict(curve_overlap)

    # 3. Duplicate UID shared between a belt item and an inserter's held_uid.
    cross_uid = copy.deepcopy(base)
    cross_uid["entities"] = [
        {
            "type": "belt",
            "x": 0,
            "y": 0,
            "direction": "E",
            "tier": 1,
            "lanes": {
                "left": [{"uid": 7, "item_type": "iron-ore", "pos": 100}],
                "right": [],
            },
        },
        {
            "type": "inserter",
            "x": 2,
            "y": 0,
            "direction": "E",
            "tier": 1,
            "state": "WAIT_DROP",
            "held_item": "iron-ore",
            "held_uid": 7,
            "progress": 0,
        },
    ]
    with pytest.raises(PersistenceError):
        FactoryEngine.from_dict(cross_uid)


def test_s7_round_trip_preserves_tier_held_uid_progress_and_uid_counter():
    e1 = FactoryEngine(14, 10)
    e1.add_resource_patch(1, 2, 2, 2, "iron-ore", 20)
    assert e1.place_entity("generator", 0, 6)
    assert e1.place_entity("pole", 2, 4)
    assert e1.place_entity("pole", 6, 4)
    assert e1.place_entity("miner", 1, 2)
    assert e1.place_entity("inserter", 3, 2, "E", tier=2)
    assert e1.place_entity("belt", 4, 2, "E", tier=2)
    assert e1.place_entity("chest", 5, 1)
    assert e1.place_entity("inserter", 5, 2, "E", tier=2)
    assert e1.place_entity("assembler", 6, 1)
    assert e1.set_recipe(6, 1, "iron-plate")
    assert e1.drop_item_on_belt(4, 2, "iron-ore", LaneSide.LEFT)

    # Advance until miner, assembler, and tier-2 inserter all hold non-zero internal state.
    for _ in range(300):
        e1.tick(1)
        ins_raw = e1._world.get_entity_at(3, 2)
        miner_raw = e1._world.get_entity_at(1, 2)
        asm_raw = e1._world.get_entity_at(6, 1)
        if (
            ins_raw is not None
            and getattr(ins_raw, "held", None) is not None
            and getattr(miner_raw, "progress", 0) > 0
            and getattr(asm_raw, "progress", 0) > 0
        ):
            break
    else:
        pytest.fail("Failed to reach mid-cycle state across miner, inserter, and assembler")

    e2 = FactoryEngine.from_json(e1.to_json())
    assert e2.to_json() == e1.to_json()
    assert e2._world.next_item_uid == e1._world.next_item_uid

    ins1 = e1._world.get_entity_at(3, 2)
    ins2 = e2._world.get_entity_at(3, 2)
    belt2 = e2._world.get_belt_at(4, 2)
    miner1 = e1._world.get_entity_at(1, 2)
    miner2 = e2._world.get_entity_at(1, 2)
    asm1 = e1._world.get_entity_at(6, 1)
    asm2 = e2._world.get_entity_at(6, 1)

    assert ins1 is not None and ins2 is not None and belt2 is not None
    assert miner1 is not None and miner2 is not None
    assert asm1 is not None and asm2 is not None
    assert getattr(ins2, "held") == getattr(ins1, "held")
    assert ins2.tier == 2 and belt2.tier == 2
    assert getattr(miner2, "progress") == getattr(miner1, "progress") > 0
    assert getattr(asm2, "progress") == getattr(asm1, "progress") > 0

    e1.tick(120)
    e2.tick(120)
    assert e2.to_json() == e1.to_json()
    e2.validate_state()
