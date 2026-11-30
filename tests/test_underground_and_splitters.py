import copy
import json

import pytest

from factory_engine import (
    Direction,
    EntityType,
    FactoryEngine,
    LaneSide,
    PersistenceError,
    UndergroundMode,
)
from factory_engine.constants import (
    DROP_POS,
    ITEM_SPACING,
    MAX_POS,
    SAVE_FORMAT_VERSION,
    TILE_LEN,
    UNDERGROUND_MAX_SPAN,
    get_belt_speed,
    get_inserter_swing_ticks,
)
from factory_engine.entities import (
    DeadEndLink,
    SideLoadLink,
    Splitter,
    UndergroundLink,
)


def test_underground_pairing_max_span_obstacles_and_relinking():
    e = FactoryEngine(12, 6)
    exit_x = 1 + UNDERGROUND_MAX_SPAN + 1  # 4 intermediate cells: x=2..5

    assert e.place_entity("belt", 0, 2, "E")
    assert e.place_entity(
        "underground_belt", 1, 2, "E", underground_mode=UndergroundMode.ENTRANCE
    )
    assert e.place_entity(
        "underground_belt", exit_x, 2, "E", underground_mode="exit"
    )
    assert e.place_entity("belt", exit_x + 1, 2, "E")

    # Obstacles between entrance and exit must not break pairing.
    assert e.place_entity("chest", 2, 2)
    assert e.place_entity("belt", 3, 2, "S")
    assert e.place_entity(
        "underground_belt", 4, 2, "E", tier=2, underground_mode="exit"
    )
    assert e.place_entity(
        "underground_belt", 5, 2, "N", underground_mode="exit"
    )

    assert e.drop_item_on_belt(0, 2, "iron-ore", LaneSide.LEFT)
    e.tick(1)
    ent = e._world.get_underground_at(1, 2)
    ex = e._world.get_underground_at(exit_x, 2)
    assert ent is not None and ex is not None
    assert ent.link == UndergroundLink(ex)

    view = e.get_entity_at(1, 2)
    assert view is not None and view.underground_mode is UndergroundMode.ENTRANCE

    # Belt(0,2) -> Entrance(1,2) -> Exit(6,2) -> Belt(7,2): 3.5 tiles at speed 8 = 112 ticks.
    e.tick(120)
    e.validate_state()
    items = e.get_belt_items()
    assert len(items) == 1
    assert (items[0].tile_x, items[0].tile_y) == (exit_x + 1, 2)
    assert items[0].lane is LaneSide.LEFT

    # Span > UNDERGROUND_MAX_SPAN (5 intermediate cells) must not pair.
    assert e.remove_entity(exit_x, 2)
    assert e.place_entity(
        "underground_belt", exit_x + 1, 3, "E", underground_mode="exit"
    )
    assert e.place_entity(
        "underground_belt", 1, 3, "E", underground_mode="entrance"
    )
    assert e.drop_item_on_belt(1, 3, "iron-plate", LaneSide.RIGHT)
    e.tick(40)
    e.validate_state()
    too_far = e._world.get_underground_at(1, 3)
    assert too_far is not None and isinstance(too_far.link, DeadEndLink)
    front = too_far.get_lane(LaneSide.RIGHT).front_item()
    assert front is not None and front.pos == MAX_POS


def test_underground_intermediate_entrance_blocks_outer_pair():
    e = FactoryEngine(10, 4)
    assert e.place_entity("underground_belt", 1, 1, "E", underground_mode="entrance")
    assert e.place_entity("underground_belt", 3, 1, "E", underground_mode="entrance")
    assert e.place_entity("underground_belt", 5, 1, "E", underground_mode="exit")

    assert e.drop_item_on_belt(1, 1, "iron-ore", LaneSide.LEFT)
    assert e.drop_item_on_belt(3, 1, "iron-plate", LaneSide.LEFT)
    e.tick(40)
    e.validate_state()

    outer = e._world.get_underground_at(1, 1)
    inner = e._world.get_underground_at(3, 1)
    ex = e._world.get_underground_at(5, 1)
    assert outer is not None and inner is not None and ex is not None
    assert isinstance(outer.link, DeadEndLink)
    assert inner.link == UndergroundLink(ex)

    by_type = {it.item_type: it for it in e.get_belt_items()}
    assert (by_type["iron-ore"].tile_x, by_type["iron-ore"].pos) == (1, MAX_POS)
    assert by_type["iron-plate"].tile_x == 5

    # Removing inner entrance restores outer -> exit link.
    assert e.remove_entity(3, 1)
    e.tick(10)
    e.validate_state()
    assert outer.link == UndergroundLink(ex)
    by_type = {it.item_type: it for it in e.get_belt_items()}
    assert by_type["iron-ore"].tile_x == 5


def test_underground_exit_rejects_rear_feed_and_accepts_side_load():
    e = FactoryEngine(6, 4)
    assert e.place_entity("belt", 0, 1, "E")
    assert e.place_entity("underground_belt", 1, 1, "E", underground_mode="exit")
    assert e.place_entity("belt", 1, 0, "S")

    assert e.drop_item_on_belt(0, 1, "iron-ore", LaneSide.LEFT)
    assert e.drop_item_on_belt(1, 0, "iron-plate", LaneSide.RIGHT)
    e.tick(30)
    e.validate_state()

    rear_belt = e._world.get_belt_at(0, 1)
    side_belt = e._world.get_belt_at(1, 0)
    ex = e._world.get_underground_at(1, 1)
    assert rear_belt is not None and side_belt is not None and ex is not None
    assert isinstance(rear_belt.link, DeadEndLink)
    assert side_belt.link == SideLoadLink(ex, LaneSide.LEFT)

    by_type = {it.item_type: it for it in e.get_belt_items()}
    assert (by_type["iron-ore"].tile_x, by_type["iron-ore"].pos) == (0, MAX_POS)
    assert (by_type["iron-plate"].tile_x, by_type["iron-plate"].lane) == (
        1,
        LaneSide.LEFT,
    )


def test_underground_and_splitter_tier3_speed_and_inserter_io():
    e = FactoryEngine(12, 8)
    assert e.place_entity("generator", 0, 4)
    assert e.place_entity("pole", 2, 3)
    assert e.place_entity("pole", 6, 3)

    assert e.place_entity("chest", 1, 1)
    assert e.place_entity("inserter", 2, 1, "E", tier=3)
    assert e.place_entity(
        "underground_belt", 3, 1, "E", tier=3, underground_mode="entrance"
    )
    assert e.place_entity(
        "underground_belt", 6, 1, "E", tier=3, underground_mode="exit"
    )
    assert e.place_entity("splitter", 7, 1, "E", tier=3)
    assert e.place_entity("inserter", 8, 1, "E", tier=3)
    assert e.place_entity("chest", 9, 1)

    assert e.insert_into_chest(1, 1, "iron-ore", 1)

    swing_t3 = get_inserter_swing_ticks(3)
    assert swing_t3 == 5
    e.tick(swing_t3)
    assert e.get_belt_items() == ()

    e.tick(1)
    items = e.get_belt_items()
    assert len(items) == 1
    assert (items[0].tile_x, items[0].pos) == (3, DROP_POS)

    e.tick(1)
    items = e.get_belt_items()
    assert items[0].pos == DROP_POS + get_belt_speed(3)

    # Item crosses underground (3->6) into splitter (7,1), then tier-3 inserter moves it to chest.
    e.tick(60)
    e.validate_state()
    dst = e.get_entity_at(9, 1)
    assert dst is not None and dst.inventory_dict() == {"iron-ore": 1}


@pytest.mark.parametrize(
    ("direction", "expected_size", "expected_left", "expected_right"),
    [
        (Direction.N, (2, 1), (4, 4), (5, 4)),
        (Direction.S, (2, 1), (5, 4), (4, 4)),
        (Direction.E, (1, 2), (4, 4), (4, 5)),
        (Direction.W, (1, 2), (4, 5), (4, 4)),
    ],
)
def test_splitter_geometry_and_side_mapping_all_directions(
    direction: Direction,
    expected_size: tuple[int, int],
    expected_left: tuple[int, int],
    expected_right: tuple[int, int],
):
    e = FactoryEngine(10, 10)
    assert e.place_entity("splitter", 4, 4, direction)
    sp = e._world.get_splitter_at(4, 4)
    assert sp is not None
    assert (sp.width, sp.height) == expected_size
    assert sp.side_cell(LaneSide.LEFT) == expected_left
    assert sp.side_cell(LaneSide.RIGHT) == expected_right
    assert sp.side_at_cell(*expected_left) is LaneSide.LEFT
    assert sp.side_at_cell(*expected_right) is LaneSide.RIGHT
    assert sp.side_at_cell(0, 0) is None

    # Dropping on either occupied cell lands on that exact half with valid world coords.
    assert e.drop_item_on_belt(expected_left[0], expected_left[1], "iron-ore", LaneSide.LEFT)
    assert e.drop_item_on_belt(
        expected_right[0], expected_right[1], "iron-plate", LaneSide.RIGHT
    )
    items = e.get_belt_items()
    assert len(items) == 2
    by_type = {it.item_type: it for it in items}
    assert (by_type["iron-ore"].tile_x, by_type["iron-ore"].tile_y) == expected_left
    assert (by_type["iron-plate"].tile_x, by_type["iron-plate"].tile_y) == expected_right
    e.validate_state()


def test_splitter_round_robin_fairness_and_lane_preservation():
    e = FactoryEngine(14, 6)
    assert e.place_entity("belt", 0, 1, "E")
    assert e.place_entity("splitter", 1, 1, "E")
    for x in range(2, 12):
        assert e.place_entity("belt", x, 1, "E")
        assert e.place_entity("belt", x, 2, "E")

    # 6 items on LEFT lane (uids 1..6), then 6 items on RIGHT lane (uids 7..12).
    for lane in (LaneSide.LEFT, LaneSide.RIGHT):
        for _ in range(6):
            assert e.drop_item_on_belt(0, 1, "iron-ore", lane)
            e.tick(12)
    e.tick(250)
    e.validate_state()

    top_items = [it for it in e.get_belt_items() if it.tile_y == 1 and it.tile_x >= 2]
    bot_items = [it for it in e.get_belt_items() if it.tile_y == 2 and it.tile_x >= 2]
    assert sorted(it.uid for it in top_items) == [1, 3, 5, 7, 9, 11]
    assert sorted(it.uid for it in bot_items) == [2, 4, 6, 8, 10, 12]
    assert sum(1 for it in top_items if it.lane is LaneSide.LEFT) == 3
    assert sum(1 for it in top_items if it.lane is LaneSide.RIGHT) == 3
    assert sum(1 for it in bot_items if it.lane is LaneSide.LEFT) == 3
    assert sum(1 for it in bot_items if it.lane is LaneSide.RIGHT) == 3


def test_splitter_saturated_2_to_1_merge_maintains_cross_tile_spacing():
    """Regression: saturated 2->1 merge must keep >= 64 spacing across splitter->belt seam."""
    e = FactoryEngine(8, 5)
    for x in (0, 1):
        assert e.place_entity("belt", x, 1, "E")
        assert e.place_entity("belt", x, 2, "E")
    assert e.place_entity("splitter", 2, 1, "E")
    for x in (3, 4, 5):
        assert e.place_entity("belt", x, 1, "E")

    for _ in range(200):
        e.drop_item_on_belt(0, 1, "iron-ore", LaneSide.LEFT)
        e.drop_item_on_belt(0, 2, "iron-plate", LaneSide.LEFT)
        e.tick(1)
        e.validate_state()

    out_items = [it for it in e.get_belt_items() if it.tile_x >= 3]
    out_counts: dict[str, int] = {}
    for it in out_items:
        out_counts[it.item_type] = out_counts.get(it.item_type, 0) + 1
    assert out_counts.get("iron-ore", 0) >= 4
    assert out_counts.get("iron-plate", 0) >= 4


def test_splitter_combined_priority_input_output_and_filter():
    e = FactoryEngine(10, 5)
    assert e.place_entity("belt", 0, 1, "E")
    assert e.place_entity("belt", 0, 2, "E")
    assert e.place_entity("splitter", 1, 1, "E")
    for x in range(2, 8):
        assert e.place_entity("belt", x, 1, "E")
        assert e.place_entity("belt", x, 2, "E")

    assert e.configure_splitter(
        1, 1, priority_input=LaneSide.RIGHT, priority_output=LaneSide.LEFT, filter_item="iron-plate"
    )
    ver_before = e._world.topology_version
    assert e.configure_splitter(
        1, 1, priority_input=LaneSide.RIGHT, priority_output=LaneSide.LEFT, filter_item="iron-plate"
    )
    assert e._world.topology_version == ver_before

    # uid 1 (LEFT in) vs uid 2 (RIGHT priority in) both plates -> both to y=1, uid 2 leads.
    assert e.drop_item_on_belt(0, 1, "iron-plate", LaneSide.LEFT)
    assert e.drop_item_on_belt(0, 2, "iron-plate", LaneSide.LEFT)
    # uid 3 (LEFT in) vs uid 4 (RIGHT priority in) both ore -> both to y=2, uid 4 leads.
    assert e.drop_item_on_belt(0, 1, "iron-ore", LaneSide.RIGHT)
    assert e.drop_item_on_belt(0, 2, "iron-ore", LaneSide.RIGHT)

    for _ in range(120):
        e.tick(1)
        e.validate_state()

    by_uid = {it.uid: it for it in e.get_belt_items()}
    assert by_uid[1].tile_y == 1 and by_uid[2].tile_y == 1
    assert by_uid[3].tile_y == 2 and by_uid[4].tile_y == 2
    assert (by_uid[2].tile_x * TILE_LEN + by_uid[2].pos) - (
        by_uid[1].tile_x * TILE_LEN + by_uid[1].pos
    ) >= ITEM_SPACING
    assert (by_uid[4].tile_x * TILE_LEN + by_uid[4].pos) - (
        by_uid[3].tile_x * TILE_LEN + by_uid[3].pos
    ) >= ITEM_SPACING


def test_splitter_priority_output_and_overflow():
    e = FactoryEngine(10, 5)
    assert e.place_entity("belt", 0, 1, "E")
    assert e.place_entity("splitter", 1, 1, "E")
    # Priority LEFT output is a single dead-end belt (capacity 4 on RIGHT lane).
    assert e.place_entity("belt", 2, 1, "E")
    for x in range(2, 8):
        assert e.place_entity("belt", x, 2, "E")

    # Configure via secondary cell (1, 2) to verify multi-tile lookup.
    assert e.configure_splitter(1, 2, priority_output=LaneSide.LEFT)
    view = e.get_entity_at(1, 1)
    assert view is not None and view.priority_output is LaneSide.LEFT

    for _ in range(7):
        assert e.drop_item_on_belt(0, 1, "iron-ore", LaneSide.RIGHT)
        e.tick(12)
    e.tick(200)
    e.validate_state()

    prio_branch = [it for it in e.get_belt_items() if it.tile_y == 1 and it.tile_x >= 2]
    overflow_branch = [it for it in e.get_belt_items() if it.tile_y == 2 and it.tile_x >= 2]
    assert len(prio_branch) == 4
    assert len(overflow_branch) == 3


def test_splitter_filter_strict_isolation_and_block():
    e = FactoryEngine(10, 5)
    assert e.place_entity("belt", 0, 1, "E")
    assert e.place_entity("splitter", 1, 1, "E")
    # LEFT output is a single dead-end belt (max 4 items on LEFT lane).
    assert e.place_entity("belt", 2, 1, "E")
    for x in range(2, 8):
        assert e.place_entity("belt", x, 2, "E")

    assert e.configure_splitter(
        1, 1, priority_output=LaneSide.LEFT, filter_item="iron-plate"
    )

    sequence = [
        "iron-plate",
        "iron-ore",
        "iron-plate",
        "iron-ore",
        "iron-plate",
        "iron-plate",
        "iron-ore",
        "iron-plate",  # 5th plate must block, never leak to RIGHT output
    ]
    for item_type in sequence:
        assert e.drop_item_on_belt(0, 1, item_type, LaneSide.LEFT)
        e.tick(16)
    e.tick(200)
    e.validate_state()

    left_out = [it for it in e.get_belt_items() if it.tile_y == 1 and it.tile_x >= 2]
    right_out = [it for it in e.get_belt_items() if it.tile_y == 2 and it.tile_x >= 2]
    assert len(left_out) == 4
    assert all(it.item_type == "iron-plate" for it in left_out)
    assert len(right_out) == 3
    assert all(it.item_type == "iron-ore" for it in right_out)
    assert e.count_all_items() == {"iron-plate": 5, "iron-ore": 3}


def test_splitter_priority_input_and_chained_splitters():
    e = FactoryEngine(10, 6)
    assert e.place_entity("belt", 0, 1, "E")
    assert e.place_entity("belt", 0, 2, "E")
    assert e.place_entity("splitter", 1, 1, "E")
    assert e.place_entity("splitter", 2, 1, "E")
    # Single output line at y=1 forces both items onto one belt in priority order.
    for x in range(3, 8):
        assert e.place_entity("belt", x, 1, "E")

    assert e.configure_splitter(
        1, 1, priority_input=LaneSide.RIGHT, priority_output=LaneSide.LEFT
    )
    assert e.configure_splitter(
        2, 1, priority_input=LaneSide.LEFT, priority_output=LaneSide.LEFT
    )

    assert e.drop_item_on_belt(0, 1, "iron-ore", LaneSide.LEFT)
    assert e.drop_item_on_belt(0, 2, "iron-plate", LaneSide.LEFT)
    e.tick(120)
    e.validate_state()

    out_items = [it for it in e.get_belt_items() if it.tile_x >= 3]
    assert len(out_items) == 2
    assert all(it.tile_y == 1 for it in out_items)
    by_type = {it.item_type: it for it in out_items}
    plate_dist = by_type["iron-plate"].tile_x * TILE_LEN + by_type["iron-plate"].pos
    ore_dist = by_type["iron-ore"].tile_x * TILE_LEN + by_type["iron-ore"].pos
    assert plate_dist - ore_dist >= ITEM_SPACING


def test_splitter_saturated_closed_loop_rotates_without_deadlock():
    e = FactoryEngine(6, 5)
    assert e.place_entity("splitter", 2, 1, "E")

    # Top loop (6 tiles total including splitter LEFT at (2, 1)):
    assert e.place_entity("belt", 3, 1, "N")
    assert e.place_entity("belt", 3, 0, "W")
    assert e.place_entity("belt", 2, 0, "W")
    assert e.place_entity("belt", 1, 0, "S")
    assert e.place_entity("belt", 1, 1, "E")

    # Bottom loop (6 tiles total including splitter RIGHT at (2, 2)):
    assert e.place_entity("belt", 3, 2, "S")
    assert e.place_entity("belt", 3, 3, "W")
    assert e.place_entity("belt", 2, 3, "W")
    assert e.place_entity("belt", 1, 3, "N")
    assert e.place_entity("belt", 1, 2, "E")

    # Pack both 6-tile loops to 100% capacity on LEFT lane: 48 items total.
    for _ in range(24):
        assert e.drop_item_on_belt(1, 1, "iron-ore", LaneSide.LEFT)
        assert e.drop_item_on_belt(1, 2, "iron-plate", LaneSide.LEFT)
        e.tick(ITEM_SPACING // get_belt_speed(1))

    assert len(e.get_belt_items()) == 48
    e.validate_state()

    before = {(it.uid, it.tile_x, it.tile_y, it.pos) for it in e.get_belt_items()}
    for _ in range(20):
        e.tick(1)
        e.validate_state()
    after = {(it.uid, it.tile_x, it.tile_y, it.pos) for it in e.get_belt_items()}

    assert len(after) == 48
    assert after != before


def test_splitter_output_side_loading_into_perpendicular_belt():
    e = FactoryEngine(6, 6)
    assert e.place_entity("splitter", 1, 2, "E")
    # Perpendicular north-bound belt line at x=2 (with straight feeder from (2, 3)).
    assert e.place_entity("belt", 2, 3, "N")
    assert e.place_entity("belt", 2, 2, "N")
    assert e.place_entity("belt", 2, 1, "N")
    assert e.place_entity("belt", 2, 0, "N")

    assert e.drop_item_on_belt(1, 2, "iron-ore", LaneSide.LEFT)
    e.tick(50)
    e.validate_state()

    items = e.get_belt_items()
    assert len(items) == 1
    assert items[0].tile_x == 2
    assert items[0].lane is LaneSide.LEFT


def test_configure_splitter_and_underground_command_guards():
    e = FactoryEngine(6, 6)
    assert e.place_entity("splitter", 1, 1, "E")
    assert e.place_entity("chest", 0, 0)

    with pytest.raises(ValueError):
        e.place_entity("underground_belt", 3, 3, "E")
    with pytest.raises(ValueError):
        e.place_entity("underground_belt", 3, 3, "E", underground_mode="sideways")
    with pytest.raises(ValueError):
        e.place_entity("belt", 3, 3, "E", underground_mode="entrance")
    with pytest.raises(ValueError):
        e.configure_splitter(1, 1, filter_item="iron-ore")
    with pytest.raises(ValueError):
        e.configure_splitter(1, 1, priority_output="left")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        e.configure_splitter(1, 1, priority_output=LaneSide.LEFT, filter_item=" ")

    assert not e.configure_splitter(0, 0, priority_output=LaneSide.LEFT)
    assert not e.configure_splitter(5, 5, priority_output=LaneSide.LEFT)
    assert e.configure_splitter(
        1, 1, priority_input=LaneSide.RIGHT, priority_output=LaneSide.LEFT, filter_item="gear"
    )
    assert e.configure_splitter(1, 1)  # clears all priorities/filter
    view = e.get_entity_at(1, 1)
    assert view is not None
    assert view.priority_input is None
    assert view.priority_output is None
    assert view.filter_item is None


def test_golden_save_from_design_doc_section_6():
    golden_json = json.dumps(
        {
            "version": SAVE_FORMAT_VERSION,
            "width": 64,
            "height": 64,
            "tick": 1200,
            "next_item_uid": 42,
            "deposits": [
                {"x": 10, "y": 10, "item_type": "iron-ore", "amount": 500}
            ],
            "entities": [
                {
                    "type": "belt",
                    "x": 14,
                    "y": 11,
                    "direction": "E",
                    "tier": 1,
                    "lanes": {
                        "left": [],
                        "right": [{"uid": 17, "item_type": "iron-ore", "pos": 191}],
                    },
                },
                {
                    "type": "splitter",
                    "x": 15,
                    "y": 11,
                    "direction": "E",
                    "tier": 2,
                    "priority_input": None,
                    "priority_output": "left",
                    "filter_item": "iron-ore",
                    "next_input_side": "left",
                    "next_output_side": "left",
                    "sides": {
                        "left": {"left": [], "right": []},
                        "right": {"left": [], "right": []},
                    },
                },
                {
                    "type": "assembler",
                    "x": 21,
                    "y": 10,
                    "recipe_id": "iron-plate",
                    "input_buffer": {"iron-ore": 1},
                    "output_buffer": {},
                    "progress": 96000,
                },
            ],
        }
    )

    e = FactoryEngine.from_json(golden_json)
    e.validate_state()
    assert e.get_tick() == 1200

    items = e.get_belt_items()
    assert len(items) == 1
    assert items[0].uid == 17
    assert items[0].item_type == "iron-ore"
    assert (items[0].tile_x, items[0].tile_y) == (14, 11)
    assert items[0].lane is LaneSide.RIGHT
    assert items[0].pos == 191

    sp = e.get_entity_at(15, 11)
    assert sp is not None
    assert sp.entity_type is EntityType.SPLITTER
    assert sp.tier == 2
    assert sp.priority_input is None
    assert sp.priority_output is LaneSide.LEFT
    assert sp.filter_item == "iron-ore"

    asm = e.get_entity_at(21, 10)
    assert asm is not None
    assert asm.recipe_id == "iron-plate"
    assert asm.progress == 96000
    assert asm.input_dict() == {"iron-ore": 1}


def test_underground_and_splitter_persistence_roundtrip_and_errors():
    e1 = FactoryEngine(10, 6)
    assert e1.place_entity("belt", 0, 1, "E", tier=2)
    assert e1.place_entity(
        "underground_belt", 1, 1, "E", tier=2, underground_mode="entrance"
    )
    assert e1.place_entity(
        "underground_belt", 4, 1, "E", tier=2, underground_mode="exit"
    )
    assert e1.place_entity("splitter", 5, 1, "E", tier=2)
    assert e1.place_entity("belt", 6, 1, "E", tier=2)
    assert e1.place_entity("belt", 6, 2, "E", tier=2)
    assert e1.configure_splitter(5, 1, priority_input=LaneSide.LEFT)

    assert e1.drop_item_on_belt(0, 1, "iron-ore", LaneSide.LEFT)
    e1.tick(35)
    assert e1.drop_item_on_belt(0, 1, "iron-plate", LaneSide.RIGHT)
    e1.tick(10)

    e2 = FactoryEngine.from_json(e1.to_json())
    assert e2.to_json() == e1.to_json()
    e1.tick(60)
    e2.tick(60)
    assert e2.to_json() == e1.to_json()
    e2.validate_state()

    base = e1.to_dict()

    # Missing mode on underground_belt
    bad_ug = copy.deepcopy(base)
    for ent in bad_ug["entities"]:
        if ent["type"] == "underground_belt":
            del ent["mode"]
            break
    with pytest.raises(PersistenceError):
        FactoryEngine.from_dict(bad_ug)

    # Splitter filter without priority_output
    bad_filter = copy.deepcopy(base)
    for ent in bad_filter["entities"]:
        if ent["type"] == "splitter":
            ent["filter_item"] = "iron-ore"
            ent["priority_output"] = None
            break
    with pytest.raises(PersistenceError):
        FactoryEngine.from_dict(bad_filter)

    # Splitter bad sides keys
    bad_sides = copy.deepcopy(base)
    for ent in bad_sides["entities"]:
        if ent["type"] == "splitter":
            ent["sides"] = {"left": {"left": [], "right": []}}
            break
    with pytest.raises(PersistenceError):
        FactoryEngine.from_dict(bad_sides)

    # Splitter invalid next_output_side
    bad_rr = copy.deepcopy(base)
    for ent in bad_rr["entities"]:
        if ent["type"] == "splitter":
            ent["next_output_side"] = "middle"
            break
    with pytest.raises(PersistenceError):
        FactoryEngine.from_dict(bad_rr)
