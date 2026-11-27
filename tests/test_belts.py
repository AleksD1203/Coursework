from factory_engine import FactoryEngine, LaneSide
from factory_engine.constants import (
    DROP_POS,
    ITEM_SPACING,
    MAX_POS,
    TILE_LEN,
    get_belt_speed,
)
from factory_engine.entities import DeadEndLink, SideLoadLink, StraightLink


def test_straight_belt_and_transition():
    speed = get_belt_speed(1)
    e = FactoryEngine(5, 5)
    assert e.place_entity("belt", 0, 0, "E")
    assert e.place_entity("belt", 1, 0, "E")
    assert e.drop_item_on_belt(0, 0, "iron-ore", LaneSide.LEFT)

    e.tick(1)
    items = e.get_belt_items()
    assert len(items) == 1
    assert (items[0].tile_x, items[0].tile_y) == (0, 0)
    assert items[0].pos == DROP_POS + speed

    e.tick(15)
    items = e.get_belt_items()
    assert (items[0].tile_x, items[0].tile_y) == (1, 0)
    assert items[0].lane is LaneSide.LEFT
    assert items[0].pos == 0

    e.tick(1)
    assert e.get_belt_items()[0].pos == speed
    e.validate_state()


def test_backpressure_dead_end_and_boundary():
    e = FactoryEngine(6, 3)
    for x in range(3):
        assert e.place_entity("belt", x, 0, "E")

    dropped = 0
    for _ in range(100):
        if dropped < 5 and e.drop_item_on_belt(0, 0, "iron-ore", LaneSide.LEFT):
            dropped += 1
        e.tick(1)
        e.validate_state()

    assert dropped == 5
    e.tick(150)
    e.validate_state()

    b1 = e._world.get_belt_at(1, 0)
    b2 = e._world.get_belt_at(2, 0)
    assert b1 is not None and b2 is not None

    assert [i.pos for i in b2.get_lane(LaneSide.LEFT).items] == [255, 191, 127, 63]
    assert [i.pos for i in b1.get_lane(LaneSide.LEFT).items] == [255]
    assert e.count_all_items() == {"iron-ore": 5}


def test_curve_preserves_lanes():
    e = FactoryEngine(5, 5)
    assert e.place_entity("belt", 0, 0, "E")
    assert e.place_entity("belt", 1, 0, "S")

    assert e.drop_item_on_belt(0, 0, "iron-ore", LaneSide.LEFT)
    assert e.drop_item_on_belt(0, 0, "iron-plate", LaneSide.RIGHT)

    e.tick(20)
    e.validate_state()

    b0 = e._world.get_belt_at(0, 0)
    b1 = e._world.get_belt_at(1, 0)
    assert b0 is not None and b1 is not None
    assert b0.link == StraightLink(b1)

    by_type = {i.item_type: i for i in e.get_belt_items()}
    assert (by_type["iron-ore"].tile_x, by_type["iron-ore"].tile_y) == (1, 0)
    assert by_type["iron-ore"].lane is LaneSide.LEFT
    assert (by_type["iron-plate"].tile_x, by_type["iron-plate"].tile_y) == (1, 0)
    assert by_type["iron-plate"].lane is LaneSide.RIGHT


def test_head_on_belts_do_not_connect():
    e = FactoryEngine(5, 3)
    assert e.place_entity("belt", 0, 0, "E")
    assert e.place_entity("belt", 1, 0, "W")

    assert e.drop_item_on_belt(0, 0, "iron-ore", LaneSide.LEFT)
    assert e.drop_item_on_belt(1, 0, "iron-plate", LaneSide.LEFT)

    e.tick(40)
    e.validate_state()

    b0 = e._world.get_belt_at(0, 0)
    b1 = e._world.get_belt_at(1, 0)
    assert b0 is not None and b1 is not None
    assert isinstance(b0.link, DeadEndLink)
    assert isinstance(b1.link, DeadEndLink)
    assert b0.get_lane(LaneSide.LEFT).items[0].pos == MAX_POS
    assert b1.get_lane(LaneSide.LEFT).items[0].pos == MAX_POS


def test_side_loading_drop_pos_and_stall():
    e = FactoryEngine(6, 4)
    assert e.place_entity("belt", 0, 1, "E")
    assert e.place_entity("belt", 1, 1, "E")
    assert e.place_entity("belt", 2, 1, "E")
    assert e.place_entity("belt", 1, 2, "N")

    assert e.drop_item_on_belt(0, 1, "iron-ore", LaneSide.RIGHT)
    assert e.drop_item_on_belt(1, 2, "iron-plate", LaneSide.LEFT)

    e.tick(16)
    e.validate_state()

    side = e._world.get_belt_at(1, 2)
    target = e._world.get_belt_at(1, 1)
    assert side is not None and target is not None
    assert side.link == SideLoadLink(target, LaneSide.RIGHT)

    by_type = {i.item_type: i for i in e.get_belt_items()}
    assert (by_type["iron-plate"].tile_x, by_type["iron-plate"].tile_y) == (1, 1)
    assert by_type["iron-plate"].lane is LaneSide.RIGHT
    assert by_type["iron-plate"].pos == DROP_POS
    assert abs(by_type["iron-plate"].pos - by_type["iron-ore"].pos) >= ITEM_SPACING

    assert e.remove_entity(2, 1)
    e.tick(80)
    for _ in range(10):
        e.drop_item_on_belt(0, 1, "iron-ore", LaneSide.RIGHT)
        e.drop_item_on_belt(1, 2, "iron-plate", LaneSide.LEFT)
        e.tick(10)
        e.validate_state()
    e.tick(40)
    e.validate_state()

    assert target.get_lane(LaneSide.RIGHT).count() == 4
    side_front = side.get_lane(LaneSide.LEFT).front_item()
    assert side_front is not None
    assert side_front.pos == MAX_POS


def test_closed_loop_speed_and_full_saturation():
    speed = get_belt_speed(1)
    e = FactoryEngine(4, 4)
    assert e.place_entity("belt", 0, 0, "E")
    assert e.place_entity("belt", 1, 0, "S")
    assert e.place_entity("belt", 1, 1, "W")
    assert e.place_entity("belt", 0, 1, "N")

    assert e.drop_item_on_belt(0, 0, "iron-ore", LaneSide.LEFT)
    e.validate_state()

    for coord in ((0, 0), (1, 0), (1, 1), (0, 1)):
        belt = e._world.get_belt_at(*coord)
        assert belt is not None and isinstance(belt.link, StraightLink)

    prev = e.get_belt_items()[0]
    for _ in range(200):
        e.tick(1)
        e.validate_state()
        items = e.get_belt_items()
        assert len(items) == 1
        cur = items[0]
        if (cur.tile_x, cur.tile_y) == (prev.tile_x, prev.tile_y):
            step = cur.pos - prev.pos
        else:
            step = cur.pos + TILE_LEN - prev.pos
        assert step == speed
        prev = cur

    # Pack all 16 slots (4 tiles * 4 items/tile) and verify saturated loop still rotates at full speed.
    e_full = FactoryEngine(4, 4)
    assert e_full.place_entity("belt", 0, 0, "E")
    assert e_full.place_entity("belt", 1, 0, "S")
    assert e_full.place_entity("belt", 1, 1, "W")
    assert e_full.place_entity("belt", 0, 1, "N")

    for i in range(16):
        assert e_full.drop_item_on_belt(0, 0, "iron-ore", LaneSide.LEFT)
        if i < 15:
            e_full.tick(ITEM_SPACING // speed)
            e_full.validate_state()

    assert len(e_full.get_belt_items()) == 16
    prev_by_uid = {it.uid: it for it in e_full.get_belt_items()}
    for _ in range(64):
        e_full.tick(1)
        e_full.validate_state()
        cur_items = e_full.get_belt_items()
        assert len(cur_items) == 16
        for cur in cur_items:
            old = prev_by_uid[cur.uid]
            step = (
                cur.pos - old.pos
                if (cur.tile_x, cur.tile_y) == (old.tile_x, old.tile_y)
                else cur.pos + TILE_LEN - old.pos
            )
            assert step == speed
        prev_by_uid = {it.uid: it for it in cur_items}


def test_side_load_feeding_into_loop():
    e = FactoryEngine(5, 5)
    assert e.place_entity("belt", 0, 1, "E")
    assert e.place_entity("belt", 1, 0, "S")
    assert e.place_entity("belt", 1, 1, "E")
    assert e.place_entity("belt", 2, 1, "N")
    assert e.place_entity("belt", 2, 0, "W")

    e.validate_state()
    feeder = e._world.get_belt_at(1, 0)
    target = e._world.get_belt_at(1, 1)
    assert feeder is not None and target is not None
    assert feeder.link == SideLoadLink(target, LaneSide.LEFT)

    injected = 0
    for t in range(250):
        if t % 12 == 0 and injected < 14:
            if e.drop_item_on_belt(0, 1, "iron-ore", LaneSide.LEFT):
                injected += 1
        if t % 16 == 0 and injected < 14:
            if e.drop_item_on_belt(2, 0, "iron-plate", LaneSide.RIGHT):
                injected += 1
        e.tick(1)
        e.validate_state()
        assert sum(e.count_all_items().values()) == injected

    assert injected >= 10


def test_mixed_tier_belts_backpressure():
    fast_speed = get_belt_speed(2)
    e = FactoryEngine(5, 3)
    assert e.place_entity("belt", 0, 0, "E", tier=2)
    assert e.place_entity("belt", 1, 0, "E", tier=1)
    assert e.place_entity("belt", 2, 0, "E", tier=1)

    assert e.drop_item_on_belt(0, 0, "iron-ore", LaneSide.LEFT)
    e.tick(1)
    assert e.get_belt_items()[0].pos == DROP_POS + fast_speed

    dropped = 1
    for _ in range(80):
        if dropped < 6 and e.drop_item_on_belt(0, 0, "iron-ore", LaneSide.LEFT):
            dropped += 1
        e.tick(1)
        e.validate_state()

    e.tick(120)
    e.validate_state()
    assert dropped == 6
    assert e.count_all_items() == {"iron-ore": 6}
    b1 = e._world.get_belt_at(1, 0)
    b2 = e._world.get_belt_at(2, 0)
    assert b1 is not None and b2 is not None
    assert [i.pos for i in b2.get_lane(LaneSide.LEFT).items] == [255, 191, 127, 63]
    assert [i.pos for i in b1.get_lane(LaneSide.LEFT).items] == [255, 191]