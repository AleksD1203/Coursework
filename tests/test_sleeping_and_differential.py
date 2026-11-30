from pathlib import Path

from hypothesis import given, settings, strategies as st
import pytest

from factory_engine import Direction, FactoryEngine, LaneSide, UndergroundMode


def test_sleeping_quiescence_and_all_wake_events():
    e = FactoryEngine(14, 8, use_sleeping=True)
    e.add_resource_patch(1, 2, 1, 1, "iron-ore", 1)

    assert e.place_entity("generator", 0, 5)
    assert e.place_entity("pole", 2, 4)
    assert e.place_entity("pole", 7, 4)
    assert e.place_entity("pole", 10, 2)
    assert e.place_entity("miner", 1, 2)
    assert e.place_entity("inserter", 3, 2, "E")
    assert e.place_entity("belt", 4, 2, "E")
    assert e.place_entity("inserter", 5, 2, "E")
    assert e.place_entity("assembler", 6, 1)
    assert e.set_recipe(6, 1, "iron-plate")
    assert e.place_entity("inserter", 9, 1, "E")
    assert e.place_entity("chest", 10, 1)

    # Run until the single ore becomes 1 iron-plate in the chest and everything settles.
    e.tick(400)
    assert e._scheduler.active_counts() == {
        "miners": 0,
        "assemblers": 0,
        "inserters": 0,
        "belt_components": 0,
    }
    dst = e.get_entity_at(10, 1)
    assert dst is not None and dst.inventory_dict() == {"iron-plate": 1}

    # 1. Wake miner via add_resource_patch.
    e.add_resource_patch(1, 2, 1, 1, "iron-ore", 1)
    assert e._scheduler.active_counts()["miners"] == 1
    e.tick(400)
    dst = e.get_entity_at(10, 1)
    assert dst is not None and dst.inventory_dict() == {"iron-plate": 2}
    assert sum(e._scheduler.active_counts().values()) == 0

    # 2. Wake belt component + watcher inserter via drop_item_on_belt.
    assert e.drop_item_on_belt(4, 2, "iron-ore", LaneSide.LEFT)
    assert e._scheduler.active_counts()["belt_components"] == 1
    e.tick(300)
    dst = e.get_entity_at(10, 1)
    assert dst is not None and dst.inventory_dict() == {"iron-plate": 3}
    assert sum(e._scheduler.active_counts().values()) == 0

    # 3. Wake assembler via set_recipe + chest via insert_into_chest.
    assert e.place_entity("inserter", 11, 1, "E")
    assert e.place_entity("chest", 12, 1)
    e.tick(120)
    assert sum(e._scheduler.active_counts().values()) == 0

    assert e.insert_into_chest(10, 1, "iron-plate", 1)
    assert e._scheduler.active_counts()["inserters"] >= 1
    e.tick(60)
    end_chest = e.get_entity_at(12, 1)
    assert end_chest is not None and end_chest.inventory_dict() == {"iron-plate": 4}

    assert e.set_recipe(6, 1, "gear")
    assert e._scheduler.active_counts()["assemblers"] == 1
    e.tick(5)
    assert e._scheduler.active_counts()["assemblers"] == 0
    e.validate_state()


@pytest.mark.parametrize("direction", [Direction.E, Direction.W])
def test_sleeping_phase4_same_tick_and_reverse_order_wakeup(direction: Direction):
    """Compare plain vs sleeping when inserters wake each other in forward (E) and reverse (W) order."""
    plain = FactoryEngine(10, 6, use_sleeping=False)
    sleeping = FactoryEngine(10, 6, use_sleeping=True)

    for eng in (plain, sleeping):
        assert eng.place_entity("generator", 0, 3)
        assert eng.place_entity("pole", 2, 2)
        assert eng.place_entity("pole", 6, 2)
        assert eng.place_entity("chest", 1, 1)
        assert eng.place_entity("inserter", 2, 1, direction, tier=3)
        assert eng.place_entity("chest", 3, 1)
        assert eng.place_entity("inserter", 4, 1, direction, tier=3)
        assert eng.place_entity("chest", 5, 1)

        # Let both inserters fall asleep while chests are empty.
        eng.tick(5)

    start_x = 1 if direction is Direction.E else 5
    end_x = 5 if direction is Direction.E else 1
    assert plain.insert_into_chest(start_x, 1, "iron-ore", 3)
    assert sleeping.insert_into_chest(start_x, 1, "iron-ore", 3)

    for _ in range(80):
        plain.tick(1)
        sleeping.tick(1)
        assert sleeping.to_json() == plain.to_json()
        assert sleeping.snapshot() == plain.snapshot()

    end_view = sleeping.get_entity_at(end_x, 1)
    assert end_view is not None and end_view.inventory_dict() == {"iron-ore": 3}
    sleeping.validate_state()


def test_use_sleeping_argument_guards_and_persistence_mode_switch(tmp_path: Path):
    with pytest.raises(ValueError):
        FactoryEngine(6, 6, use_sleeping="yes")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        FactoryEngine(6, 6, use_sleeping=1)  # type: ignore[arg-type]

    e = FactoryEngine(8, 6, use_sleeping=True)
    assert e.place_entity("belt", 0, 1, "E")
    assert e.place_entity("belt", 1, 1, "E")
    assert e.drop_item_on_belt(0, 1, "iron-ore", LaneSide.LEFT)
    e.tick(10)

    save_file = tmp_path / "mode_switch.json"
    e.save(save_file)

    # Invalid use_sleeping raises ValueError even when data/JSON/path itself is invalid.
    with pytest.raises(ValueError):
        FactoryEngine.from_dict({"bad": True}, use_sleeping=0)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        FactoryEngine.from_json("{broken", use_sleeping=None)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        FactoryEngine.load(tmp_path / "missing.json", use_sleeping="true")  # type: ignore[arg-type]

    loaded_plain = FactoryEngine.load(save_file, use_sleeping=False)
    loaded_sleep = FactoryEngine.load(save_file, use_sleeping=True)
    for _ in range(40):
        loaded_plain.tick(1)
        loaded_sleep.tick(1)
        assert loaded_sleep.to_json() == loaded_plain.to_json()
        assert loaded_sleep.snapshot() == loaded_plain.snapshot()


_DIRS = st.sampled_from(list(Direction))
_SIDES = st.sampled_from([LaneSide.LEFT, LaneSide.RIGHT])
_ITEMS = st.sampled_from(["iron-ore", "iron-plate", "gear"])
_TIERS = st.integers(min_value=1, max_value=3)


def _command_strategy():
    return st.one_of(
        st.tuples(st.just("place_belt"), st.integers(0, 9), st.integers(0, 7), _DIRS, _TIERS),
        st.tuples(
            st.just("place_ug"),
            st.integers(0, 9),
            st.integers(0, 7),
            _DIRS,
            st.sampled_from([UndergroundMode.ENTRANCE, UndergroundMode.EXIT]),
            _TIERS,
        ),
        st.tuples(st.just("place_splitter"), st.integers(0, 8), st.integers(0, 6), _DIRS, _TIERS),
        st.tuples(st.just("place_inserter"), st.integers(0, 9), st.integers(0, 7), _DIRS, _TIERS),
        st.tuples(st.just("place_chest"), st.integers(0, 9), st.integers(0, 7)),
        st.tuples(st.just("place_miner"), st.integers(0, 8), st.integers(0, 6)),
        st.tuples(st.just("place_assembler"), st.integers(0, 7), st.integers(0, 5)),
        st.tuples(st.just("place_pole"), st.integers(0, 9), st.integers(0, 7)),
        st.tuples(st.just("place_generator"), st.integers(0, 8), st.integers(0, 6)),
        st.tuples(st.just("remove"), st.integers(0, 9), st.integers(0, 7)),
        st.tuples(
            st.just("set_recipe"),
            st.integers(0, 9),
            st.integers(0, 7),
            st.sampled_from([None, "iron-plate", "gear"]),
        ),
        st.tuples(
            st.just("configure_splitter"),
            st.integers(0, 9),
            st.integers(0, 7),
            st.sampled_from([None, LaneSide.LEFT, LaneSide.RIGHT]),
            st.sampled_from([None, LaneSide.LEFT, LaneSide.RIGHT]),
            st.booleans(),
            _ITEMS,
        ),
        st.tuples(st.just("drop_belt"), st.integers(0, 9), st.integers(0, 7), _ITEMS, _SIDES),
        st.tuples(st.just("insert_chest"), st.integers(0, 9), st.integers(0, 7), _ITEMS, st.integers(1, 3)),
        st.tuples(st.just("add_ore"), st.integers(0, 8), st.integers(0, 6), st.integers(1, 5)),
        st.tuples(st.just("tick"), st.integers(1, 8)),
    )


def _apply_command(eng: FactoryEngine, cmd: tuple) -> object:
    kind = cmd[0]
    if kind == "place_belt":
        _, x, y, d, tier = cmd
        return eng.place_entity("belt", x, y, d, tier=tier)
    if kind == "place_ug":
        _, x, y, d, mode, tier = cmd
        return eng.place_entity("underground_belt", x, y, d, tier=tier, underground_mode=mode)
    if kind == "place_splitter":
        _, x, y, d, tier = cmd
        return eng.place_entity("splitter", x, y, d, tier=tier)
    if kind == "place_inserter":
        _, x, y, d, tier = cmd
        return eng.place_entity("inserter", x, y, d, tier=tier)
    if kind == "place_chest":
        _, x, y = cmd
        return eng.place_entity("chest", x, y)
    if kind == "place_miner":
        _, x, y = cmd
        return eng.place_entity("miner", x, y)
    if kind == "place_assembler":
        _, x, y = cmd
        return eng.place_entity("assembler", x, y)
    if kind == "place_pole":
        _, x, y = cmd
        return eng.place_entity("pole", x, y)
    if kind == "place_generator":
        _, x, y = cmd
        return eng.place_entity("generator", x, y)
    if kind == "remove":
        _, x, y = cmd
        return eng.remove_entity(x, y)
    if kind == "set_recipe":
        _, x, y, recipe = cmd
        return eng.set_recipe(x, y, recipe)
    if kind == "configure_splitter":
        _, x, y, pin, pout, use_filter, item = cmd
        flt = item if (use_filter and pout is not None) else None
        return eng.configure_splitter(
            x, y, priority_input=pin, priority_output=pout, filter_item=flt
        )
    if kind == "drop_belt":
        _, x, y, item, side = cmd
        return eng.drop_item_on_belt(x, y, item, side)
    if kind == "insert_chest":
        _, x, y, item, count = cmd
        return eng.insert_into_chest(x, y, item, count)
    if kind == "add_ore":
        _, x, y, amount = cmd
        eng.add_resource_patch(x, y, 2, 2, "iron-ore", amount)
        return None
    _, steps = cmd
    return eng.tick(steps)


@settings(max_examples=40)
@given(commands=st.lists(_command_strategy(), min_size=15, max_size=55))
def test_differential_plain_vs_sleeping_random_factories(commands: list[tuple]):
    plain = FactoryEngine(10, 8, use_sleeping=False)
    sleeping = FactoryEngine(10, 8, use_sleeping=True)

    for eng in (plain, sleeping):
        assert eng.place_entity("generator", 0, 6)
        assert eng.place_entity("pole", 2, 5)
        assert eng.place_entity("pole", 6, 5)
        assert eng.place_entity("pole", 2, 1)
        assert eng.place_entity("pole", 6, 1)

    for cmd in commands:
        if cmd[0] == "tick":
            for _ in range(cmd[1]):
                assert sleeping.tick(1) == plain.tick(1)
                assert sleeping.to_json() == plain.to_json()
                assert sleeping.snapshot() == plain.snapshot()
        else:
            r_plain = _apply_command(plain, cmd)
            r_sleep = _apply_command(sleeping, cmd)
            assert r_sleep == r_plain
            assert sleeping.to_json() == plain.to_json()
            assert sleeping.snapshot() == plain.snapshot()

    for _ in range(15):
        plain.tick(1)
        sleeping.tick(1)
        assert sleeping.to_json() == plain.to_json()
        assert sleeping.snapshot() == plain.snapshot()

    sleeping.validate_state()
    