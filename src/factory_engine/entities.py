from collections.abc import Callable, Sequence
from dataclasses import dataclass

from factory_engine.buffers import ItemBuffer
from factory_engine.constants import (
    ASSEMBLER_INPUT_LIMIT_PER_ITEM,
    ASSEMBLER_OUTPUT_TOTAL_LIMIT,
    CHEST_ITEM_LIMIT,
    DROP_POS,
    ITEM_SPACING,
    MAX_POS,
    MINER_OUTPUT_TOTAL_LIMIT,
    POLE_SUPPLY_RADIUS,
    POLE_WIRE_REACH,
    Direction,
    EntityType,
    InserterState,
    LaneSide,
    Recipe,
    UndergroundMode,
    get_belt_speed,
    get_entity_size,
    get_inserter_swing_ticks,
    get_power_consumption_kw,
    get_power_production_kw,
    get_recipe,
    needs_direction,
    parse_direction,
    parse_entity_type,
    parse_lane_side,
    parse_underground_mode,
    require_strict_int,
    supports_tier,
    validate_item_name,
    validate_tier,
)
from factory_engine.inserters import HeldItem, IdleState, InserterFSMState


@dataclass
class Deposit:
    """Single-cell ore deposit on the world grid."""

    x: int
    y: int
    item_type: str
    amount: int

    def __post_init__(self) -> None:
        require_strict_int(self.x, "deposit.x")
        require_strict_int(self.y, "deposit.y")
        validate_item_name(self.item_type)
        amount = require_strict_int(self.amount, "deposit.amount")
        if amount <= 0:
            raise ValueError(f"Deposit amount must be positive: {amount}")

    def is_depleted(self) -> bool:
        return self.amount == 0

    def extract_one(self) -> bool:
        if self.amount <= 0:
            return False
        self.amount -= 1
        return True


@dataclass(frozen=True, slots=True)
class BeltItem:
    """Immutable item located at an integer offset along a belt lane."""

    uid: int
    item_type: str
    pos: int

    def __post_init__(self) -> None:
        uid = require_strict_int(self.uid, "item.uid")
        if uid <= 0:
            raise ValueError(f"Item uid must be positive: {uid}")
        validate_item_name(self.item_type)
        pos = require_strict_int(self.pos, "item.pos")
        if pos < 0 or pos > MAX_POS:
            raise ValueError(f"Item pos out of range 0..{MAX_POS}: {pos}")

    def _with_pos(self, new_pos: int) -> "BeltItem":
        if new_pos < 0 or new_pos > MAX_POS:
            raise ValueError(f"Item pos out of range 0..{MAX_POS}: {new_pos}")
        clone = object.__new__(BeltItem)
        object.__setattr__(clone, "uid", self.uid)
        object.__setattr__(clone, "item_type", self.item_type)
        object.__setattr__(clone, "pos", new_pos)
        return clone


def _validate_sorted_lane_items(items: Sequence[BeltItem]) -> None:
    for i in range(1, len(items)):
        prev_item = items[i - 1]
        cur_item = items[i]
        if prev_item.pos < cur_item.pos:
            raise ValueError("Lane items are not sorted descending by pos")
        if prev_item.pos - cur_item.pos < ITEM_SPACING:
            raise ValueError(
                f"Lane spacing violated: {prev_item.pos} and {cur_item.pos}"
            )


class Lane:
    """Encapsulated belt lane that keeps descending pos order and spacing >= ITEM_SPACING."""

    def __init__(self, items: Sequence[BeltItem] | None = None) -> None:
        self._items: list[BeltItem] = []
        if items is not None:
            sorted_items = sorted(items, key=lambda it: it.pos, reverse=True)
            _validate_sorted_lane_items(sorted_items)
            self._items = sorted_items

    @property
    def items(self) -> tuple[BeltItem, ...]:
        return tuple(self._items)

    def count(self) -> int:
        return len(self._items)

    def front_item(self) -> BeltItem | None:
        return self._items[0] if self._items else None

    def back_item(self) -> BeltItem | None:
        return self._items[-1] if self._items else None

    def can_insert_at(self, pos: int) -> bool:
        pos_val = require_strict_int(pos, "pos")
        if pos_val < 0 or pos_val > MAX_POS:
            return False
        return all(abs(existing.pos - pos_val) >= ITEM_SPACING for existing in self._items)

    def insert_item(self, item: BeltItem) -> bool:
        if not self.can_insert_at(item.pos):
            return False
        updated = [*self._items, item]
        updated.sort(key=lambda it: it.pos, reverse=True)
        self._items = updated
        return True

    def replace_items(self, items: Sequence[BeltItem]) -> None:
        new_items = list(items)
        if len(new_items) > 1:
            _validate_sorted_lane_items(new_items)
        self._items = new_items

    def take_front_item(self) -> BeltItem | None:
        if not self._items:
            return None
        return self._items.pop(0)

    def validate_invariants(self) -> None:
        _validate_sorted_lane_items(self._items)


@dataclass(frozen=True, slots=True)
class DeadEndLink:
    pass


@dataclass(frozen=True, slots=True)
class StraightLink:
    target: "ConveyorTile"


@dataclass(frozen=True, slots=True)
class SideLoadLink:
    target: "ConveyorTile"
    target_side: LaneSide


@dataclass(frozen=True, slots=True)
class UndergroundLink:
    target: "UndergroundBelt"


@dataclass(frozen=True, slots=True)
class SplitterInputLink:
    target: "Splitter"
    side: LaneSide


BeltLink = (
    DeadEndLink
    | StraightLink
    | SideLoadLink
    | UndergroundLink
    | SplitterInputLink
)


class Entity:
    """Base class for all grid-aligned factory entities."""

    def __init__(
        self,
        entity_type: EntityType,
        x: int,
        y: int,
        direction: Direction | None = None,
        *,
        tier: int = 1,
    ) -> None:
        self.entity_type: EntityType = entity_type
        self.x: int = require_strict_int(x, "x")
        self.y: int = require_strict_int(y, "y")
        self.tier: int = validate_tier(tier)
        width, height = get_entity_size(entity_type, direction)
        self.width: int = width
        self.height: int = height
        self.network_id: int | None = None

    @property
    def direction(self) -> Direction | None:
        return None

    def occupied_cells(self) -> list[tuple[int, int]]:
        return [
            (self.x + dx, self.y + dy)
            for dy in range(self.height)
            for dx in range(self.width)
        ]

    def power_consumption_kw(self) -> int:
        return get_power_consumption_kw(self.entity_type, self.tier)

    def power_production_kw(self) -> int:
        return get_power_production_kw(self.entity_type)

    def sort_key(self) -> tuple[int, int]:
        return (self.x, self.y)


class DirectionalEntity(Entity):
    def __init__(
        self,
        entity_type: EntityType,
        x: int,
        y: int,
        direction: Direction,
        *,
        tier: int = 1,
    ) -> None:
        super().__init__(entity_type, x, y, direction, tier=tier)
        self._direction: Direction = direction

    @property
    def direction(self) -> Direction:
        return self._direction


class ConveyorTile(DirectionalEntity):
    """Shared 1x1 two-lane conveyor tile for belts and underground belts."""

    def __init__(
        self,
        entity_type: EntityType,
        x: int,
        y: int,
        direction: Direction,
        *,
        tier: int = 1,
    ) -> None:
        super().__init__(entity_type, x, y, direction, tier=tier)
        self.lanes: tuple[Lane, Lane] = (Lane(), Lane())
        self.link: BeltLink = DeadEndLink()

    @property
    def speed(self) -> int:
        return get_belt_speed(self.tier)

    def get_lane(self, lane_side: LaneSide) -> Lane:
        side = parse_lane_side(lane_side)
        return self.lanes[side.index]

    def next_cell(self) -> tuple[int, int]:
        dx, dy = self.direction.delta()
        return (self.x + dx, self.y + dy)

    def can_drop_item(
        self, lane_side: LaneSide = LaneSide.RIGHT, pos: int = DROP_POS
    ) -> bool:
        return self.get_lane(lane_side).can_insert_at(pos)

    def try_drop_item(
        self,
        uid: int,
        item_type: str,
        lane_side: LaneSide = LaneSide.RIGHT,
        pos: int = DROP_POS,
    ) -> bool:
        validated_name = validate_item_name(item_type)
        lane = self.get_lane(lane_side)
        if not lane.can_insert_at(pos):
            return False
        return lane.insert_item(BeltItem(uid=uid, item_type=validated_name, pos=pos))

    def try_take_item(
        self, predicate: Callable[[str], bool] | None = None
    ) -> BeltItem | None:
        for lane in self.lanes:
            front = lane.front_item()
            if front is not None and (predicate is None or predicate(front.item_type)):
                return lane.take_front_item()
        return None


class Belt(ConveyorTile):
    def __init__(
        self, x: int, y: int, direction: Direction, *, tier: int = 1
    ) -> None:
        super().__init__(EntityType.BELT, x, y, direction, tier=tier)


class UndergroundBelt(ConveyorTile):
    def __init__(
        self,
        x: int,
        y: int,
        direction: Direction,
        mode: UndergroundMode,
        *,
        tier: int = 1,
    ) -> None:
        super().__init__(EntityType.UNDERGROUND_BELT, x, y, direction, tier=tier)
        self._mode: UndergroundMode = parse_underground_mode(mode)

    @property
    def mode(self) -> UndergroundMode:
        return self._mode


class Splitter(DirectionalEntity):
    """2x1 (N/S) or 1x2 (E/W) conveyor splitter with optional priorities and item filter."""

    def __init__(
        self, x: int, y: int, direction: Direction, *, tier: int = 1
    ) -> None:
        super().__init__(EntityType.SPLITTER, x, y, direction, tier=tier)
        lx, ly = direction.turn_left().delta()
        left_cell = (self.x + (1 if lx > 0 else 0), self.y + (1 if ly > 0 else 0))
        right_cell = (self.x + (1 if lx < 0 else 0), self.y + (1 if ly < 0 else 0))
        self._side_cells: tuple[tuple[int, int], tuple[int, int]] = (
            left_cell,
            right_cell,
        )
        self.sides: tuple[tuple[Lane, Lane], tuple[Lane, Lane]] = (
            (Lane(), Lane()),
            (Lane(), Lane()),
        )
        self.output_links: tuple[BeltLink, BeltLink] = (DeadEndLink(), DeadEndLink())
        self.priority_input: LaneSide | None = None
        self.priority_output: LaneSide | None = None
        self.filter_item: str | None = None
        self.next_input_side: LaneSide = LaneSide.LEFT
        self.next_output_side: LaneSide = LaneSide.LEFT

    @property
    def speed(self) -> int:
        return get_belt_speed(self.tier)

    def side_cell(self, side: LaneSide) -> tuple[int, int]:
        return self._side_cells[parse_lane_side(side).index]

    def side_at_cell(self, x: int, y: int) -> LaneSide | None:
        coord = (x, y)
        if coord == self._side_cells[0]:
            return LaneSide.LEFT
        if coord == self._side_cells[1]:
            return LaneSide.RIGHT
        return None

    def output_cell(self, side: LaneSide) -> tuple[int, int]:
        cx, cy = self.side_cell(side)
        dx, dy = self.direction.delta()
        return (cx + dx, cy + dy)

    def get_side_lanes(self, side: LaneSide) -> tuple[Lane, Lane]:
        return self.sides[parse_lane_side(side).index]

    def get_lane(self, side: LaneSide, lane_side: LaneSide) -> Lane:
        return self.sides[parse_lane_side(side).index][parse_lane_side(lane_side).index]

    def configure(
        self,
        *,
        priority_input: LaneSide | None = None,
        priority_output: LaneSide | None = None,
        filter_item: str | None = None,
    ) -> None:
        parsed_in = (
            parse_lane_side(priority_input) if priority_input is not None else None
        )
        parsed_out = (
            parse_lane_side(priority_output) if priority_output is not None else None
        )
        parsed_filter = (
            validate_item_name(filter_item) if filter_item is not None else None
        )
        if parsed_filter is not None and parsed_out is None:
            raise ValueError("Splitter filter_item requires priority_output to be set")

        self.priority_input = parsed_in
        self.priority_output = parsed_out
        self.filter_item = parsed_filter

    def can_drop_item(
        self,
        side: LaneSide,
        lane_side: LaneSide = LaneSide.RIGHT,
        pos: int = DROP_POS,
    ) -> bool:
        return self.get_lane(side, lane_side).can_insert_at(pos)

    def try_drop_item(
        self,
        side: LaneSide,
        uid: int,
        item_type: str,
        lane_side: LaneSide = LaneSide.RIGHT,
        pos: int = DROP_POS,
    ) -> bool:
        validated_name = validate_item_name(item_type)
        lane = self.get_lane(side, lane_side)
        if not lane.can_insert_at(pos):
            return False
        return lane.insert_item(BeltItem(uid=uid, item_type=validated_name, pos=pos))

    def try_take_item(
        self,
        side: LaneSide,
        predicate: Callable[[str], bool] | None = None,
    ) -> BeltItem | None:
        for lane in self.get_side_lanes(side):
            front = lane.front_item()
            if front is not None and (predicate is None or predicate(front.item_type)):
                return lane.take_front_item()
        return None


class Inserter(DirectionalEntity):
    def __init__(
        self, x: int, y: int, direction: Direction, *, tier: int = 1
    ) -> None:
        super().__init__(EntityType.INSERTER, x, y, direction, tier=tier)
        self.fsm_state: InserterFSMState = IdleState()

    @property
    def swing_ticks(self) -> int:
        return get_inserter_swing_ticks(self.tier)

    @property
    def state(self) -> InserterState:
        return self.fsm_state.label

    @property
    def held(self) -> HeldItem | None:
        return self.fsm_state.held

    @property
    def progress(self) -> int:
        return self.fsm_state.progress

    def pickup_cell(self) -> tuple[int, int]:
        dx, dy = self.direction.opposite().delta()
        return (self.x + dx, self.y + dy)

    def drop_cell(self) -> tuple[int, int]:
        dx, dy = self.direction.delta()
        return (self.x + dx, self.y + dy)


class Miner(Entity):
    def __init__(self, x: int, y: int) -> None:
        super().__init__(EntityType.MINER, x, y)
        self.output_buffer: ItemBuffer = ItemBuffer(max_total=MINER_OUTPUT_TOTAL_LIMIT)
        self.progress: int = 0

    def can_produce(self) -> bool:
        return self.output_buffer.total() < MINER_OUTPUT_TOTAL_LIMIT

    def add_output(self, item_type: str, count: int = 1) -> bool:
        return self.output_buffer.add(item_type, count)

    def take_output(
        self, predicate: Callable[[str], bool] | None = None
    ) -> str | None:
        return self.output_buffer.take_matching(predicate)


class Assembler(Entity):
    def __init__(self, x: int, y: int) -> None:
        super().__init__(EntityType.ASSEMBLER, x, y)
        self.recipe_id: str | None = None
        self.input_buffer: ItemBuffer = ItemBuffer(
            max_per_item=ASSEMBLER_INPUT_LIMIT_PER_ITEM
        )
        self.output_buffer: ItemBuffer = ItemBuffer(
            max_total=ASSEMBLER_OUTPUT_TOTAL_LIMIT
        )
        self.progress: int = 0

    def set_recipe(self, recipe_id: str | None) -> None:
        if recipe_id is None:
            self.recipe_id = None
            self.progress = 0
            return
        get_recipe(recipe_id)
        if self.recipe_id != recipe_id:
            self.recipe_id = recipe_id
            self.progress = 0

    def get_current_recipe(self) -> Recipe | None:
        if self.recipe_id is None:
            return None
        return get_recipe(self.recipe_id)

    def can_accept_input(self, item_type: str, count: int = 1) -> bool:
        recipe = self.get_current_recipe()
        if recipe is None or item_type not in recipe.ingredients:
            return False
        return self.input_buffer.can_add(item_type, count)

    def add_input(self, item_type: str, count: int = 1) -> bool:
        validated_name = validate_item_name(item_type)
        amount = require_strict_int(count, "count")
        if amount <= 0:
            raise ValueError(f"Count must be positive, got {amount}")
        if not self.can_accept_input(validated_name, amount):
            return False
        return self.input_buffer.add(validated_name, amount)

    def can_craft(self) -> bool:
        recipe = self.get_current_recipe()
        if recipe is None:
            return False
        if not self.input_buffer.has_all(recipe.ingredients):
            return False
        produced_count = sum(recipe.results.values())
        return self.output_buffer.total() + produced_count <= ASSEMBLER_OUTPUT_TOTAL_LIMIT

    def finish_craft_cycle(self) -> Recipe:
        recipe = self.get_current_recipe()
        if recipe is None:
            raise ValueError("Cannot finish craft cycle without an active recipe")
        self.input_buffer.consume_many(recipe.ingredients)
        for item_type, produced in recipe.results.items():
            if not self.output_buffer.add(item_type, produced):
                raise ValueError("Assembler output buffer limit exceeded during craft")
        return recipe

    def take_output(
        self, predicate: Callable[[str], bool] | None = None
    ) -> str | None:
        return self.output_buffer.take_matching(predicate)


class Chest(Entity):
    def __init__(self, x: int, y: int) -> None:
        super().__init__(EntityType.CHEST, x, y)
        self.inventory: ItemBuffer = ItemBuffer(max_total=CHEST_ITEM_LIMIT)

    def total_items(self) -> int:
        return self.inventory.total()

    def can_add_item(self, item_type: str = "", count: int = 1) -> bool:
        amount = require_strict_int(count, "count")
        if amount <= 0:
            return False
        return self.inventory.can_add(item_type, amount)

    def add_item(self, item_type: str, count: int = 1) -> bool:
        return self.inventory.add(item_type, count)

    def take_item(
        self, predicate: Callable[[str], bool] | None = None
    ) -> str | None:
        return self.inventory.take_matching(predicate)


class Pole(Entity):
    def __init__(self, x: int, y: int) -> None:
        super().__init__(EntityType.POLE, x, y)
        self.wire_reach: int = POLE_WIRE_REACH
        self.supply_radius: int = POLE_SUPPLY_RADIUS

    def in_wire_reach(self, other: "Pole") -> bool:
        dx = self.x - other.x
        dy = self.y - other.y
        return dx * dx + dy * dy <= self.wire_reach * self.wire_reach

    def covers_point(self, cx: int, cy: int) -> bool:
        return (
            abs(cx - self.x) <= self.supply_radius
            and abs(cy - self.y) <= self.supply_radius
        )

    def covers_entity(self, entity: Entity) -> bool:
        return any(self.covers_point(cx, cy) for cx, cy in entity.occupied_cells())


class Generator(Entity):
    def __init__(self, x: int, y: int) -> None:
        super().__init__(EntityType.GENERATOR, x, y)


def create_entity(
    entity_type: str | EntityType,
    x: int,
    y: int,
    direction: str | Direction | None = None,
    *,
    tier: int = 1,
    underground_mode: str | UndergroundMode | None = None,
) -> Entity:
    et = parse_entity_type(entity_type)
    validated_tier = validate_tier(tier)
    if validated_tier != 1 and not supports_tier(et):
        raise ValueError(f"Entity type {et.value!r} does not support speed tiers")

    parsed_dir = parse_direction(direction)
    if needs_direction(et):
        if parsed_dir is None:
            raise ValueError(f"Entity type {et.value!r} requires a direction")
    elif parsed_dir is not None:
        raise ValueError(f"Entity type {et.value!r} does not take a direction")

    if et is EntityType.UNDERGROUND_BELT:
        if underground_mode is None:
            raise ValueError("Underground belt requires underground_mode ('entrance' or 'exit')")
        assert parsed_dir is not None
        return UndergroundBelt(
            x,
            y,
            parsed_dir,
            parse_underground_mode(underground_mode),
            tier=validated_tier,
        )

    if underground_mode is not None:
        raise ValueError(f"Entity type {et.value!r} does not take underground_mode")

    if et is EntityType.BELT:
        assert parsed_dir is not None
        return Belt(x, y, parsed_dir, tier=validated_tier)
    if et is EntityType.SPLITTER:
        assert parsed_dir is not None
        return Splitter(x, y, parsed_dir, tier=validated_tier)
    if et is EntityType.INSERTER:
        assert parsed_dir is not None
        return Inserter(x, y, parsed_dir, tier=validated_tier)
    if et is EntityType.MINER:
        return Miner(x, y)
    if et is EntityType.ASSEMBLER:
        return Assembler(x, y)
    if et is EntityType.CHEST:
        return Chest(x, y)
    if et is EntityType.POLE:
        return Pole(x, y)
    return Generator(x, y)  