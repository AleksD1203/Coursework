import copy

import pytest

from hypothesis import given, settings, strategies as st
from factory_engine import (
    Direction,
    EntityType,
    FactoryEngine,
    InserterState,
    LaneSide,
    PersistenceError,
    Rect,
)
from factory_engine.buffers import ItemBuffer
from pathlib import Path
from factory_engine.constants import (
    ASSEMBLER_OUTPUT_TOTAL_LIMIT,
    MAX_POS,
    MAX_WORLD_DIM,
    SAVE_FORMAT_VERSION,
    DROP_POS,
    ITEM_SPACING,
    TILE_LEN,
    CHEST_ITEM_LIMIT, 
    MINER_TIME_TICKS, 
    ticks_to_progress,
    get_belt_speed,
    get_inserter_swing_ticks,
    get_entity_size,
    parse_direction,
    parse_rect,
)
from factory_engine.entities import (
    Assembler,
    Belt,
    BeltItem,
    DeadEndLink,
    Deposit,
    Lane,
    Miner,
    Splitter,
    SplitterInputLink,
    StraightLink,
)
from factory_engine.inserters import (
    HeldItem,
    SwingingBackState,
    SwingingToDropState,
    build_inserter_state,
)
import factory_engine.persistence as persistence_mod


def test_validate_state_rejects_corrupted_world_index():
    # Negative tick / invalid next_item_uid / negative topology_version
    for attr, bad_val in (("tick", -1), ("next_item_uid", 0), ("topology_version", -1)):
        e = FactoryEngine(6, 6)
        setattr(e._world, attr, bad_val)
        with pytest.raises(ValueError):
            e._world.validate_spatial_index()

    # Entity origin key mismatch
    e = FactoryEngine(6, 6)
    assert e.place_entity("chest", 1, 1)
    chest = e._world.entities.pop((1, 1))
    e._world.entities[(2, 2)] = chest
    with pytest.raises(ValueError, match="origin mismatch"):
        e._world.validate_spatial_index()

    # Entity cell out of bounds
    e = FactoryEngine(6, 6)
    assert e.place_entity("chest", 1, 1)
    chest = e._world.entities.pop((1, 1))
    chest.x = 99
    e._world.entities[(99, 1)] = chest
    with pytest.raises(ValueError, match="out of bounds"):
        e._world.validate_spatial_index()

    # Overlapping entities in entities dict
    e = FactoryEngine(6, 6)
    assert e.place_entity("miner", 1, 1)
    overlap = Belt(2, 2, Direction.E)
    e._world.entities[(2, 2)] = overlap
    with pytest.raises(ValueError, match="Overlapping entities"):
        e._world.validate_spatial_index()

    # Spatial grid mismatch
    e = FactoryEngine(6, 6)
    assert e.place_entity("chest", 0, 0)
    e._world.cells[0] = None
    with pytest.raises(ValueError, match="Grid mismatch"):
        e._world.validate_spatial_index()

    # Wrong entity type bucket
    e = FactoryEngine(6, 6)
    assert e.place_entity("chest", 0, 0)
    chest = e._world.by_type[EntityType.CHEST].pop()
    e._world.by_type[EntityType.POLE].append(chest)
    with pytest.raises(ValueError, match="Wrong entity type bucket"):
        e._world.validate_spatial_index()

    # Unsorted by_type list
    e = FactoryEngine(6, 6)
    assert e.place_entity("chest", 0, 0)
    assert e.place_entity("chest", 2, 0)
    e._world.by_type[EntityType.CHEST].reverse()
    with pytest.raises(ValueError, match="not sorted"):
        e._world.validate_spatial_index()

    # by_type count mismatch
    e = FactoryEngine(6, 6)
    assert e.place_entity("chest", 0, 0)
    e._world.by_type[EntityType.CHEST].clear()
    with pytest.raises(ValueError, match="does not match"):
        e._world.validate_spatial_index()

    # Corrupted deposits: coord mismatch, out of bounds, non-positive amount
    e = FactoryEngine(6, 6)
    e._world.deposits[(1, 1)] = Deposit(2, 2, "iron-ore", 5)
    with pytest.raises(ValueError, match="Deposit coordinate mismatch"):
        e._world.validate_spatial_index()

    e = FactoryEngine(6, 6)
    e._world.deposits[(9, 9)] = Deposit(9, 9, "iron-ore", 5)
    with pytest.raises(ValueError, match="Deposit out of bounds"):
        e._world.validate_spatial_index()

    e = FactoryEngine(6, 6)
    dep = Deposit(1, 1, "iron-ore", 1)
    dep.amount = 0
    e._world.deposits[(1, 1)] = dep
    with pytest.raises(ValueError, match="positive amount"):
        e._world.validate_spatial_index()


def test_validate_state_rejects_corrupted_power_belts_and_entities():
    # Power network corruption checks (topology_version untouched so _sync_systems won't rebuild)
    e = FactoryEngine(10, 8)
    assert e.place_entity("generator", 0, 0)
    assert e.place_entity("pole", 2, 2)
    assert e.place_entity("miner", 3, 2)
    e._sync_systems()

    net = e._power_system.networks[0]

    # Wrong pole network_id
    net.poles[0].network_id = 99
    with pytest.raises(ValueError):
        e.validate_state()
    net.poles[0].network_id = 0

    # Wrong generator network_id
    net.generators[0].network_id = 99
    with pytest.raises(ValueError):
        e.validate_state()
    net.generators[0].network_id = 0

    # Wrong consumer network_id
    net.consumers[0].network_id = 99
    with pytest.raises(ValueError):
        e.validate_state()
    net.consumers[0].network_id = 0

    # Missing pole in networks
    e._power_system.networks.clear()
    with pytest.raises(ValueError):
        e.validate_state()

    # Unknown network_id on entity in get_satisfaction_for_entity and validate_networks
    e._power_system.rebuild_networks(e._world)
    miner = e._world.get_entity_at(3, 2)
    assert isinstance(miner, Miner)
    miner.network_id = 42
    assert e._power_system.get_satisfaction_for_entity(miner) == 0
    with pytest.raises(ValueError):
        e.validate_state()

    # Belt link cache stale & dangling link target checks
    e_b = FactoryEngine(8, 6)
    assert e_b.place_entity("belt", 0, 1, "E")
    assert e_b.place_entity("belt", 1, 1, "E")
    assert e_b.place_entity("splitter", 2, 1, "E")
    e_b._sync_systems()

    b0 = e_b._world.get_belt_at(0, 1)
    sp = e_b._world.get_splitter_at(2, 1)
    assert b0 is not None and sp is not None

    saved_link = b0.link
    b0.link = DeadEndLink()
    with pytest.raises(ValueError, match="link cache stale"):
        e_b.validate_state()
    b0.link = saved_link

    ghost_belt = Belt(0, 1, Direction.E)
    with pytest.raises(ValueError, match="removed tile"):
        e_b._belt_system._validate_link_target_alive(
            e_b._world, StraightLink(ghost_belt), (0, 0)
        )
    ghost_sp = Splitter(2, 1, Direction.E)
    with pytest.raises(ValueError, match="removed splitter"):
        e_b._belt_system._validate_link_target_alive(
            e_b._world, SplitterInputLink(ghost_sp, LaneSide.LEFT), (1, 1)
        )

    sp.filter_item = "iron-ore"
    with pytest.raises(ValueError, match="filter_item without priority_output"):
        e_b.validate_state()
    sp.filter_item = None

    sp.output_links = (StraightLink(b0), DeadEndLink())
    with pytest.raises(ValueError, match="Splitter link cache stale"):
        e_b.validate_state()
    sp.output_links = (DeadEndLink(), DeadEndLink())

    # Negative machine progress, recipe-less progress, and out-of-range/duplicate UIDs
    e_m = FactoryEngine(8, 8)
    assert e_m.place_entity("miner", 0, 0)
    assert e_m.place_entity("assembler", 3, 0)
    assert e_m.place_entity("belt", 0, 4, "E")
    assert e_m.drop_item_on_belt(0, 4, "iron-ore", LaneSide.LEFT)

    m = e_m._world.get_entity_at(0, 0)
    a = e_m._world.get_entity_at(3, 0)
    assert isinstance(m, Miner) and isinstance(a, Assembler)

    m.progress = -5
    with pytest.raises(ValueError, match="Miner progress -5 out of range"):
        e_m.validate_state()
    m.progress = 0

    a.progress = -5
    with pytest.raises(ValueError, match="Negative assembler progress"):
        e_m.validate_state()
    a.progress = 100
    with pytest.raises(ValueError, match="without recipe has non-zero progress"):
        e_m.validate_state()
    a.progress = 0

    e_m._world.next_item_uid = 1
    with pytest.raises(ValueError, match="out of range"):
        e_m.validate_state()
    e_m._world.next_item_uid = 10

    b = e_m._world.get_belt_at(0, 4)
    assert b is not None
    assert b.try_drop_item(1, "iron-ore", LaneSide.RIGHT, 100)
    with pytest.raises(ValueError, match="Duplicate live item uid"):
        e_m.validate_state()


def test_domain_guards_buffers_inserters_and_constants():
    # constants.py guards
    with pytest.raises(ValueError):
        parse_direction(123)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        Rect(0, 0, -1, 1)
    assert not Rect(0, 0, 0, 5).overlaps_box(0, 0, 1, 1)
    with pytest.raises(ValueError):
        parse_rect("not-a-rect")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        get_entity_size(EntityType.SPLITTER, None)

    # buffers.py guards (multi-item sorting + consume_many underflow)
    buf = ItemBuffer(max_total=10)
    assert buf.add("iron-plate", 2)
    assert buf.add("gear", 1)
    assert buf.items_sorted() == (("gear", 1), ("iron-plate", 2))
    with pytest.raises(ValueError):
        buf.consume_many({"iron-ore": 1})

    # inserters.py guards
    with pytest.raises(ValueError):
        HeldItem(uid=0, item_type="iron-ore")
    held = HeldItem(uid=1, item_type="iron-ore")
    with pytest.raises(ValueError):
        SwingingToDropState(held=held, progress=-1)
    with pytest.raises(ValueError):
        SwingingBackState(progress=-1)
    with pytest.raises(ValueError):
        build_inserter_state("UNKNOWN", None, 0)  # type: ignore[arg-type]

    # entities.py guards
    item = BeltItem(uid=1, item_type="iron-ore", pos=100)
    with pytest.raises(ValueError):
        item._with_pos(-1)
    with pytest.raises(ValueError):
        item._with_pos(MAX_POS + 1)

    lane = Lane()
    assert not lane.can_insert_at(-1)
    assert lane.take_front_item() is None
    with pytest.raises(ValueError, match="not sorted descending"):
        lane.replace_items(
            [
                BeltItem(uid=1, item_type="iron-ore", pos=20),
                BeltItem(uid=2, item_type="iron-ore", pos=200),
            ]
        )

    asm = Assembler(0, 0)
    assert not asm.can_craft()
    with pytest.raises(ValueError, match="without an active recipe"):
        asm.finish_craft_cycle()
    asm.set_recipe("gear")
    asm.progress = 5000
    asm.set_recipe("gear")  # same recipe keeps progress
    assert asm.progress == 5000
    with pytest.raises(ValueError):
        asm.add_input("iron-plate", 0)
    assert asm.add_input("iron-plate", 2)
    assert asm.output_buffer.add("gear", ASSEMBLER_OUTPUT_TOTAL_LIMIT)
    with pytest.raises(ValueError, match="output buffer limit"):
        asm.finish_craft_cycle()


def test_inserter_target_removed_or_unacceptable_mid_swing():
    e = FactoryEngine(8, 6)
    assert e.place_entity("generator", 0, 3)
    assert e.place_entity("pole", 2, 2)
    assert e.place_entity("chest", 1, 1)
    assert e.place_entity("inserter", 2, 1, "E", tier=3)
    assert e.place_entity("pole", 3, 1)
    assert e.insert_into_chest(1, 1, "iron-ore", 1)

    # Inserter facing a Pole must not pick up from chest.
    e.tick(10)
    ins = e.get_entity_at(2, 1)
    assert ins is not None and ins.state is InserterState.IDLE

    # Replace pole with chest, let inserter grab item, then remove target mid-swing.
    assert e.remove_entity(3, 1)
    assert e.place_entity("chest", 3, 1)
    e.tick(1)
    ins = e.get_entity_at(2, 1)
    assert ins is not None and ins.state is InserterState.SWING_TO_DROP

    assert e.remove_entity(3, 1)
    e.tick(10)
    ins = e.get_entity_at(2, 1)
    assert ins is not None and ins.state is InserterState.WAIT_DROP

    # Place a non-accepting entity (Pole) at drop cell -> still WAIT_DROP.
    assert e.place_entity("pole", 3, 1)
    e.tick(5)
    ins = e.get_entity_at(2, 1)
    assert ins is not None and ins.state is InserterState.WAIT_DROP
    e.validate_state()


def test_persistence_boundary_schema_guards(monkeypatch: pytest.MonkeyPatch):
    base = {
        "version": SAVE_FORMAT_VERSION,
        "width": 4,
        "height": 4,
        "tick": 0,
        "next_item_uid": 10,
        "deposits": [],
        "entities": [],
    }

    with pytest.raises(PersistenceError):
        FactoryEngine.from_json(12345)  # type: ignore[arg-type]

    # entities is not a list
    bad_list = copy.deepcopy(base)
    bad_list["entities"] = {}
    with pytest.raises(PersistenceError):
        FactoryEngine.from_dict(bad_list)

    # Exceeds MAX_WORLD_CELLS (1024 * 1024 > 262_144)
    too_many_cells = copy.deepcopy(base)
    too_many_cells["width"] = MAX_WORLD_DIM
    too_many_cells["height"] = MAX_WORLD_DIM
    with pytest.raises(PersistenceError):
        FactoryEngine.from_dict(too_many_cells)

    # Too many deposits (> width * height)
    too_many_deps = copy.deepcopy(base)
    too_many_deps["width"] = 1
    too_many_deps["height"] = 1
    too_many_deps["deposits"] = [
        {"x": 0, "y": 0, "item_type": "iron-ore", "amount": 1},
        {"x": 0, "y": 0, "item_type": "iron-ore", "amount": 1},
    ]
    with pytest.raises(PersistenceError):
        FactoryEngine.from_dict(too_many_deps)

    # Too many entities (patch limit temporarily to avoid giant allocation)
    monkeypatch.setattr(persistence_mod, "MAX_SAVE_ENTITIES", 1)
    too_many_ents = copy.deepcopy(base)
    too_many_ents["entities"] = [
        {"type": "chest", "x": 0, "y": 0, "inventory": {}},
        {"type": "chest", "x": 1, "y": 0, "inventory": {}},
    ]
    with pytest.raises(PersistenceError):
        FactoryEngine.from_dict(too_many_ents)
    monkeypatch.undo()

    # Non-string inserter.state, non-string assembler.recipe_id, negative assembler.progress
    for bad_ent in (
        {
            "type": "inserter",
            "x": 0,
            "y": 0,
            "direction": "E",
            "tier": 1,
            "state": 123,
            "held_item": None,
            "held_uid": None,
            "progress": 0,
        },
        {
            "type": "assembler",
            "x": 0,
            "y": 0,
            "recipe_id": 123,
            "progress": 0,
            "input_buffer": {},
            "output_buffer": {},
        },
        {
            "type": "assembler",
            "x": 0,
            "y": 0,
            "recipe_id": "gear",
            "progress": -5,
            "input_buffer": {},
            "output_buffer": {},
        },
    ):
        payload = copy.deepcopy(base)
        payload["entities"] = [bad_ent]
        with pytest.raises(PersistenceError):
            FactoryEngine.from_dict(payload)


def test_per_item_type_exact_accounting_across_production_and_removal():
    """Verify exact per-item conservation (DESIGN.md 7.1): world[t] == init + mined + crafted - consumed - removed."""
    e = FactoryEngine(18, 10)
    e.add_resource_patch(1, 2, 2, 2, "iron-ore", 5)  # 20 ore total
    assert e.place_entity("generator", 0, 6)
    for px in (2, 7, 12):
        assert e.place_entity("pole", px, 5)
        assert e.place_entity("pole", px, 0)

    assert e.place_entity("miner", 1, 2)
    assert e.place_entity("inserter", 3, 2, "E", tier=2)
    assert e.place_entity("belt", 4, 2, "E", tier=2)
    assert e.place_entity("inserter", 5, 2, "E", tier=2)
    assert e.place_entity("assembler", 6, 2)
    assert e.set_recipe(6, 2, "iron-plate")
    assert e.place_entity("inserter", 9, 2, "E", tier=2)
    assert e.place_entity("assembler", 10, 2)
    assert e.set_recipe(10, 2, "gear")
    assert e.place_entity("inserter", 13, 2, "E", tier=2)
    assert e.place_entity("chest", 14, 2)

    # Seed initial items of each type in the end chest so initial[t] > 0.
    init_counts = {"iron-ore": 1, "iron-plate": 2, "gear": 1}
    for name, qty in init_counts.items():
        assert e.insert_into_chest(14, 2, name, qty)

    mined_ore = 0
    plates_crafted = 0
    gears_crafted = 0
    removed = {"iron-ore": 0, "iron-plate": 0, "gear": 0}

    prev_deposits = sum(d.amount for d in e.get_deposits())
    plate_asm = e._world.get_entity_at(6, 2)
    gear_asm = e._world.get_entity_at(10, 2)
    assert isinstance(plate_asm, Assembler) and isinstance(gear_asm, Assembler)
    prev_plate_prog = plate_asm.progress
    prev_gear_prog = gear_asm.progress

    for step in range(900):
        e.tick(1)
        cur_deposits = sum(d.amount for d in e.get_deposits())
        mined_ore += prev_deposits - cur_deposits
        prev_deposits = cur_deposits

        if plate_asm.progress < prev_plate_prog:
            plates_crafted += 1
        prev_plate_prog = plate_asm.progress

        if gear_asm.progress < prev_gear_prog:
            gears_crafted += 1
        prev_gear_prog = gear_asm.progress

        # Mid-run removal test: delete belt at (4, 2) and account for its destroyed items.
        if step == 450:
            before_rm = e.count_all_items()
            assert e.remove_entity(4, 2)
            after_rm = e.count_all_items()
            for name in removed:
                removed[name] += before_rm.get(name, 0) - after_rm.get(name, 0)
            assert e.place_entity("belt", 4, 2, "E", tier=2)

        actual = e.count_all_items()
        assert (
            actual.get("iron-ore", 0)
            == init_counts["iron-ore"] + mined_ore - plates_crafted - removed["iron-ore"]
        )
        assert (
            actual.get("iron-plate", 0)
            == init_counts["iron-plate"]
            + plates_crafted
            - 2 * gears_crafted
            - removed["iron-plate"]
        )
        assert (
            actual.get("gear", 0)
            == init_counts["gear"] + gears_crafted - removed["gear"]
        )

    assert mined_ore >= 10
    assert plates_crafted >= 4
    assert gears_crafted >= 1
    e.validate_state()


def test_metamorphic_belt_loop_90_degree_rotation():
    """Rotating a belt loop and its items 90 deg CW yields rotated identical trajectories."""
    size = 8

    def rot_cell(x: int, y: int) -> tuple[int, int]:
        return (size - 1 - y, x)

    def rot_world(wx: float, wy: float) -> tuple[float, float]:
        return (size - wy, wx)

    loop_base = [
        (2, 2, Direction.E),
        (3, 2, Direction.E),
        (4, 2, Direction.S),
        (4, 3, Direction.S),
        (4, 4, Direction.W),
        (3, 4, Direction.W),
        (2, 4, Direction.N),
        (2, 3, Direction.N),
    ]

    e0 = FactoryEngine(size, size)
    e90 = FactoryEngine(size, size)

    for x, y, d in loop_base:
        assert e0.place_entity("belt", x, y, d, tier=2)
        rx, ry = rot_cell(x, y)
        assert e90.place_entity("belt", rx, ry, d.turn_right(), tier=2)

    for idx, (x, y, _) in enumerate(loop_base[::2]):
        side = LaneSide.LEFT if idx % 2 == 0 else LaneSide.RIGHT
        assert e0.drop_item_on_belt(x, y, f"item-{idx}", side)
        rx, ry = rot_cell(x, y)
        assert e90.drop_item_on_belt(rx, ry, f"item-{idx}", side)

    for _ in range(45):
        e0.tick(1)
        e90.tick(1)
        items0 = {it.item_type: it for it in e0.get_belt_items()}
        items90 = {it.item_type: it for it in e90.get_belt_items()}
        assert set(items0.keys()) == set(items90.keys())
        for name, it0 in items0.items():
            it90 = items90[name]
            assert (it90.tile_x, it90.tile_y) == rot_cell(it0.tile_x, it0.tile_y)
            assert it90.lane is it0.lane
            assert it90.pos == it0.pos
            exp_wx, exp_wy = rot_world(it0.world_x, it0.world_y)
            assert it90.world_x == pytest.approx(exp_wx)
            assert it90.world_y == pytest.approx(exp_wy)

    e0.validate_state()
    e90.validate_state()

def test_single_lane_exact_advance_against_reference_model():
    """Verify BeltSystem exact item advance against an independent 1-lane reference solver."""
    # Case 1: Mixed-tier straight dead-end line (tiers 1, 3, 2, 1).
    tiers = [1, 3, 2, 1]
    speeds = [get_belt_speed(t) for t in tiers]
    line_limit = len(tiers) * TILE_LEN - 1

    e = FactoryEngine(len(tiers) + 2, 3)
    for x, tier in enumerate(tiers):
        assert e.place_entity("belt", x, 1, "E", tier=tier)

    ref_positions: list[int] = []
    for x in (0, 1, 2):
        assert e.drop_item_on_belt(x, 1, "iron-ore", LaneSide.LEFT)
        ref_positions.append(x * TILE_LEN + DROP_POS)
    ref_positions.sort(reverse=True)

    for _ in range(90):
        e.tick(1)
        next_ref: list[int] = []
        for idx, cur in enumerate(ref_positions):
            v = speeds[cur // TILE_LEN]
            cap = line_limit if idx == 0 else next_ref[idx - 1] - ITEM_SPACING
            next_ref.append(min(cur + v, cap))
        ref_positions = next_ref

        actual_positions = sorted(
            (it.tile_x * TILE_LEN + it.pos for it in e.get_belt_items()),
            reverse=True,
        )
        assert actual_positions == ref_positions

    # Case 2: 100% saturated 4-tile tier-2 loop advances every item by exact speed=16 per tick.
    loop_e = FactoryEngine(4, 4)
    ring = [(1, 1, Direction.E), (2, 1, Direction.S), (2, 2, Direction.W), (1, 2, Direction.N)]
    ring_index = {(x, y): i for i, (x, y, _) in enumerate(ring)}
    for x, y, d in ring:
        assert loop_e.place_entity("belt", x, y, d, tier=2)

    speed_t2 = get_belt_speed(2)
    ring_len = len(ring) * TILE_LEN
    for _ in range(16):
        assert loop_e.drop_item_on_belt(1, 1, "iron-ore", LaneSide.LEFT)
        loop_e.tick(ITEM_SPACING // speed_t2)

    ref_by_uid = {
        it.uid: ring_index[(it.tile_x, it.tile_y)] * TILE_LEN + it.pos
        for it in loop_e.get_belt_items()
    }
    assert len(ref_by_uid) == 16

    for _ in range(25):
        loop_e.tick(1)
        ref_by_uid = {uid: (pos + speed_t2) % ring_len for uid, pos in ref_by_uid.items()}
        actual_by_uid = {
            it.uid: ring_index[(it.tile_x, it.tile_y)] * TILE_LEN + it.pos
            for it in loop_e.get_belt_items()
        }
        assert actual_by_uid == ref_by_uid
    loop_e.validate_state()


def test_power_non_integer_satisfaction_909_and_two_assemblers_one_blocked():
    # 1 generator (900 kW) + 11 miners (990 kW) -> floor(900 * 1000 / 990) == 909.
    e_pow = FactoryEngine(26, 8)
    assert e_pow.place_entity("generator", 0, 0)
    for px in (2, 7, 12, 17, 22):
        assert e_pow.place_entity("pole", px, 3)
    for mx in range(0, 22, 2):
        assert e_pow.place_entity("miner", mx, 4)

    m = e_pow.get_entity_at(0, 4)
    assert m is not None and m.satisfaction == 909
    e_pow.validate_state()

    # Two assemblers in a row: first stalls at full output buffer while second keeps crafting.
    e = FactoryEngine(14, 8)
    assert e.place_entity("generator", 0, 5)
    assert e.place_entity("pole", 2, 3)
    assert e.place_entity("pole", 7, 3)
    assert e.place_entity("pole", 11, 3)

    assert e.place_entity("chest", 0, 1)
    assert e.place_entity("inserter", 1, 1, "E", tier=3)
    assert e.place_entity("assembler", 2, 0)
    assert e.set_recipe(2, 0, "gear")

    assert e.place_entity("chest", 6, 1)
    assert e.place_entity("inserter", 7, 1, "E", tier=3)
    assert e.place_entity("assembler", 8, 0)
    assert e.set_recipe(8, 0, "gear")

    # Saturate first assembler's output buffer (10 gears) with spare input left over.
    assert e.insert_into_chest(0, 1, "iron-plate", 24)
    e.tick(600)
    a1 = e.get_entity_at(2, 0)
    assert a1 is not None
    assert a1.output_dict() == {"gear": ASSEMBLER_OUTPUT_TOTAL_LIMIT}

    # Now feed second assembler while first stays blocked.
    assert e.insert_into_chest(6, 1, "iron-plate", 4)
    e.tick(150)
    a1_after = e.get_entity_at(2, 0)
    a2_after = e.get_entity_at(8, 0)
    assert a1_after is not None and a2_after is not None
    assert a1_after.output_dict() == {"gear": ASSEMBLER_OUTPUT_TOTAL_LIMIT}
    assert a2_after.output_dict() == {"gear": 2}
    e.validate_state()


@pytest.mark.parametrize("direction", [Direction.N, Direction.E, Direction.S, Direction.W])
def test_inserter_all_four_directions_and_phase_order_drop_pos(direction: Direction):
    """Verify all 4 inserter orientations and that Phase 4 drop lands at DROP_POS on the drop tick."""
    e = FactoryEngine(9, 9)
    assert e.place_entity("generator", 0, 0)
    assert e.place_entity("pole", 2, 2)

    dx, dy = direction.delta()
    src_x, src_y = 4 - dx, 4 - dy
    dst_x, dst_y = 4 + dx, 4 + dy

    assert e.place_entity("chest", src_x, src_y)
    assert e.place_entity("inserter", 4, 4, direction, tier=3)
    assert e.place_entity("belt", dst_x, dst_y, direction, tier=1)
    assert e.insert_into_chest(src_x, src_y, "iron-ore", 1)

    swing = get_inserter_swing_ticks(3)
    e.tick(swing)
    assert e.get_belt_items() == ()

    # Drop happens in Phase 4 (after Phase 3 Belts) -> item must sit at exact DROP_POS.
    e.tick(1)
    items = e.get_belt_items()
    assert len(items) == 1
    assert (items[0].tile_x, items[0].tile_y) == (dst_x, dst_y)
    assert items[0].lane is LaneSide.RIGHT
    assert items[0].pos == DROP_POS

    # Next tick Phase 3 advances it by belt speed.
    e.tick(1)
    items_next = e.get_belt_items()
    assert items_next[0].pos == DROP_POS + get_belt_speed(1)
    e.validate_state()

def _assert_rejected_without_mutation(
    engine: FactoryEngine, action, expected: type[BaseException] | bool
) -> None:
    before_json = engine.to_json()
    before_ver = engine._world.topology_version
    before_uid = engine._world.next_item_uid

    if expected is False:
        assert action() is False
    else:
        assert isinstance(expected, type)
        with pytest.raises(expected):
            action()

    assert engine.to_json() == before_json
    assert engine._world.topology_version == before_ver
    assert engine._world.next_item_uid == before_uid
    engine.validate_state()


def test_public_api_negative_matrix_preserves_state():
    """DESIGN 7.2: every rejected command/query leaves to_json(), uid, and topology_version intact."""
    e = FactoryEngine(8, 8)
    assert e.place_entity("chest", 0, 0)
    assert e.insert_into_chest(0, 0, "iron-ore", CHEST_ITEM_LIMIT)
    assert e.place_entity("belt", 1, 0, "E")
    assert e.drop_item_on_belt(1, 0, "iron-ore", LaneSide.RIGHT)
    assert e.place_entity("splitter", 2, 0, "E")
    assert e.place_entity("assembler", 4, 0)

    cases = [
        # place_entity: occupied, OOB, invalid type, wrong type (bool), missing/extra dir, bad tier/mode
        (lambda: e.place_entity("chest", 0, 0), False),
        (lambda: e.place_entity("chest", 99, 0), False),
        (lambda: e.place_entity("laser", 0, 5), ValueError),
        (lambda: e.place_entity("chest", True, 5), ValueError),
        (lambda: e.place_entity("belt", 0, 5), ValueError),
        (lambda: e.place_entity("chest", 0, 5, "E"), ValueError),
        (lambda: e.place_entity("belt", 0, 5, "E", tier=9), ValueError),
        (lambda: e.place_entity("underground_belt", 0, 5, "E"), ValueError),
        # remove_entity
        (lambda: e.remove_entity(7, 7), False),
        (lambda: e.remove_entity(-1, 0), False),
        (lambda: e.remove_entity(False, 0), ValueError),
        # set_recipe
        (lambda: e.set_recipe(0, 0, "gear"), False),
        (lambda: e.set_recipe(7, 7, "gear"), False),
        (lambda: e.set_recipe(4, 0, "nuclear-fuel"), ValueError),
        (lambda: e.set_recipe(True, 0, "gear"), ValueError),
        # configure_splitter
        (lambda: e.configure_splitter(0, 0, priority_output=LaneSide.LEFT), False),
        (lambda: e.configure_splitter(7, 7, priority_output=LaneSide.LEFT), False),
        (lambda: e.configure_splitter(2, 0, filter_item="iron-ore"), ValueError),
        (lambda: e.configure_splitter(2, 0, priority_output="left"), ValueError),  # type: ignore[arg-type]
        (lambda: e.configure_splitter(True, 0), ValueError),
        # add_resource_patch
        (lambda: e.add_resource_patch(7, 7, 2, 2, "iron-ore", 5), ValueError),
        (lambda: e.add_resource_patch(0, 5, 1, 1, "iron-ore", 0), ValueError),
        (lambda: e.add_resource_patch(0, 5, 1, 1, " ", 5), ValueError),
        (lambda: e.add_resource_patch(0, 5, True, 1, "iron-ore", 5), ValueError),
        # insert_into_chest
        (lambda: e.insert_into_chest(0, 0, "iron-ore", 1), False),  # full chest
        (lambda: e.insert_into_chest(1, 0, "iron-ore", 1), False),  # not a chest
        (lambda: e.insert_into_chest(7, 7, "iron-ore", 1), False),  # empty cell
        (lambda: e.insert_into_chest(0, 0, "iron-ore", 0), ValueError),
        (lambda: e.insert_into_chest(0, 0, "iron-ore", True), ValueError),
        (lambda: e.insert_into_chest(0, 0, "", 1), ValueError),
        # drop_item_on_belt
        (lambda: e.drop_item_on_belt(1, 0, "iron-ore", LaneSide.RIGHT), False),  # blocked DROP_POS
        (lambda: e.drop_item_on_belt(0, 0, "iron-ore", LaneSide.LEFT), False),  # chest
        (lambda: e.drop_item_on_belt(7, 7, "iron-ore", LaneSide.LEFT), False),  # empty
        (lambda: e.drop_item_on_belt(1, 0, " ", LaneSide.LEFT), ValueError),
        (lambda: e.drop_item_on_belt(1, 0, "iron-ore", "left"), ValueError),  # type: ignore[arg-type]
        (lambda: e.drop_item_on_belt(True, 0, "iron-ore", LaneSide.LEFT), ValueError),
        # tick & read queries
        (lambda: e.tick(-1), ValueError),
        (lambda: e.tick(True), ValueError),
        (lambda: e.get_entity_at(True, 0), ValueError),
        (lambda: e.get_entities(entity_type="bad"), ValueError),
        (lambda: e.get_entities(rect=(0, 0, -1, 2)), ValueError),
        (lambda: e.get_belt_items(rect="bad"), ValueError),  # type: ignore[arg-type]
        (lambda: e.get_deposits(rect=(0, 0, 1, -1)), ValueError),
        (lambda: e.snapshot(rect=(True, 0, 1, 1)), ValueError),
    ]

    for action, expected in cases:
        _assert_rejected_without_mutation(e, action, expected)


def test_persistence_strict_schema_progress_bounds_and_bad_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    e = FactoryEngine(8, 8)
    assert e.place_entity("miner", 0, 0)
    assert e.place_entity("assembler", 3, 0)
    assert e.set_recipe(3, 0, "gear")
    assert e.place_entity("inserter", 0, 4, "E", tier=3)
    base = e.to_dict()

    # Extra unknown key at root and entity level must be rejected.
    extra_root = copy.deepcopy(base)
    extra_root["unexpected"] = 1
    with pytest.raises(PersistenceError):
        FactoryEngine.from_dict(extra_root)

    extra_ent = copy.deepcopy(base)
    extra_ent["entities"][0]["extra"] = 1
    with pytest.raises(PersistenceError):
        FactoryEngine.from_dict(extra_ent)

    # Progress >= required must be rejected for Miner, Assembler, and Inserter.
    for target_type, bad_progress in (
        ("miner", ticks_to_progress(MINER_TIME_TICKS)),
        ("assembler", 30000),
        ("inserter", ticks_to_progress(get_inserter_swing_ticks(3))),
    ):
        bad = copy.deepcopy(base)
        for ent in bad["entities"]:
            if ent["type"] == target_type:
                ent["progress"] = bad_progress
                if target_type == "inserter":
                    ent["state"] = "SWING_BACK"
        with pytest.raises(PersistenceError):
            FactoryEngine.from_dict(bad)

    # Invalid paths raise PersistenceError, never ValueError/TypeError.
    for bad_path in ("x\0y", 123):
        with pytest.raises(PersistenceError):
            FactoryEngine.load(bad_path)  # type: ignore[arg-type]
        with pytest.raises(PersistenceError):
            e.save(bad_path)  # type: ignore[arg-type]

    # Non-OSError failure during write still removes the temporary file.
    save_target = tmp_path / "abort.json"

    def abort_write(_path: Path, _content: str) -> None:
        raise RuntimeError("simulated abort")

    with pytest.raises(RuntimeError, match="simulated abort"):
        persistence_mod.save_world_to_file(e._world, save_target, write_fn=abort_write)
    assert list(tmp_path.iterdir()) == []

    # UTF-8 byte-length check in world_from_json catches multi-byte payloads exceeding MAX_SAVE_BYTES.
    monkeypatch.setattr(persistence_mod, "MAX_SAVE_BYTES", 10)
    with pytest.raises(PersistenceError):
        FactoryEngine.from_json('"' + "я" * 6 + '"')


@settings(max_examples=15)
@given(
    ore_per_cell=st.integers(2, 6),
    total_ticks=st.integers(140, 260),
    remove_at=st.integers(70, 120),
)
def test_property_per_type_accounting_with_variable_ore_and_removal(
    ore_per_cell: int, total_ticks: int, remove_at: int
):
    e = FactoryEngine(18, 10)
    e.add_resource_patch(1, 2, 2, 2, "iron-ore", ore_per_cell)
    assert e.place_entity("generator", 0, 6)
    for px in (2, 7, 12):
        assert e.place_entity("pole", px, 5)
        assert e.place_entity("pole", px, 0)

    assert e.place_entity("miner", 1, 2)
    assert e.place_entity("inserter", 3, 2, "E", tier=3)
    assert e.place_entity("belt", 4, 2, "E", tier=3)
    assert e.place_entity("inserter", 5, 2, "E", tier=3)
    assert e.place_entity("assembler", 6, 2)
    assert e.set_recipe(6, 2, "iron-plate")
    assert e.place_entity("inserter", 9, 2, "E", tier=3)
    assert e.place_entity("assembler", 10, 2)
    assert e.set_recipe(10, 2, "gear")
    assert e.place_entity("inserter", 13, 2, "E", tier=3)
    assert e.place_entity("chest", 14, 2)

    mined_ore = 0
    plates = 0
    gears = 0
    removed = {"iron-ore": 0, "iron-plate": 0, "gear": 0}

    prev_dep = sum(d.amount for d in e.get_deposits())
    plate_asm = e._world.get_entity_at(6, 2)
    gear_asm = e._world.get_entity_at(10, 2)
    assert isinstance(plate_asm, Assembler) and isinstance(gear_asm, Assembler)
    prev_p = plate_asm.progress
    prev_g = gear_asm.progress

    for step in range(total_ticks):
        e.tick(1)
        cur_dep = sum(d.amount for d in e.get_deposits())
        mined_ore += prev_dep - cur_dep
        prev_dep = cur_dep
        if plate_asm.progress < prev_p:
            plates += 1
        prev_p = plate_asm.progress
        if gear_asm.progress < prev_g:
            gears += 1
        prev_g = gear_asm.progress

        if step == remove_at:
            before = e.count_all_items()
            assert e.remove_entity(4, 2)
            after = e.count_all_items()
            for name in removed:
                removed[name] += before.get(name, 0) - after.get(name, 0)
            assert e.place_entity("belt", 4, 2, "E", tier=3)

        actual = e.count_all_items()
        assert actual.get("iron-ore", 0) == mined_ore - plates - removed["iron-ore"]
        assert actual.get("iron-plate", 0) == plates - 2 * gears - removed["iron-plate"]
        assert actual.get("gear", 0) == gears - removed["gear"]

    e.validate_state()