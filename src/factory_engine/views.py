from dataclasses import dataclass

from factory_engine.belts import BeltSystem
from factory_engine.constants import (
    MAX_POS,
    TILE_LEN,
    Direction,
    EntityType,
    InserterState,
    LaneSide,
    Rect,
    UndergroundMode,
    parse_lane_side,
    parse_rect,
    require_strict_int,
)
from factory_engine.entities import (
    Assembler,
    BeltItem,
    Chest,
    Deposit,
    Entity,
    Inserter,
    Miner,
    Splitter,
    UndergroundBelt,
)
from factory_engine.power import PowerNetwork, PowerSystem
from factory_engine.world import World


LANE_OFFSET = 0.25
_INV_TILE_LEN = 1.0 / TILE_LEN

_DIR_VECTORS: dict[Direction, tuple[int, int, int, int]] = {
    d: (*d.delta(), *d.turn_left().delta()) for d in Direction
}
_SIMPLE_ENTITY_TYPES = frozenset(
    (EntityType.BELT, EntityType.POLE, EntityType.GENERATOR)
)


def _belt_item_world_coords_fast(
    tile_x: int,
    tile_y: int,
    direction: Direction,
    lane_side: LaneSide,
    pos: int,
) -> tuple[float, float]:
    dx, dy, lx, ly = _DIR_VECTORS[direction]
    along = pos * _INV_TILE_LEN - 0.5
    perp = LANE_OFFSET if lane_side is LaneSide.LEFT else -LANE_OFFSET
    return (
        tile_x + 0.5 + dx * along + lx * perp,
        tile_y + 0.5 + dy * along + ly * perp,
    )


def belt_item_world_coords(
    tile_x: int,
    tile_y: int,
    direction: Direction,
    lane_side: LaneSide,
    pos: int,
) -> tuple[float, float]:
    """Map integer belt coordinates to continuous world (x, y) for UI rendering."""
    tx = require_strict_int(tile_x, "tile_x")
    ty = require_strict_int(tile_y, "tile_y")
    side = parse_lane_side(lane_side)
    pos_val = require_strict_int(pos, "pos")
    if pos_val < 0 or pos_val > MAX_POS:
        raise ValueError(f"Item pos out of range 0..{MAX_POS}: {pos_val}")
    return _belt_item_world_coords_fast(tx, ty, direction, side, pos_val)


@dataclass(frozen=True, slots=True)
class EntityView:
    """Read-only entity projection."""

    entity_type: EntityType
    x: int
    y: int
    width: int
    height: int
    tier: int = 1
    direction: Direction | None = None
    network_id: int | None = None
    satisfaction: int = 0
    progress: int = 0
    recipe_id: str | None = None
    state: InserterState | None = None
    held_item: str | None = None
    input_buffer: tuple[tuple[str, int], ...] = ()
    output_buffer: tuple[tuple[str, int], ...] = ()
    inventory: tuple[tuple[str, int], ...] = ()
    underground_mode: UndergroundMode | None = None
    priority_input: LaneSide | None = None
    priority_output: LaneSide | None = None
    filter_item: str | None = None

    def input_dict(self) -> dict[str, int]:
        return dict(self.input_buffer)

    def output_dict(self) -> dict[str, int]:
        return dict(self.output_buffer)

    def inventory_dict(self) -> dict[str, int]:
        return dict(self.inventory)


@dataclass(frozen=True, slots=True)
class BeltItemView:
    """Read-only snapshot of one item on a conveyor lane with interpolated world coordinates."""

    uid: int
    item_type: str
    tile_x: int
    tile_y: int
    lane: LaneSide
    pos: int
    world_x: float
    world_y: float


@dataclass(frozen=True, slots=True)
class DepositView:
    """Read-only view of an active single-cell ore deposit."""

    x: int
    y: int
    item_type: str
    amount: int


@dataclass(frozen=True, slots=True)
class PowerNetworkView:
    """Read-only summary of one connected power network; all coordinate tuples are sorted."""

    network_id: int
    pole_coords: tuple[tuple[int, int], ...]
    generator_coords: tuple[tuple[int, int], ...]
    consumer_coords: tuple[tuple[int, int], ...]
    production_kw: int
    consumption_kw: int
    satisfaction: int


@dataclass(frozen=True, slots=True)
class WorldSnapshot:
    """Immutable, comparable snapshot of the world state and derived topology."""

    tick: int
    width: int
    height: int
    entities: tuple[EntityView, ...]
    belt_items: tuple[BeltItemView, ...]
    deposits: tuple[DepositView, ...]
    power_networks: tuple[PowerNetworkView, ...]
    wire_edges: tuple[tuple[tuple[int, int], tuple[int, int]], ...]


def build_entity_view(
    entity: Entity,
    power_system: PowerSystem,
) -> EntityView:
    net_id = entity.network_id
    if net_id is not None:
        network = power_system.networks.get(net_id)
        satisfaction = network.satisfaction if network is not None else 0
    else:
        satisfaction = 0

    et = entity.entity_type
    if et in _SIMPLE_ENTITY_TYPES:
        return EntityView(
            et,
            entity.x,
            entity.y,
            entity.width,
            entity.height,
            entity.tier,
            entity.direction,
            net_id,
            satisfaction,
        )

    if isinstance(entity, UndergroundBelt):
        return EntityView(
            entity_type=et,
            x=entity.x,
            y=entity.y,
            width=entity.width,
            height=entity.height,
            tier=entity.tier,
            direction=entity.direction,
            network_id=net_id,
            satisfaction=satisfaction,
            underground_mode=entity.mode,
        )

    if isinstance(entity, Splitter):
        return EntityView(
            entity_type=et,
            x=entity.x,
            y=entity.y,
            width=entity.width,
            height=entity.height,
            tier=entity.tier,
            direction=entity.direction,
            network_id=net_id,
            satisfaction=satisfaction,
            priority_input=entity.priority_input,
            priority_output=entity.priority_output,
            filter_item=entity.filter_item,
        )

    if isinstance(entity, Inserter):
        held = entity.held
        return EntityView(
            et,
            entity.x,
            entity.y,
            entity.width,
            entity.height,
            entity.tier,
            entity.direction,
            net_id,
            satisfaction,
            entity.progress,
            None,
            entity.state,
            held.item_type if held is not None else None,
        )

    if isinstance(entity, Chest):
        return EntityView(
            et,
            entity.x,
            entity.y,
            entity.width,
            entity.height,
            entity.tier,
            entity.direction,
            net_id,
            satisfaction,
            0,
            None,
            None,
            None,
            (),
            (),
            entity.inventory.items_sorted(),
        )

    if isinstance(entity, Miner):
        return EntityView(
            et,
            entity.x,
            entity.y,
            entity.width,
            entity.height,
            entity.tier,
            entity.direction,
            net_id,
            satisfaction,
            entity.progress,
            None,
            None,
            None,
            (),
            entity.output_buffer.items_sorted(),
        )

    if isinstance(entity, Assembler):
        return EntityView(
            et,
            entity.x,
            entity.y,
            entity.width,
            entity.height,
            entity.tier,
            entity.direction,
            net_id,
            satisfaction,
            entity.progress,
            entity.recipe_id,
            None,
            None,
            entity.input_buffer.items_sorted(),
            entity.output_buffer.items_sorted(),
        )

    return EntityView(
        et,
        entity.x,
        entity.y,
        entity.width,
        entity.height,
        entity.tier,
        entity.direction,
        net_id,
        satisfaction,
    )


def build_belt_item_view(
    tile_x: int,
    tile_y: int,
    direction: Direction,
    lane_side: LaneSide,
    item: BeltItem,
) -> BeltItemView:
    wx, wy = _belt_item_world_coords_fast(
        tile_x, tile_y, direction, lane_side, item.pos
    )
    return BeltItemView(
        item.uid,
        item.item_type,
        tile_x,
        tile_y,
        lane_side,
        item.pos,
        wx,
        wy,
    )


def build_deposit_view(deposit: Deposit) -> DepositView:
    return DepositView(
        deposit.x,
        deposit.y,
        deposit.item_type,
        deposit.amount,
    )


def build_power_network_view(network: PowerNetwork) -> PowerNetworkView:
    return PowerNetworkView(
        network.network_id,
        tuple((p.x, p.y) for p in network.poles),
        tuple((g.x, g.y) for g in network.generators),
        tuple((c.x, c.y) for c in network.consumers),
        network.production_kw,
        network.consumption_kw,
        network.satisfaction,
    )


def query_entity_views(
    world: World,
    power_system: PowerSystem,
    entity_type: str | EntityType | None = None,
    rect: Rect | tuple[int, int, int, int] | None = None,
) -> tuple[EntityView, ...]:
    entities = world.query_entities(entity_type=entity_type, rect=rect)
    return tuple(build_entity_view(entity, power_system) for entity in entities)


def query_belt_item_views(
    world: World,
    belt_system: BeltSystem,
    rect: Rect | tuple[int, int, int, int] | None = None,
) -> tuple[BeltItemView, ...]:
    placements = belt_system.iter_item_placements(world, rect=rect)
    return tuple(
        build_belt_item_view(tile_x, tile_y, direction, lane_side, item)
        for tile_x, tile_y, direction, lane_side, item in placements
    )


def query_deposit_views(
    world: World,
    rect: Rect | tuple[int, int, int, int] | None = None,
) -> tuple[DepositView, ...]:
    return tuple(build_deposit_view(d) for d in world.query_deposits(rect=rect))


def build_world_snapshot(
    world: World,
    belt_system: BeltSystem,
    power_system: PowerSystem,
    rect: Rect | tuple[int, int, int, int] | None = None,
) -> WorldSnapshot:
    parsed_rect = parse_rect(rect) if rect is not None else None
    entities = query_entity_views(world, power_system, rect=parsed_rect)
    belt_items = query_belt_item_views(world, belt_system, rect=parsed_rect)
    deposits = query_deposit_views(world, rect=parsed_rect)

    all_networks = power_system.get_all_networks()
    all_edges = power_system.get_wire_edges()

    if parsed_rect is not None:
        visible_net_ids = {
            entity.network_id for entity in entities if entity.network_id is not None
        }
        networks = tuple(
            build_power_network_view(net)
            for net in all_networks
            if net.network_id in visible_net_ids
        )
        wire_edges = tuple(
            edge
            for edge in all_edges
            if parsed_rect.overlaps_box(edge[0][0], edge[0][1], 1, 1)
            or parsed_rect.overlaps_box(edge[1][0], edge[1][1], 1, 1)
        )
    else:
        networks = tuple(build_power_network_view(net) for net in all_networks)
        wire_edges = tuple(all_edges)

    return WorldSnapshot(
        world.tick,
        world.width,
        world.height,
        entities,
        belt_items,
        deposits,
        networks,
        wire_edges,
    )
