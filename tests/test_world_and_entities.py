import pytest

from factory_engine import (
    Direction,
    EntityType,
    FactoryEngine,
    InserterState,
    LaneSide,
    Rect,
)
from factory_engine.constants import (
    ASSEMBLER_INPUT_LIMIT_PER_ITEM,
    CHEST_ITEM_LIMIT,
    ITEM_SPACING,
    MAX_POS,
    MAX_WORLD_DIM,
    MINER_OUTPUT_TOTAL_LIMIT,
    get_belt_speed,
    get_entity_size,
    get_inserter_swing_ticks,
    get_power_consumption_kw,
    get_power_production_kw,
    get_recipe,
    parse_direction,
    parse_entity_type,
    validate_item_name,
    validate_tier,
)
from factory_engine.buffers import ItemBuffer
from factory_engine.entities import (
    Assembler,
    Belt,
    BeltItem,
    Chest,
    Deposit,
    Inserter,
    Lane,
    Miner,
    Pole,
    create_entity,
)
from factory_engine.world import World
from factory_engine.inserters import (
    HeldItem,
    IdleState,
    SwingingToDropState, 
    WaitingDropState, 
    SwingingBackState, 
    build_inserter_state,
)


def test_directions():
    assert Direction.N.delta() == (0, -1)
    assert Direction.E.delta() == (1, 0)
    assert Direction.S.delta() == (0, 1)
    assert Direction.W.delta() == (-1, 0)

    assert Direction.N.opposite() == Direction.S
    assert Direction.E.opposite() == Direction.W
    assert Direction.N.turn_right() == Direction.E
    assert Direction.N.turn_left() == Direction.W

    assert parse_direction("e") == Direction.E
    assert parse_direction(Direction.S) == Direction.S
    assert parse_direction(None) is None

    with pytest.raises(ValueError):
        parse_direction("NE")


def test_constants_recipes_and_tiers():
    assert get_entity_size(EntityType.BELT) == (1, 1)
    assert get_entity_size(EntityType.MINER) == (2, 2)
    assert get_entity_size(EntityType.ASSEMBLER) == (3, 3)

    assert get_power_consumption_kw(EntityType.MINER, 1) == 90
    assert get_power_consumption_kw(EntityType.BELT, 1) == 0
    assert get_power_production_kw(EntityType.GENERATOR) == 900
    assert get_power_production_kw(EntityType.CHEST) == 0

    assert get_belt_speed(1) == 8
    assert get_belt_speed(1) < get_belt_speed(2) <= ITEM_SPACING
    assert get_inserter_swing_ticks(1) >= get_inserter_swing_ticks(2) > 0

    gear = get_recipe("gear")
    assert gear.ingredients == {"iron-plate": 2}
    assert gear.results == {"gear": 1}
    assert gear.total_progress() == 30000

    with pytest.raises(TypeError):
        gear.ingredients["iron-plate"] = 999  # type: ignore[index]

    with pytest.raises(ValueError):
        parse_entity_type("rocket")
    with pytest.raises(ValueError):
        get_recipe("steel")
    with pytest.raises(ValueError):
        validate_tier(0)
    with pytest.raises(ValueError):
        validate_tier(99)
    with pytest.raises(ValueError):
        validate_tier(True)
    with pytest.raises(ValueError):
        validate_item_name("")
    with pytest.raises(ValueError):
        validate_item_name(123)  # type: ignore[arg-type]


def test_create_entity_and_tier_guards():
    belt = create_entity("belt", 1, 2, "N", tier=2)
    assert isinstance(belt, Belt)
    assert belt.direction is Direction.N
    assert belt.tier == 2
    assert belt.speed == get_belt_speed(2)

    with pytest.raises(ValueError):
        create_entity("belt", 1, 2)
    with pytest.raises(ValueError):
        create_entity("inserter", 1, 2, None)
    with pytest.raises(ValueError):
        create_entity("miner", 1, 2, "N")
    with pytest.raises(ValueError):
        create_entity("chest", 1, 2, tier=2)
    with pytest.raises(ValueError):
        create_entity("unknown", 0, 0)
    with pytest.raises(ValueError):
        create_entity("belt", True, 0, "E")


def test_world_placement_removal_and_topology_version():
    w = World(10, 10)
    assert w.topology_version == 0

    asm = w.place_entity("assembler", 2, 2)
    assert isinstance(asm, Assembler)
    assert len(w.entities) == 1
    assert w.topology_version == 1

    assert w.place_entity("chest", 2, 2) is None
    assert w.place_entity("chest", 4, 4) is None
    assert w.place_entity("miner", 1, 1) is None
    assert w.topology_version == 1

    chest = w.place_entity("chest", 5, 4)
    assert isinstance(chest, Chest)
    assert len(w.entities) == 2
    assert w.topology_version == 2

    assert w.place_entity("miner", 9, 9) is None
    assert w.place_entity("belt", -1, 0, "E") is None

    removed = w.remove_entity_at(4, 3)
    assert removed is asm
    assert w.get_entity_at(2, 2) is None
    assert w.topology_version == 3
    assert w.remove_entity_at(2, 2) is None
    assert w.topology_version == 3
    w.validate_spatial_index()


def test_resource_patch_and_depletion():
    w = World(8, 8)
    w.add_resource_patch(2, 2, 2, 2, "iron-ore", 3)

    miner = w.place_entity("miner", 2, 2)
    assert isinstance(miner, Miner)

    deps = w.get_deposits_under_entity(miner)
    assert [(d.x, d.y) for d in deps] == [(2, 2), (2, 3), (3, 2), (3, 3)]

    d0 = deps[0]
    assert d0.extract_one()
    assert d0.extract_one()
    assert d0.extract_one()
    assert not d0.extract_one()
    assert d0.is_depleted()

    w.cleanup_depleted_deposit(2, 2)
    assert w.get_deposit_at(2, 2) is None


def test_lane_encapsulation_and_spacing():
    lane = Lane()
    first = BeltItem(uid=1, item_type="iron-ore", pos=200)
    assert lane.insert_item(first)
    assert not lane.insert_item(BeltItem(uid=2, item_type="iron-ore", pos=150))
    assert lane.insert_item(BeltItem(uid=2, item_type="iron-ore", pos=200 - ITEM_SPACING))

    assert lane.count() == 2
    assert isinstance(lane.items, tuple)
    assert lane.front_item() == first
    back = lane.back_item()
    assert back is not None and back.uid == 2

    with pytest.raises(AttributeError):
        first.pos = 10  # type: ignore[misc]
    with pytest.raises(AttributeError):
        lane.items = []  # type: ignore[misc]

    with pytest.raises(ValueError):
        lane.replace_items([
            BeltItem(uid=1, item_type="iron-ore", pos=100),
            BeltItem(uid=2, item_type="iron-ore", pos=100 - ITEM_SPACING + 1),
        ])

    taken = lane.take_front_item()
    assert taken is not None and taken.uid == 1
    assert lane.count() == 1
    lane.validate_invariants()

    with pytest.raises(ValueError):
        BeltItem(uid=3, item_type="iron-ore", pos=MAX_POS + 1)
    with pytest.raises(ValueError):
        BeltItem(uid=0, item_type="iron-ore", pos=0)


def test_inserter_fsm_states_and_pole_reach():
    ins = Inserter(5, 5, Direction.E)
    assert ins.pickup_cell() == (4, 5)
    assert ins.drop_cell() == (6, 5)
    assert isinstance(ins.fsm_state, IdleState)

    held = HeldItem(uid=1, item_type="iron-ore")
    assert isinstance(build_inserter_state(InserterState.IDLE, None, 0), IdleState)
    assert isinstance(
        build_inserter_state(InserterState.SWING_TO_DROP, held, 500),
        SwingingToDropState,
    )
    assert isinstance(
        build_inserter_state(InserterState.WAIT_DROP, held, 0),
        WaitingDropState,
    )
    assert isinstance(
        build_inserter_state(InserterState.SWING_BACK, None, 250),
        SwingingBackState,
    )

    with pytest.raises(ValueError):
        build_inserter_state(InserterState.IDLE, held, 0)
    with pytest.raises(ValueError):
        build_inserter_state(InserterState.IDLE, None, 10)
    with pytest.raises(ValueError):
        build_inserter_state(InserterState.SWING_TO_DROP, None, 0)
    with pytest.raises(ValueError):
        build_inserter_state(InserterState.WAIT_DROP, held, 10)
    with pytest.raises(ValueError):
        build_inserter_state(InserterState.SWING_BACK, held, 0)

    p1 = Pole(2, 2)
    p2 = Pole(9, 2)
    p3 = Pole(10, 2)
    assert p1.in_wire_reach(p2)
    assert not p1.in_wire_reach(p3)

    assert p1.covers_point(0, 0)
    assert p1.covers_point(4, 4)
    assert not p1.covers_point(5, 2)


def test_world_bounds_queries_and_deposits():
    with pytest.raises(ValueError):
        World(0, 5)
    with pytest.raises(ValueError):
        World(5, -1)
    with pytest.raises(ValueError):
        World(True, 5)
    with pytest.raises(ValueError):
        World(MAX_WORLD_DIM + 1, 1)

    w = World(10, 10)
    with pytest.raises(ValueError):
        w.get_entities_of_type("unknown")

    w.add_resource_patch(1, 1, 1, 1, "iron-ore", 5)
    w.add_resource_patch(1, 1, 1, 1, "iron-ore", 3)
    dep = w.get_deposit_at(1, 1)
    assert dep is not None and dep.amount == 8

    w.add_resource_patch(1, 1, 1, 1, "copper-ore", 4)
    dep = w.get_deposit_at(1, 1)
    assert dep is not None and dep.item_type == "copper-ore" and dep.amount == 4

    with pytest.raises(ValueError):
        w.add_resource_patch(9, 9, 2, 2, "iron-ore", 5)
    with pytest.raises(ValueError):
        w.add_resource_patch(0, 0, 1, 1, "", 5)
    with pytest.raises(ValueError):
        w.add_resource_patch(0, 0, 1, 1, "iron-ore", 0)

    chest = w.place_entity("chest", 2, 1)
    belt = w.place_entity("belt", 3, 2, "E")
    assert w.query_entities(rect=Rect(2, 1, 2, 2)) == [chest, belt]
    assert w.query_entities(entity_type=EntityType.BELT, rect=(2, 1, 2, 2)) == [belt]
    assert w.query_entities(rect=(8, 8, 2, 2)) == []
    assert w.iter_entities_in_box(2, 1, 3, 2) == [chest, belt]
    assert [d.item_type for d in w.query_deposits(rect=(0, 0, 3, 3))] == ["copper-ore"]
    assert w.query_deposits(rect=(5, 5, 2, 2)) == []


def test_entity_buffers_limits_and_error_guards():
    with pytest.raises(ValueError):
        Deposit(0, 0, "", 5)
    with pytest.raises(ValueError):
        Deposit(0, 0, "iron-ore", 0)
    with pytest.raises(ValueError):
        BeltItem(uid=-1, item_type="iron-ore", pos=0)
    with pytest.raises(ValueError):
        BeltItem(uid=1, item_type="", pos=0)

    buf = ItemBuffer(max_total=5, max_per_item=3)
    assert buf.add("iron-ore", 3)
    assert not buf.add("iron-ore", 1)
    assert buf.add("copper-ore", 2)
    assert not buf.add("coal", 1)
    with pytest.raises(ValueError):
        buf.load_counts({"iron-ore": 0})
    with pytest.raises(ValueError):
        buf.load_counts({"iron-ore": 4})

    belt = Belt(0, 0, Direction.E)
    with pytest.raises(ValueError):
        belt.get_lane("center")  # type: ignore[arg-type]
    assert belt.try_drop_item(1, "iron-ore", LaneSide.LEFT, 100)
    assert belt.try_drop_item(2, "iron-plate", LaneSide.RIGHT, 100)
    t1 = belt.try_take_item()
    t2 = belt.try_take_item()
    assert t1 is not None and t1.uid == 1
    assert t2 is not None and t2.uid == 2
    assert belt.try_take_item() is None

    chest = Chest(0, 0)
    assert not chest.can_add_item("iron-ore", 0)
    with pytest.raises(ValueError):
        chest.add_item("iron-ore", 0)
    assert chest.add_item("iron-ore", CHEST_ITEM_LIMIT)
    assert not chest.add_item("iron-ore", 1)
    assert chest.take_item(lambda name: name == "copper-ore") is None
    assert chest.take_item(lambda name: name == "iron-ore") == "iron-ore"
    assert chest.take_item() == "iron-ore"
    assert chest.total_items() == CHEST_ITEM_LIMIT - 2

    miner = Miner(0, 0)
    with pytest.raises(ValueError):
        miner.add_output("iron-ore", 0)
    assert miner.add_output("iron-ore", MINER_OUTPUT_TOTAL_LIMIT)
    assert not miner.can_produce()
    assert not miner.output_buffer.is_empty()
    assert miner.take_output() == "iron-ore"

    asm = Assembler(0, 0)
    asm.set_recipe("gear")
    assert asm.add_input("iron-plate", ASSEMBLER_INPUT_LIMIT_PER_ITEM)
    assert not asm.add_input("iron-plate", 1)
    assert not asm.add_input("copper-plate", 1)


def test_engine_command_error_guards():
    e = FactoryEngine(6, 6)
    with pytest.raises(ValueError):
        e.tick(-1)
    with pytest.raises(ValueError):
        e.tick(True)
    with pytest.raises(ValueError):
        e.set_recipe(0, 0, "unknown-recipe")
    with pytest.raises(ValueError):
        e.insert_into_chest(0, 0, "", 1)
    with pytest.raises(ValueError):
        e.insert_into_chest(0, 0, "iron-ore", 0)
    with pytest.raises(ValueError):
        e.insert_into_chest(0, 0, "iron-ore", True)
    with pytest.raises(ValueError):
        e.drop_item_on_belt(0, 0, "")
    with pytest.raises(ValueError):
        e.drop_item_on_belt(0, 0, "iron-ore", "center")  # type: ignore[arg-type]

    assert not e.insert_into_chest(0, 0, "iron-ore", 1)
    assert not e.drop_item_on_belt(0, 0, "iron-ore")
    assert e._world.next_item_uid == 1

    assert e.place_entity("chest", 0, 0)
    assert not e.drop_item_on_belt(0, 0, "iron-ore")
    assert e._world.next_item_uid == 1
    assert not e.set_recipe(0, 0, "gear")