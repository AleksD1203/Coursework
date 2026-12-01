import copy
import json
from pathlib import Path
from typing import Any

from hypothesis import event, given, settings
from hypothesis import strategies as st

from factory_engine import FactoryEngine, LaneSide, PersistenceError
from factory_engine.constants import DROP_POS, TILE_LEN
from factory_engine.entities import SideLoadLink

DIRS = ("N", "E", "S", "W")
LANES = (LaneSide.LEFT, LaneSide.RIGHT)
ITEMS = ("iron-ore", "iron-plate")
RECIPES_OPT = ("iron-plate", "gear", None)
ITEM_MASS = {
    "iron-ore": 1,
    "iron-plate": 1,
    "gear": 2,
}

JSON_VALUES = st.recursive(
    st.none()
    | st.booleans()
    | st.integers(-1000, 1000)
    | st.floats(allow_nan=False, allow_infinity=False)
    | st.text(max_size=16),
    lambda children: st.lists(children, max_size=5)
    | st.dictionaries(st.text(max_size=10), children, max_size=5),
    max_leaves=20,
)


def _total_iron_mass(e: FactoryEngine) -> int:
    counts = e.count_all_items()
    item_mass = sum(counts.get(k, 0) * m for k, m in ITEM_MASS.items())
    ore_left = sum(d.amount for d in e.get_deposits())
    return item_mass + ore_left


def _make_base_save_dict() -> dict[str, Any]:
    e = FactoryEngine(8, 8)
    e.add_resource_patch(1, 1, 2, 2, "iron-ore", 10)
    assert e.place_entity("generator", 0, 5)
    assert e.place_entity("pole", 2, 4)
    assert e.place_entity("miner", 1, 1)
    assert e.place_entity("inserter", 3, 1, "E", tier=2)
    assert e.place_entity("belt", 4, 1, "E", tier=2)
    assert e.place_entity("belt", 5, 1, "E", tier=1)
    assert e.place_entity("chest", 6, 1)
    assert e.drop_item_on_belt(4, 1, "iron-ore", LaneSide.LEFT)
    e.tick(35)
    return e.to_dict()


BASE_SAVE_DICT = _make_base_save_dict()
BASE_SAVE_BYTES = json.dumps(BASE_SAVE_DICT, sort_keys=True, separators=(",", ":")).encode(
    "utf-8"
)


@settings(max_examples=40, deadline=None)
@given(
    grid_belts=st.lists(
        st.lists(
            st.one_of(
                st.none(),
                st.tuples(st.sampled_from(DIRS), st.sampled_from((1, 2, 3))),
            ),
            min_size=5,
            max_size=5,
        ),
        min_size=5,
        max_size=5,
    ),
    drops=st.lists(
        st.tuples(
            st.integers(0, 4),
            st.integers(0, 4),
            st.sampled_from(LANES),
            st.sampled_from(ITEMS),
        ),
        max_size=25,
    ),
    ticks=st.integers(10, 50),
)
def test_random_belt_layouts_keep_invariants_and_items(grid_belts, drops, ticks):
    e = FactoryEngine(5, 5)
    for y in range(5):
        for x in range(5):
            spec = grid_belts[y][x]
            if spec is not None:
                direction, tier = spec
                assert e.place_entity("belt", x, y, direction, tier=tier)

    dropped = 0
    for x, y, lane, item in drops:
        if e.drop_item_on_belt(x, y, item, lane):
            dropped += 1

    for _ in range(ticks):
        prev_pos = {
            item.uid: (item.tile_x, item.tile_y, item.pos)
            for item in e.get_belt_items()
        }
        e.tick(1)
        e.validate_state()

        curr_items = e.get_belt_items()
        assert len(curr_items) == dropped

        for cur in curr_items:
            px, py, ppos = prev_pos[cur.uid]
            prev_belt = e._world.get_belt_at(px, py)
            assert prev_belt is not None
            if (cur.tile_x, cur.tile_y) == (px, py):
                step = cur.pos - ppos
                assert 0 <= step <= prev_belt.speed
            elif isinstance(prev_belt.link, SideLoadLink):
                assert cur.pos == DROP_POS
            else:
                step = cur.pos + TILE_LEN - ppos
                assert 0 <= step <= prev_belt.speed


@settings(max_examples=30, deadline=None)
@given(
    specs=st.lists(
        st.tuples(
            st.sampled_from(("belt", "chest", "pole", "inserter")),
            st.integers(0, 7),
            st.integers(0, 7),
            st.sampled_from(DIRS),
            st.sampled_from((1, 2, 3)),
        ).filter(
            lambda s: not (s[1] < 2 and s[2] < 2)
            and (s[1], s[2]) not in {(2, 0), (7, 7)}
        ),
        min_size=4,
        max_size=20,
        unique_by=lambda s: (s[1], s[2]),
    ),
    perm_seed=st.randoms(use_true_random=False),
    split_tick=st.integers(1, 30),
)
def test_build_order_and_midrun_save_load_determinism(specs, perm_seed, split_tick):
    # Include generator and two distant poles inside the shuffled build list so
    # both powered inserters and multi-network IDs depend on build order if broken.
    full_specs = [
        ("generator", 0, 0, "E", 1),
        ("pole", 2, 0, "E", 1),
        ("pole", 7, 7, "E", 1),
        *specs,
    ]
    shuffled = list(full_specs)
    perm_seed.shuffle(shuffled)

    e1 = FactoryEngine(8, 8)
    e2 = FactoryEngine(8, 8)

    for etype, x, y, d, tier in full_specs:
        direction = d if etype in ("belt", "inserter") else None
        ent_tier = tier if etype in ("belt", "inserter") else 1
        assert e1.place_entity(etype, x, y, direction, tier=ent_tier)

    for etype, x, y, d, tier in shuffled:
        direction = d if etype in ("belt", "inserter") else None
        ent_tier = tier if etype in ("belt", "inserter") else 1
        assert e2.place_entity(etype, x, y, direction, tier=ent_tier)

    for etype, x, y, _, _ in sorted(full_specs, key=lambda s: (s[1], s[2])):
        if etype == "chest":
            e1.insert_into_chest(x, y, "iron-ore", 2)
            e2.insert_into_chest(x, y, "iron-ore", 2)
        elif etype == "belt":
            e1.drop_item_on_belt(x, y, "iron-ore", LaneSide.LEFT)
            e2.drop_item_on_belt(x, y, "iron-ore", LaneSide.LEFT)

    assert e1.to_json() == e2.to_json()
    assert e1.snapshot() == e2.snapshot()

    e1.tick(split_tick)
    e2.tick(split_tick)
    assert e1.to_json() == e2.to_json()
    assert e1.snapshot() == e2.snapshot()

    e3 = FactoryEngine.from_json(e1.to_json())
    assert e3.snapshot() == e1.snapshot()
    e1.tick(30)
    e2.tick(30)
    e3.tick(30)

    assert e1.to_json() == e2.to_json() == e3.to_json()
    assert e1.snapshot() == e2.snapshot() == e3.snapshot()
    e3.validate_state()


@settings(max_examples=25, deadline=None)
@given(
    ore_per_tile=st.integers(3, 15),
    extra_miners=st.integers(0, 10),
    second_recipe=st.sampled_from(RECIPES_OPT),
    chunks=st.lists(st.integers(85, 130), min_size=6, max_size=8),
)
def test_iron_mass_conservation_and_tick_chunking(
    ore_per_tile, extra_miners, second_recipe, chunks
):
    def build() -> FactoryEngine:
        eng = FactoryEngine(24, 12)
        eng.add_resource_patch(1, 2, 2, 2, "iron-ore", ore_per_tile)

        assert eng.place_entity("generator", 0, 7)
        assert eng.place_entity("pole", 2, 5)
        assert eng.place_entity("pole", 2, 0)
        assert eng.place_entity("pole", 7, 0)
        assert eng.place_entity("pole", 12, 0)

        assert eng.place_entity("miner", 1, 2)
        assert eng.place_entity("inserter", 3, 2, "E")
        assert eng.place_entity("belt", 4, 2, "E")
        assert eng.place_entity("inserter", 5, 2, "E")
        assert eng.place_entity("assembler", 6, 2)
        assert eng.set_recipe(6, 2, "iron-plate")
        assert eng.place_entity("inserter", 9, 2, "E")
        assert eng.place_entity("assembler", 10, 2)
        assert eng.set_recipe(10, 2, second_recipe)
        assert eng.place_entity("inserter", 13, 2, "E")
        assert eng.place_entity("chest", 14, 2)

        # Poles at y=7 cover y=5..9; extra miners at y=8..9 push demand up to 1192 kW > 900 kW.
        if extra_miners > 0:
            for px in (3, 8, 13, 18):
                assert eng.place_entity("pole", px, 7)
            for i in range(extra_miners):
                assert eng.place_entity("miner", 2 + i * 2, 8)

        return eng

    e_chunked = build()
    e_single = build()
    initial_mass = _total_iron_mass(e_chunked)
    assert initial_mass == ore_per_tile * 4

    miner_view = e_chunked.get_entity_at(1, 2)
    assert miner_view is not None
    if miner_view.satisfaction < 1000:
        event("partial_satisfaction")

    for step in chunks:
        e_chunked.tick(step)
        e_chunked.validate_state()
        assert _total_iron_mass(e_chunked) == initial_mass

    if e_chunked.count_all_items().get("gear", 0) > 0:
        event("gear_produced")

    e_single.tick(sum(chunks))
    assert e_chunked.to_json() == e_single.to_json()
    assert e_chunked.snapshot() == e_single.snapshot()


@settings(max_examples=60, deadline=None)
@given(raw=st.one_of(st.text(max_size=200), JSON_VALUES.map(json.dumps)))
def test_from_json_fuzz_only_raises_persistence_error(raw: str):
    try:
        engine = FactoryEngine.from_json(raw)
    except PersistenceError:
        return
    engine.validate_state()


@settings(max_examples=60, deadline=None)
@given(
    mode=st.sampled_from(("flip", "truncate", "bad_utf8", "digits", "nest")),
    pos=st.integers(0, len(BASE_SAVE_BYTES) - 1),
    byte_val=st.integers(0, 255),
)
def test_load_corrupted_bytes_fuzz_only_raises_persistence_error(
    tmp_path_factory, mode: str, pos: int, byte_val: int
):
    buf = bytearray(BASE_SAVE_BYTES)
    if mode == "flip":
        buf[pos] ^= max(1, byte_val)
    elif mode == "truncate":
        del buf[pos:]
    elif mode == "bad_utf8":
        buf[pos : pos + 1] = b"\xff\xfe"
    elif mode == "digits":
        buf[pos:pos] = b"9" * 4500
    else:
        buf = bytearray(b"[" * 1500 + b"]" * 1500)

    save_file: Path = tmp_path_factory.mktemp("fuzz") / "damaged.json"
    save_file.write_bytes(bytes(buf))
    try:
        engine = FactoryEngine.load(save_file)
    except PersistenceError:
        return
    engine.validate_state()
    engine.tick(3)
    engine.validate_state()


@settings(max_examples=60, deadline=None)
@given(
    target=st.sampled_from(("root", "entity", "deposit", "lane_item")),
    action=st.sampled_from(("delete", "overwrite")),
    key_index=st.integers(0, 10),
    new_val=JSON_VALUES,
)
def test_mutated_save_dict_only_raises_persistence_error(
    target: str, action: str, key_index: int, new_val: Any
):
    payload = copy.deepcopy(BASE_SAVE_DICT)
    container: dict[str, Any]
    if target == "root":
        container = payload
    elif target == "entity":
        container = payload["entities"][key_index % len(payload["entities"])]
    elif target == "deposit":
        container = payload["deposits"][key_index % len(payload["deposits"])]
    else:
        belt_ent = next(
            ent
            for ent in payload["entities"]
            if ent["type"] == "belt" and (ent["lanes"]["left"] or ent["lanes"]["right"])
        )
        lane_items = belt_ent["lanes"]["left"] or belt_ent["lanes"]["right"]
        container = lane_items[0]

    keys = sorted(container.keys())
    key = keys[key_index % len(keys)]
    if action == "delete":
        del container[key]
    else:
        container[key] = new_val

    try:
        engine = FactoryEngine.from_dict(payload)
    except PersistenceError:
        return
    engine.validate_state()
    engine.tick(5)
    engine.validate_state()


@settings(max_examples=30, deadline=None)
@given(
    commands=st.lists(
        st.one_of(
            st.tuples(
                st.just("place"),
                st.sampled_from(("belt", "inserter", "chest", "pole", "miner", "assembler", "generator")),
                st.integers(0, 5),
                st.integers(0, 5),
                st.sampled_from(DIRS),
                st.sampled_from((1, 2, 3)),
            ),
            st.tuples(st.just("remove"), st.integers(0, 5), st.integers(0, 5)),
            st.tuples(
                st.just("drop"),
                st.integers(0, 5),
                st.integers(0, 5),
                st.sampled_from(ITEMS),
                st.sampled_from(LANES),
            ),
            st.tuples(
                st.just("insert"),
                st.integers(0, 5),
                st.integers(0, 5),
                st.sampled_from(ITEMS),
                st.integers(1, 5),
            ),
            st.tuples(
                st.just("recipe"),
                st.integers(0, 5),
                st.integers(0, 5),
                st.sampled_from(RECIPES_OPT),
            ),
            st.tuples(st.just("tick"), st.integers(1, 12)),
        ),
        min_size=10,
        max_size=35,
    )
)
def test_random_command_sequence_preserves_invariants_and_roundtrip(commands):
    e = FactoryEngine(6, 6)
    e.add_resource_patch(0, 0, 3, 3, "iron-ore", 20)

    for cmd in commands:
        op = cmd[0]
        if op == "place":
            _, etype, x, y, direction, tier = cmd
            d = direction if etype in ("belt", "inserter") else None
            t = tier if etype in ("belt", "inserter") else 1
            e.place_entity(etype, x, y, d, tier=t)
        elif op == "remove":
            _, x, y = cmd
            e.remove_entity(x, y)
        elif op == "drop":
            _, x, y, item, lane = cmd
            e.drop_item_on_belt(x, y, item, lane)
        elif op == "insert":
            _, x, y, item, count = cmd
            e.insert_into_chest(x, y, item, count)
        elif op == "recipe":
            _, x, y, recipe_id = cmd
            e.set_recipe(x, y, recipe_id)
        else:
            _, steps = cmd
            e.tick(steps)
        e.validate_state()

    restored = FactoryEngine.from_json(e.to_json())
    assert restored.to_json() == e.to_json()
    assert restored.snapshot() == e.snapshot()
    e.tick(10)
    restored.tick(10)
    assert restored.to_json() == e.to_json()
    assert restored.snapshot() == e.snapshot()
    restored.validate_state()