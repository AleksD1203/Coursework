from collections import deque
from dataclasses import dataclass

from factory_engine.constants import (
    DROP_POS,
    ITEM_SPACING,
    MAX_POS,
    TILE_LEN,
    UNDERGROUND_MAX_SPAN,
    Direction,
    EntityType,
    LaneSide,
    Rect,
    UndergroundMode,
    parse_rect,
)
from factory_engine.entities import (
    BeltItem,
    BeltLink,
    ConveyorTile,
    DeadEndLink,
    Lane,
    SideLoadLink,
    Splitter,
    SplitterInputLink,
    StraightLink,
    UndergroundBelt,
    UndergroundLink,
)
from factory_engine.world import World

_SplitterTransfer = tuple[Lane, Lane, BeltItem, int, Lane | None]
_StraightLaneEntry = tuple[Lane, Lane | None, int]
_SPLITTER_YIELD_POS = TILE_LEN - ITEM_SPACING


def _get_direct_target_lane(link: BeltLink, lane_side: LaneSide) -> Lane | None:
    if isinstance(link, (StraightLink, UndergroundLink)):
        return link.target.lanes[lane_side.index]
    if isinstance(link, SplitterInputLink):
        return link.target.sides[link.side.index][lane_side.index]
    return None


@dataclass(slots=True)
class _BeltComponent:
    straight_lanes: list[_StraightLaneEntry]
    side_load_tiles: list[ConveyorTile]
    splitters: list[Splitter]


class BeltSystem:
    """Two-phase conveyor solver for belts, underground belts, and splitters."""

    def __init__(self) -> None:
        self.update_order: list[ConveyorTile] = []
        self._side_load_tiles: list[ConveyorTile] = []
        self._splitters: list[Splitter] = []
        self._straight_lanes: list[_StraightLaneEntry] = []
        self._splitter_bounds: dict[Lane, Lane] = {}
        self._components: list[_BeltComponent] = []
        self._entity_component: dict[ConveyorTile | Splitter, int] = {}
        self._lane_owner: dict[Lane, ConveyorTile | Splitter] = {}
        self._built_version: int = -1

    @property
    def component_count(self) -> int:
        return len(self._components)

    def get_component_id(self, entity: ConveyorTile | Splitter) -> int | None:
        return self._entity_component.get(entity)

    def rebuild_topology(self, world: World) -> None:
        conveyors = world.get_conveyors()
        splitters = world.get_entities_of_class(EntityType.SPLITTER, Splitter)
        tile_links, splitter_links, straight_incoming = self._compute_links(
            world, conveyors, splitters
        )

        for tile in conveyors:
            tile.link = tile_links[(tile.x, tile.y)]
        for splitter in splitters:
            splitter.output_links = splitter_links[(splitter.x, splitter.y)]

        self.update_order = self._build_update_order(conveyors, straight_incoming)
        self._side_load_tiles = [
            tile for tile in conveyors if isinstance(tile.link, SideLoadLink)
        ]
        self._splitters = splitters

        # Put splitter halves first so upstream SplitterInputLink feeds converge in 1 pass.
        straight_lanes: list[_StraightLaneEntry] = []
        splitter_bounds: dict[Lane, Lane] = {}
        for splitter in splitters:
            speed = splitter.speed
            for side in (LaneSide.LEFT, LaneSide.RIGHT):
                side_lanes = splitter.sides[side.index]
                straight_lanes.append((side_lanes[0], None, speed))
                straight_lanes.append((side_lanes[1], None, speed))
                out_link = splitter.output_links[side.index]
                for lane_side in (LaneSide.LEFT, LaneSide.RIGHT):
                    bound_lane = _get_direct_target_lane(out_link, lane_side)
                    if bound_lane is not None:
                        splitter_bounds[side_lanes[lane_side.index]] = bound_lane

        for tile in self.update_order:
            speed = tile.speed
            link = tile.link
            if isinstance(link, (StraightLink, UndergroundLink)):
                left_target: Lane | None = link.target.lanes[0]
                right_target: Lane | None = link.target.lanes[1]
            elif isinstance(link, SplitterInputLink):
                dst_side = link.target.sides[link.side.index]
                left_target = dst_side[0]
                right_target = dst_side[1]
            else:
                left_target = None
                right_target = None
            straight_lanes.append((tile.lanes[0], left_target, speed))
            straight_lanes.append((tile.lanes[1], right_target, speed))

        self._straight_lanes = straight_lanes
        self._splitter_bounds = splitter_bounds
        self._build_components(conveyors, splitters)
        self._built_version = world.topology_version

    def _build_components(
        self,
        conveyors: list[ConveyorTile],
        splitters: list[Splitter],
    ) -> None:
        nodes: list[ConveyorTile | Splitter] = [*conveyors, *splitters]
        n = len(nodes)
        if n == 0:
            self._components = []
            self._entity_component = {}
            self._lane_owner = {}
            return

        idx_by_entity: dict[ConveyorTile | Splitter, int] = {
            node: i for i, node in enumerate(nodes)
        }
        parent = list(range(n))

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: int, b: int) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        for tile in conveyors:
            link = tile.link
            if not isinstance(link, DeadEndLink):
                union(idx_by_entity[tile], idx_by_entity[link.target])

        for splitter in splitters:
            s_idx = idx_by_entity[splitter]
            for link in splitter.output_links:
                if not isinstance(link, DeadEndLink):
                    union(s_idx, idx_by_entity[link.target])

        root_to_comp: dict[int, int] = {}
        entity_component: dict[ConveyorTile | Splitter, int] = {}
        lane_owner: dict[Lane, ConveyorTile | Splitter] = {}

        for i, node in enumerate(nodes):
            root = find(i)
            comp_id = root_to_comp.get(root)
            if comp_id is None:
                comp_id = len(root_to_comp)
                root_to_comp[root] = comp_id
            entity_component[node] = comp_id
            if isinstance(node, ConveyorTile):
                lane_owner[node.lanes[0]] = node
                lane_owner[node.lanes[1]] = node
            else:
                lane_owner[node.sides[0][0]] = node
                lane_owner[node.sides[0][1]] = node
                lane_owner[node.sides[1][0]] = node
                lane_owner[node.sides[1][1]] = node

        components = [_BeltComponent([], [], []) for _ in range(len(root_to_comp))]
        for entry in self._straight_lanes:
            owner = lane_owner[entry[0]]
            components[entity_component[owner]].straight_lanes.append(entry)
        for tile in self._side_load_tiles:
            components[entity_component[tile]].side_load_tiles.append(tile)
        for splitter in self._splitters:
            components[entity_component[splitter]].splitters.append(splitter)

        self._components = components
        self._entity_component = entity_component
        self._lane_owner = lane_owner

    def _compute_links(
        self,
        world: World,
        conveyors: list[ConveyorTile],
        splitters: list[Splitter],
    ) -> tuple[
        dict[tuple[int, int], BeltLink],
        dict[tuple[int, int], tuple[BeltLink, BeltLink]],
        dict[tuple[int, int], list[ConveyorTile]],
    ]:
        tile_links: dict[tuple[int, int], BeltLink] = {
            (tile.x, tile.y): DeadEndLink() for tile in conveyors
        }
        splitter_out_lists: dict[tuple[int, int], list[BeltLink]] = {
            (s.x, s.y): [DeadEndLink(), DeadEndLink()] for s in splitters
        }
        surface_incoming: dict[
            tuple[int, int],
            list[tuple[ConveyorTile | tuple[Splitter, LaneSide], Direction]],
        ] = {(tile.x, tile.y): [] for tile in conveyors}
        straight_incoming: dict[tuple[int, int], list[ConveyorTile]] = {
            (tile.x, tile.y): [] for tile in conveyors
        }

        def register_surface_feeder(
            source: ConveyorTile | tuple[Splitter, LaneSide],
            source_dir: Direction,
            target_coord: tuple[int, int],
        ) -> None:
            target = world.get_entity_at(target_coord[0], target_coord[1])
            if isinstance(target, Splitter):
                if source_dir is target.direction:
                    side = target.side_at_cell(target_coord[0], target_coord[1])
                    if side is not None:
                        link = SplitterInputLink(target, side)
                        if isinstance(source, ConveyorTile):
                            tile_links[(source.x, source.y)] = link
                        else:
                            splitter_out_lists[(source[0].x, source[0].y)][
                                source[1].index
                            ] = link
                return

            if not isinstance(target, ConveyorTile):
                return
            if source_dir is target.direction.opposite():
                return
            if (
                isinstance(target, UndergroundBelt)
                and target.mode is UndergroundMode.EXIT
                and source_dir is target.direction
            ):
                return
            surface_incoming[(target.x, target.y)].append((source, source_dir))

        for tile in conveyors:
            if (
                isinstance(tile, UndergroundBelt)
                and tile.mode is UndergroundMode.ENTRANCE
            ):
                exit_tile = self._find_underground_exit(world, tile)
                if exit_tile is not None:
                    tile_links[(tile.x, tile.y)] = UndergroundLink(exit_tile)
                    straight_incoming[(exit_tile.x, exit_tile.y)].append(tile)
            else:
                register_surface_feeder(tile, tile.direction, tile.next_cell())

        for splitter in splitters:
            for side in (LaneSide.LEFT, LaneSide.RIGHT):
                register_surface_feeder(
                    (splitter, side), splitter.direction, splitter.output_cell(side)
                )

        for target in conveyors:
            feeders = surface_incoming[(target.x, target.y)]
            is_underground = isinstance(target, UndergroundBelt)
            for source, source_dir in feeders:
                if source_dir is target.direction or (
                    not is_underground and len(feeders) == 1
                ):
                    link: BeltLink = StraightLink(target)
                elif source_dir is target.direction.turn_right():
                    link = SideLoadLink(target, LaneSide.LEFT)
                else:
                    link = SideLoadLink(target, LaneSide.RIGHT)

                if isinstance(source, ConveyorTile):
                    tile_links[(source.x, source.y)] = link
                    if isinstance(link, StraightLink):
                        straight_incoming[(target.x, target.y)].append(source)
                else:
                    splitter_out_lists[(source[0].x, source[0].y)][
                        source[1].index
                    ] = link

        splitter_links = {
            coord: (pair[0], pair[1]) for coord, pair in splitter_out_lists.items()
        }
        return tile_links, splitter_links, straight_incoming

    def _find_underground_exit(
        self, world: World, entrance: UndergroundBelt
    ) -> UndergroundBelt | None:
        dx, dy = entrance.direction.delta()
        for step in range(1, UNDERGROUND_MAX_SPAN + 2):
            cx = entrance.x + dx * step
            cy = entrance.y + dy * step
            if not world.in_bounds(cx, cy):
                return None
            other = world.get_underground_at(cx, cy)
            if (
                other is None
                or other.direction is not entrance.direction
                or other.tier != entrance.tier
            ):
                continue
            if other.mode is UndergroundMode.ENTRANCE:
                return None
            return other
        return None

    def _build_update_order(
        self,
        conveyors: list[ConveyorTile],
        straight_incoming: dict[tuple[int, int], list[ConveyorTile]],
    ) -> list[ConveyorTile]:
        order: list[ConveyorTile] = []
        visited: set[tuple[int, int]] = set()

        for tile in conveyors:
            if not isinstance(tile.link, (StraightLink, UndergroundLink)):
                self._collect_reverse_bfs(tile, straight_incoming, visited, order)

        for tile in conveyors:
            if (tile.x, tile.y) in visited:
                continue
            break_tile = self._find_cycle_break_point(tile)
            self._collect_reverse_bfs(break_tile, straight_incoming, visited, order)

        return order

    def _collect_reverse_bfs(
        self,
        start: ConveyorTile,
        incoming: dict[tuple[int, int], list[ConveyorTile]],
        visited: set[tuple[int, int]],
        order: list[ConveyorTile],
    ) -> None:
        start_coord = (start.x, start.y)
        if start_coord in visited:
            return

        queue: deque[ConveyorTile] = deque([start])
        visited.add(start_coord)

        while queue:
            current = queue.popleft()
            order.append(current)
            for prev_tile in incoming[(current.x, current.y)]:
                prev_coord = (prev_tile.x, prev_tile.y)
                if prev_coord not in visited:
                    visited.add(prev_coord)
                    queue.append(prev_tile)

    def _find_cycle_break_point(self, start: ConveyorTile) -> ConveyorTile:
        path: list[ConveyorTile] = []
        index_by_coord: dict[tuple[int, int], int] = {}

        current: ConveyorTile | None = start
        while current is not None:
            coord = (current.x, current.y)
            if coord in index_by_coord:
                cycle_tiles = path[index_by_coord[coord] :]
                return min(cycle_tiles, key=lambda t: t.sort_key())

            index_by_coord[coord] = len(path)
            path.append(current)
            current = (
                current.link.target
                if isinstance(current.link, (StraightLink, UndergroundLink))
                else None
            )

        return start

    def update_all(self, world: World) -> None:
        if self._built_version != world.topology_version:
            self.rebuild_topology(world)
        self._update_group(
            self._straight_lanes,
            self._side_load_tiles,
            self._splitters,
            track_changed=False,
        )

    def update_component(
        self, world: World, comp_id: int
    ) -> set[ConveyorTile | Splitter]:
        if self._built_version != world.topology_version:
            self.rebuild_topology(world)
        comp = self._components[comp_id]
        changed_lanes = self._update_group(
            comp.straight_lanes,
            comp.side_load_tiles,
            comp.splitters,
            track_changed=True,
        )
        if not changed_lanes:
            return set()
        return {self._lane_owner[lane] for lane in changed_lanes}

    def _update_group(
        self,
        straight_lanes: list[_StraightLaneEntry],
        side_load_tiles: list[ConveyorTile],
        splitters: list[Splitter],
        *,
        track_changed: bool,
    ) -> set[Lane]:
        has_side_loads = bool(side_load_tiles)
        has_splitters = bool(splitters)
        splitter_bounds = self._splitter_bounds if has_splitters else None

        admitted_splitters: list[_SplitterTransfer] = []
        virtual_ends: dict[Lane, int] | None = None
        excluded_fronts: set[Lane] | None = None

        if has_splitters:
            (
                active_lanes,
                moves,
                items_by_lane,
                straight_target,
                admitted_splitters,
                virtual_ends,
            ) = self._solve_with_splitters(
                straight_lanes, splitters, track_targets=has_side_loads
            )
            if admitted_splitters:
                excluded_fronts = {src for src, _, _, _, _ in admitted_splitters}
        else:
            active_lanes, straight_target = self._collect_active_lanes(
                straight_lanes, None, track_targets=has_side_loads
            )
            if not active_lanes:
                return set()
            moves, items_by_lane = self._solve_straight_moves(active_lanes)

        if not active_lanes and not admitted_splitters:
            return set()

        admitted_side_loads: list[tuple[Lane, Lane, BeltItem]] = []
        if has_side_loads:
            extra_positions: dict[Lane, list[int]] | None = None
            if admitted_splitters:
                extra_positions = {}
                for _, dst_lane, _, out_pos, _ in admitted_splitters:
                    extra_positions.setdefault(dst_lane, []).append(out_pos)

            admitted_side_loads = self._admit_side_loads(
                side_load_tiles, moves, items_by_lane, straight_target, extra_positions
            )
            if admitted_side_loads:
                side_excluded = {src for src, _, _ in admitted_side_loads}
                excluded_fronts = (
                    side_excluded
                    if excluded_fronts is None
                    else excluded_fronts | side_excluded
                )
                active_lanes, _ = self._collect_active_lanes(
                    straight_lanes, excluded_fronts, track_targets=False
                )
                moves, items_by_lane = self._solve_straight_moves(
                    active_lanes,
                    virtual_ends=virtual_ends,
                    splitter_bounds=splitter_bounds,
                )

        changed_lanes = self._apply_straight_moves(
            active_lanes, moves, excluded_fronts, track_changed=track_changed
        )

        for src_lane, dst_lane, front, out_pos, _ in admitted_splitters:
            if not dst_lane.insert_item(front._with_pos(out_pos)):
                raise RuntimeError(
                    "Admitted splitter transfer violated target lane spacing"
                )
            if track_changed:
                changed_lanes.add(src_lane)
                changed_lanes.add(dst_lane)

        for src_lane, target_lane, front in admitted_side_loads:
            if not target_lane.insert_item(front._with_pos(DROP_POS)):
                raise RuntimeError("Admitted side-load violated target lane spacing")
            if track_changed:
                changed_lanes.add(src_lane)
                changed_lanes.add(target_lane)

        return changed_lanes

    def _collect_active_lanes(
        self,
        straight_lanes: list[_StraightLaneEntry],
        excluded_fronts: set[Lane] | None,
        *,
        track_targets: bool,
    ) -> tuple[list[tuple[Lane, Lane | None, list[BeltItem], int]], dict[Lane, Lane]]:
        active_lanes: list[tuple[Lane, Lane | None, list[BeltItem], int]] = []
        straight_target: dict[Lane, Lane] = {}

        if excluded_fronts is None:
            for lane, target_lane, speed in straight_lanes:
                items = lane._items
                if not items:
                    continue
                active_lanes.append((lane, target_lane, items, speed))
                if track_targets and target_lane is not None:
                    straight_target[lane] = target_lane
        else:
            for lane, target_lane, speed in straight_lanes:
                raw_items = lane._items
                if not raw_items:
                    continue
                items = raw_items[1:] if lane in excluded_fronts else raw_items
                if not items:
                    continue
                active_lanes.append((lane, target_lane, items, speed))
                if track_targets and target_lane is not None:
                    straight_target[lane] = target_lane

        return active_lanes, straight_target

    def _solve_straight_moves(
        self,
        active_lanes: list[tuple[Lane, Lane | None, list[BeltItem], int]],
        virtual_ends: dict[Lane, int] | None = None,
        splitter_bounds: dict[Lane, Lane] | None = None,
    ) -> tuple[dict[Lane, list[int]], dict[Lane, list[BeltItem]]]:
        """Compute the largest consistent advance for every item on straight links."""
        moves: dict[Lane, list[int]] = {}
        items_by_lane: dict[Lane, list[BeltItem]] = {}
        for lane, _, items, speed in active_lanes:
            moves[lane] = [speed] * len(items)
            items_by_lane[lane] = items

        changed = True
        while changed:
            changed = False
            for lane, target_lane, items, _ in active_lanes:
                lane_moves = moves[lane]
                front_pos = items[0].pos

                if target_lane is None:
                    max_end = MAX_POS
                    if splitter_bounds is not None:
                        bound_lane = splitter_bounds.get(lane)
                        if bound_lane is not None:
                            bound_items = items_by_lane.get(bound_lane)
                            if bound_items is not None:
                                bound_limit = (
                                    TILE_LEN
                                    + bound_items[-1].pos
                                    + moves[bound_lane][-1]
                                    - ITEM_SPACING
                                )
                                if bound_limit < max_end:
                                    max_end = bound_limit
                    if virtual_ends is not None and lane in virtual_ends:
                        ve_limit = virtual_ends[lane] - ITEM_SPACING
                        if ve_limit < max_end:
                            max_end = ve_limit
                    max_front = max_end - front_pos
                    if max_front < 0:
                        max_front = 0
                    if max_front < lane_moves[0]:
                        lane_moves[0] = max_front
                        changed = True
                else:
                    target_items = items_by_lane.get(target_lane)
                    if target_items is not None:
                        target_back_end = target_items[-1].pos + moves[target_lane][-1]
                        max_front = (
                            TILE_LEN + target_back_end - ITEM_SPACING - front_pos
                        )
                        if max_front < 0:
                            max_front = 0
                        if max_front < lane_moves[0]:
                            lane_moves[0] = max_front
                            changed = True

                n_items = len(items)
                if n_items > 1:
                    prev_end = front_pos + lane_moves[0]
                    for idx in range(1, n_items):
                        cur_pos = items[idx].pos
                        max_move = prev_end - ITEM_SPACING - cur_pos
                        if max_move < 0:
                            max_move = 0
                        if max_move < lane_moves[idx]:
                            lane_moves[idx] = max_move
                            changed = True
                        prev_end = cur_pos + lane_moves[idx]

        return moves, items_by_lane

    def _compute_splitter_yield_caps(
        self, splitters: list[Splitter]
    ) -> dict[Lane, int]:
        """Hold a splitter half at pos=192 when the opposite half has priority to merge ahead of it."""
        yield_caps: dict[Lane, int] = {}
        for splitter in splitters:
            speed = splitter.speed
            for lane_side in (LaneSide.LEFT, LaneSide.RIGHT):
                for side in (LaneSide.LEFT, LaneSide.RIGHT):
                    out_link = splitter.output_links[side.index]
                    if _get_direct_target_lane(out_link, lane_side) is None:
                        continue
                    src_lane = splitter.sides[side.index][lane_side.index]
                    front = src_lane.front_item()
                    if front is None or front.pos > _SPLITTER_YIELD_POS:
                        continue

                    other = side.opposite()
                    other_link = splitter.output_links[other.index]
                    other_lane = splitter.sides[other.index][lane_side.index]
                    other_front = other_lane.front_item()

                    # Filter redirects front strictly to other output, which is blocked -> yield at 192.
                    if splitter.filter_item is not None:
                        assert splitter.priority_output is not None
                        allowed_on_side = (
                            splitter.priority_output is side
                            if front.item_type == splitter.filter_item
                            else splitter.priority_output is other
                        )
                        if not allowed_on_side and isinstance(other_link, DeadEndLink):
                            yield_caps[src_lane] = TILE_LEN
                            continue

                    if other_front is None or other_front.pos + speed < _SPLITTER_YIELD_POS:
                        continue

                    other_has_prio = splitter.priority_input is other or (
                        splitter.priority_input is None
                        and splitter.next_input_side is other
                    )
                    if not other_has_prio:
                        continue

                    if splitter.filter_item is not None:
                        assert splitter.priority_output is not None
                        other_wants_side = (
                            splitter.priority_output is side
                            if other_front.item_type == splitter.filter_item
                            else splitter.priority_output is other
                        )
                    else:
                        other_out_blocked = (
                            isinstance(other_link, DeadEndLink)
                            or other_front.pos == MAX_POS
                        )
                        other_wants_side = (
                            splitter.priority_output is side or other_out_blocked
                        )

                    if other_wants_side:
                        yield_caps[src_lane] = TILE_LEN

        return yield_caps

    def _solve_with_splitters(
        self,
        straight_lanes: list[_StraightLaneEntry],
        splitters: list[Splitter],
        *,
        track_targets: bool,
    ) -> tuple[
        list[tuple[Lane, Lane | None, list[BeltItem], int]],
        dict[Lane, list[int]],
        dict[Lane, list[BeltItem]],
        dict[Lane, Lane],
        list[_SplitterTransfer],
        dict[Lane, int] | None,
    ]:
        splitter_bounds = self._splitter_bounds
        yield_caps = self._compute_splitter_yield_caps(splitters)

        initial_provisional: set[Lane] = set()
        for splitter in splitters:
            if isinstance(splitter.output_links[0], DeadEndLink) and isinstance(
                splitter.output_links[1], DeadEndLink
            ):
                continue
            speed = splitter.speed
            for side_lanes in splitter.sides:
                for lane in side_lanes:
                    front = lane.front_item()
                    if front is not None and front.pos + speed >= TILE_LEN:
                        initial_provisional.add(lane)

        if not initial_provisional:
            active_lanes, straight_target = self._collect_active_lanes(
                straight_lanes, None, track_targets=track_targets
            )
            if not active_lanes:
                return [], {}, {}, straight_target, [], None
            ve = yield_caps or None
            moves, items_by_lane = self._solve_straight_moves(
                active_lanes, virtual_ends=ve, splitter_bounds=splitter_bounds
            )
            return active_lanes, moves, items_by_lane, straight_target, [], ve

        # Fixed-point loop: provisionally allow exiting splitter fronts so saturated
        # loops through a splitter can rotate, shrinking until spacing is exact.
        provisional = set(initial_provisional)
        permanently_blocked: set[Lane] = set()
        while True:
            excluded = provisional or None
            active_lanes, straight_target = self._collect_active_lanes(
                straight_lanes, excluded, track_targets=True
            )
            moves, items_by_lane = self._solve_straight_moves(
                active_lanes,
                virtual_ends=yield_caps or None,
                splitter_bounds=splitter_bounds,
            )

            if not provisional:
                return (
                    active_lanes,
                    moves,
                    items_by_lane,
                    straight_target,
                    [],
                    yield_caps or None,
                )

            admitted, pending_states, guard_rejected = self._admit_splitter_transfers(
                splitters, provisional, moves, items_by_lane, straight_target
            )
            admitted_lanes = {src for src, _, _, _, _ in admitted}

            if guard_rejected:
                permanently_blocked.update(guard_rejected.keys())
                promoted = {
                    blocker
                    for blocker in guard_rejected.values()
                    if blocker in initial_provisional
                    and blocker not in permanently_blocked
                }
                provisional = (admitted_lanes | promoted) - permanently_blocked
                continue

            if admitted_lanes != provisional:
                provisional = admitted_lanes - permanently_blocked
                continue

            virtual_ends: dict[Lane, int] = dict(yield_caps)
            for _, _, _, out_pos, behind_lane in admitted:
                if behind_lane is not None:
                    bound_ve = TILE_LEN + out_pos
                    prev_ve = virtual_ends.get(behind_lane)
                    if prev_ve is None or bound_ve < prev_ve:
                        virtual_ends[behind_lane] = bound_ve

            if virtual_ends:
                moves, items_by_lane = self._solve_straight_moves(
                    active_lanes,
                    virtual_ends=virtual_ends,
                    splitter_bounds=splitter_bounds,
                )
                failed = self._verify_splitter_transfers(
                    admitted, moves, items_by_lane, straight_target
                )
                if failed:
                    permanently_blocked |= failed
                    provisional = admitted_lanes - permanently_blocked
                    continue

            for splitter, next_in, next_out in pending_states:
                splitter.next_input_side = next_in
                splitter.next_output_side = next_out

            return (
                active_lanes,
                moves,
                items_by_lane,
                straight_target,
                admitted,
                virtual_ends or None,
            )

    def _admit_splitter_transfers(
        self,
        splitters: list[Splitter],
        provisional: set[Lane],
        moves: dict[Lane, list[int]],
        items_by_lane: dict[Lane, list[BeltItem]],
        straight_target: dict[Lane, Lane],
    ) -> tuple[
        list[_SplitterTransfer],
        list[tuple[Splitter, LaneSide, LaneSide]],
        dict[Lane, Lane],
    ]:
        straight_feeder: dict[Lane, Lane] = {
            target: source for source, target in straight_target.items()
        }
        tentative_pos_cache: dict[Lane, list[int]] = {}
        admitted: list[_SplitterTransfer] = []
        pending_states: list[tuple[Splitter, LaneSide, LaneSide]] = []
        guard_rejected: dict[Lane, Lane] = {}

        for splitter in splitters:
            cur_next_in = splitter.next_input_side
            cur_next_out = splitter.next_output_side
            speed = splitter.speed

            for lane_side in (LaneSide.LEFT, LaneSide.RIGHT):
                if splitter.priority_input is not None:
                    in_order = (
                        splitter.priority_input,
                        splitter.priority_input.opposite(),
                    )
                else:
                    in_order = (cur_next_in, cur_next_in.opposite())

                for in_side in in_order:
                    src_lane = splitter.sides[in_side.index][lane_side.index]
                    if src_lane not in provisional:
                        continue
                    front = src_lane.front_item()
                    if front is None:
                        continue

                    if splitter.filter_item is not None:
                        assert splitter.priority_output is not None
                        if front.item_type == splitter.filter_item:
                            out_order: tuple[LaneSide, ...] = (splitter.priority_output,)
                        else:
                            out_order = (splitter.priority_output.opposite(),)
                    elif splitter.priority_output is not None:
                        out_order = (
                            splitter.priority_output,
                            splitter.priority_output.opposite(),
                        )
                    else:
                        out_order = (cur_next_out, cur_next_out.opposite())

                    desired_out_pos = front.pos + speed - TILE_LEN
                    blocker_lane: Lane | None = None
                    placed = False
                    for out_side in out_order:
                        link = splitter.output_links[out_side.index]
                        behind_lane = splitter.sides[out_side.index][lane_side.index]
                        placement, guard_blocker = self._try_place_splitter_output(
                            link,
                            lane_side,
                            desired_out_pos,
                            behind_lane,
                            moves,
                            items_by_lane,
                            straight_feeder,
                            tentative_pos_cache,
                        )
                        if placement is None:
                            if guard_blocker is not None and blocker_lane is None:
                                blocker_lane = guard_blocker
                            continue

                        dst_lane, out_pos, track_behind = placement
                        admitted.append(
                            (src_lane, dst_lane, front, out_pos, track_behind)
                        )
                        if splitter.priority_input is None:
                            cur_next_in = in_side.opposite()
                        if (
                            splitter.filter_item is None
                            and splitter.priority_output is None
                        ):
                            cur_next_out = out_side.opposite()
                        placed = True
                        break

                    if not placed and blocker_lane is not None:
                        guard_rejected[src_lane] = blocker_lane

            pending_states.append((splitter, cur_next_in, cur_next_out))

        return admitted, pending_states, guard_rejected

    def _try_place_splitter_output(
        self,
        link: BeltLink,
        lane_side: LaneSide,
        desired_out_pos: int,
        behind_lane: Lane,
        moves: dict[Lane, list[int]],
        items_by_lane: dict[Lane, list[BeltItem]],
        straight_feeder: dict[Lane, Lane],
        tentative_pos_cache: dict[Lane, list[int]],
    ) -> tuple[tuple[Lane, int, Lane | None] | None, Lane | None]:
        if isinstance(link, DeadEndLink):
            return None, None

        if isinstance(link, SideLoadLink):
            dst_lane = link.target.lanes[link.target_side.index]
            dst_positions = self._get_cached_tentative_positions(
                dst_lane, moves, items_by_lane, straight_feeder, tentative_pos_cache
            )
            if all(abs(pos - DROP_POS) >= ITEM_SPACING for pos in dst_positions):
                dst_positions.append(DROP_POS)
                return (dst_lane, DROP_POS, None), None
            return None, None

        dst_lane = _get_direct_target_lane(link, lane_side)
        assert dst_lane is not None

        dst_positions = self._get_cached_tentative_positions(
            dst_lane, moves, items_by_lane, straight_feeder, tentative_pos_cache
        )
        if dst_positions:
            max_pos = min(dst_positions) - ITEM_SPACING
            out_pos = desired_out_pos if desired_out_pos < max_pos else max_pos
        else:
            out_pos = desired_out_pos

        if out_pos < 0:
            return None, None
        if not all(abs(pos - out_pos) >= ITEM_SPACING for pos in dst_positions):
            return None, None

        behind_items = items_by_lane.get(behind_lane)
        if behind_items is not None:
            if (TILE_LEN - behind_items[0].pos) + out_pos < ITEM_SPACING:
                return None, behind_lane

        dst_positions.append(out_pos)
        return (dst_lane, out_pos, behind_lane), None

    def _verify_splitter_transfers(
        self,
        admitted: list[_SplitterTransfer],
        moves: dict[Lane, list[int]],
        items_by_lane: dict[Lane, list[BeltItem]],
        straight_target: dict[Lane, Lane],
    ) -> set[Lane]:
        straight_feeder: dict[Lane, Lane] = {
            target: source for source, target in straight_target.items()
        }
        pos_cache: dict[Lane, list[int]] = {}
        failed: set[Lane] = set()

        for src_lane, dst_lane, _, out_pos, behind_lane in admitted:
            if behind_lane is not None:
                behind_items = items_by_lane.get(behind_lane)
                if behind_items is not None:
                    behind_end = behind_items[0].pos + moves[behind_lane][0]
                    if (TILE_LEN - behind_end) + out_pos < ITEM_SPACING:
                        failed.add(src_lane)
                        continue

            dst_positions = self._get_cached_tentative_positions(
                dst_lane, moves, items_by_lane, straight_feeder, pos_cache
            )
            if all(abs(pos - out_pos) >= ITEM_SPACING for pos in dst_positions):
                dst_positions.append(out_pos)
            else:
                failed.add(src_lane)

        return failed

    def _get_cached_tentative_positions(
        self,
        target_lane: Lane,
        moves: dict[Lane, list[int]],
        items_by_lane: dict[Lane, list[BeltItem]],
        straight_feeder: dict[Lane, Lane],
        cache: dict[Lane, list[int]],
    ) -> list[int]:
        positions = cache.get(target_lane)
        if positions is None:
            positions = self._tentative_lane_positions(
                target_lane, moves, items_by_lane, straight_feeder
            )
            cache[target_lane] = positions
        return positions

    def _admit_side_loads(
        self,
        side_load_tiles: list[ConveyorTile],
        moves: dict[Lane, list[int]],
        items_by_lane: dict[Lane, list[BeltItem]],
        straight_target: dict[Lane, Lane],
        extra_positions: dict[Lane, list[int]] | None = None,
    ) -> list[tuple[Lane, Lane, BeltItem]]:
        straight_feeder: dict[Lane, Lane] = {
            target: source for source, target in straight_target.items()
        }
        tentative_pos_cache: dict[Lane, list[int]] = {}
        admitted: list[tuple[Lane, Lane, BeltItem]] = []

        for tile in side_load_tiles:
            assert isinstance(tile.link, SideLoadLink)
            target_lane = tile.link.target.get_lane(tile.link.target_side)

            for side in (LaneSide.LEFT, LaneSide.RIGHT):
                source_lane = tile.lanes[side.index]
                front = source_lane.front_item()
                if front is None or front.pos + tile.speed < TILE_LEN:
                    continue

                target_positions = tentative_pos_cache.get(target_lane)
                if target_positions is None:
                    target_positions = self._tentative_lane_positions(
                        target_lane, moves, items_by_lane, straight_feeder
                    )
                    if extra_positions is not None and target_lane in extra_positions:
                        target_positions.extend(extra_positions[target_lane])
                    tentative_pos_cache[target_lane] = target_positions

                if all(abs(pos - DROP_POS) >= ITEM_SPACING for pos in target_positions):
                    admitted.append((source_lane, target_lane, front))
                    target_positions.append(DROP_POS)

        return admitted

    def _tentative_lane_positions(
        self,
        target_lane: Lane,
        moves: dict[Lane, list[int]],
        items_by_lane: dict[Lane, list[BeltItem]],
        straight_feeder: dict[Lane, Lane],
    ) -> list[int]:
        positions: list[int] = []
        target_items = items_by_lane.get(target_lane)
        if target_items is not None:
            for item, mv in zip(target_items, moves[target_lane]):
                new_pos = item.pos + mv
                if new_pos < TILE_LEN:
                    positions.append(new_pos)

        feeder_lane = straight_feeder.get(target_lane)
        if feeder_lane is not None:
            for item, mv in zip(items_by_lane[feeder_lane], moves[feeder_lane]):
                new_pos = item.pos + mv
                if new_pos >= TILE_LEN:
                    positions.append(new_pos - TILE_LEN)

        return positions

    def _apply_straight_moves(
        self,
        active_lanes: list[tuple[Lane, Lane | None, list[BeltItem], int]],
        moves: dict[Lane, list[int]],
        excluded_fronts: set[Lane] | None,
        *,
        track_changed: bool,
    ) -> set[Lane]:
        staying_by_lane: dict[Lane, list[BeltItem]] = {}
        incoming_by_lane: dict[Lane, list[BeltItem]] = {}
        changed_lanes: set[Lane] = set()

        for lane, target_lane, items, _ in active_lanes:
            staying: list[BeltItem] = []
            transferred: list[BeltItem] = []
            lane_moved = False
            for item, mv in zip(items, moves[lane]):
                if mv == 0:
                    staying.append(item)
                    continue
                lane_moved = True
                new_pos = item.pos + mv
                if new_pos >= TILE_LEN:
                    transferred.append(item._with_pos(new_pos - TILE_LEN))
                else:
                    staying.append(item._with_pos(new_pos))

            if lane_moved or (excluded_fronts is not None and lane in excluded_fronts):
                staying_by_lane[lane] = staying
                if track_changed:
                    changed_lanes.add(lane)
            if transferred:
                assert target_lane is not None
                incoming_by_lane[target_lane] = transferred
                if track_changed:
                    changed_lanes.add(target_lane)

        if excluded_fronts:
            for lane in excluded_fronts:
                staying_by_lane.setdefault(lane, [])
                if track_changed:
                    changed_lanes.add(lane)

        for lane, staying in staying_by_lane.items():
            incoming = incoming_by_lane.pop(lane, None)
            if incoming is not None:
                lane.replace_items(staying + incoming)
            else:
                lane.replace_items(staying)

        for lane, incoming in incoming_by_lane.items():
            if lane._items:
                lane.replace_items(lane._items + incoming)
            else:
                lane.replace_items(incoming)

        return changed_lanes

    def iter_item_placements(
        self,
        world: World,
        rect: Rect | tuple[int, int, int, int] | None = None,
    ) -> list[tuple[int, int, Direction, LaneSide, BeltItem]]:
        parsed_rect = parse_rect(rect) if rect is not None else None
        result: list[tuple[int, int, Direction, LaneSide, BeltItem]] = []
        left = LaneSide.LEFT
        right = LaneSide.RIGHT

        for tile in world.get_conveyors():
            if parsed_rect is not None and not parsed_rect.overlaps_box(
                tile.x, tile.y, tile.width, tile.height
            ):
                continue
            for item in tile.lanes[0]._items:
                result.append((tile.x, tile.y, tile.direction, left, item))
            for item in tile.lanes[1]._items:
                result.append((tile.x, tile.y, tile.direction, right, item))

        for splitter in world.get_entities_of_class(EntityType.SPLITTER, Splitter):
            for side in (left, right):
                sx, sy = splitter.side_cell(side)
                if parsed_rect is not None and not parsed_rect.overlaps_box(
                    sx, sy, 1, 1
                ):
                    continue
                side_lanes = splitter.sides[side.index]
                for item in side_lanes[0]._items:
                    result.append((sx, sy, splitter.direction, left, item))
                for item in side_lanes[1]._items:
                    result.append((sx, sy, splitter.direction, right, item))

        return result

    def count_items_by_type(self, world: World) -> dict[str, int]:
        counts: dict[str, int] = {}
        for tile in world.get_conveyors():
            for lane in tile.lanes:
                for item in lane._items:
                    counts[item.item_type] = counts.get(item.item_type, 0) + 1
        for splitter in world.get_entities_of_class(EntityType.SPLITTER, Splitter):
            for side_lanes in splitter.sides:
                for lane in side_lanes:
                    for item in lane._items:
                        counts[item.item_type] = counts.get(item.item_type, 0) + 1
        return counts

    def validate_all_belts(self, world: World) -> None:
        conveyors = world.get_conveyors()
        splitters = world.get_entities_of_class(EntityType.SPLITTER, Splitter)
        expected_tile_links, expected_splitter_links, _ = self._compute_links(
            world, conveyors, splitters
        )

        for tile in conveyors:
            tile.lanes[0].validate_invariants()
            tile.lanes[1].validate_invariants()

            expected = expected_tile_links[(tile.x, tile.y)]
            if self._built_version == world.topology_version:
                if tile.link != expected:
                    raise ValueError(
                        f"Conveyor link cache stale at {(tile.x, tile.y)}: "
                        f"{tile.link} != {expected}"
                    )
                self._validate_link_target_alive(world, tile.link, (tile.x, tile.y))

            if isinstance(expected, (StraightLink, UndergroundLink)):
                for side in (LaneSide.LEFT, LaneSide.RIGHT):
                    self._check_cross_tile_spacing(
                        tile.lanes[side.index],
                        expected.target.lanes[side.index],
                        (tile.x, tile.y),
                        (expected.target.x, expected.target.y),
                    )
            elif isinstance(expected, SplitterInputLink):
                dst_side = expected.target.sides[expected.side.index]
                for side in (LaneSide.LEFT, LaneSide.RIGHT):
                    self._check_cross_tile_spacing(
                        tile.lanes[side.index],
                        dst_side[side.index],
                        (tile.x, tile.y),
                        expected.target.side_cell(expected.side),
                    )

        for splitter in splitters:
            if splitter.filter_item is not None and splitter.priority_output is None:
                raise ValueError(
                    f"Splitter at {(splitter.x, splitter.y)} has filter_item without priority_output"
                )
            for side_lanes in splitter.sides:
                side_lanes[0].validate_invariants()
                side_lanes[1].validate_invariants()

            expected_pair = expected_splitter_links[(splitter.x, splitter.y)]
            if self._built_version == world.topology_version:
                if splitter.output_links != expected_pair:
                    raise ValueError(
                        f"Splitter link cache stale at {(splitter.x, splitter.y)}: "
                        f"{splitter.output_links} != {expected_pair}"
                    )
                for link in splitter.output_links:
                    self._validate_link_target_alive(
                        world, link, (splitter.x, splitter.y)
                    )

            for side in (LaneSide.LEFT, LaneSide.RIGHT):
                out_link = expected_pair[side.index]
                src_side_lanes = splitter.sides[side.index]
                src_coord = splitter.side_cell(side)
                if isinstance(out_link, (StraightLink, UndergroundLink)):
                    for lane_side in (LaneSide.LEFT, LaneSide.RIGHT):
                        self._check_cross_tile_spacing(
                            src_side_lanes[lane_side.index],
                            out_link.target.lanes[lane_side.index],
                            src_coord,
                            (out_link.target.x, out_link.target.y),
                        )
                elif isinstance(out_link, SplitterInputLink):
                    dst_side = out_link.target.sides[out_link.side.index]
                    for lane_side in (LaneSide.LEFT, LaneSide.RIGHT):
                        self._check_cross_tile_spacing(
                            src_side_lanes[lane_side.index],
                            dst_side[lane_side.index],
                            src_coord,
                            out_link.target.side_cell(out_link.side),
                        )

    def _validate_link_target_alive(
        self, world: World, link: BeltLink, src_coord: tuple[int, int]
    ) -> None:
        if isinstance(link, (StraightLink, SideLoadLink, UndergroundLink)):
            target = link.target
            if world.get_conveyor_at(target.x, target.y) is not target:
                raise ValueError(
                    f"Conveyor {src_coord} links to removed tile {(target.x, target.y)}"
                )
        elif isinstance(link, SplitterInputLink):
            target = link.target
            if world.get_splitter_at(target.x, target.y) is not target:
                raise ValueError(
                    f"Conveyor {src_coord} links to removed splitter {(target.x, target.y)}"
                )

    def _check_cross_tile_spacing(
        self,
        src_lane: Lane,
        dst_lane: Lane,
        src_coord: tuple[int, int],
        dst_coord: tuple[int, int],
    ) -> None:
        front = src_lane.front_item()
        back = dst_lane.back_item()
        if front is not None and back is not None:
            dist = (TILE_LEN - front.pos) + back.pos
            if dist < ITEM_SPACING:
                raise ValueError(
                    f"Cross-tile spacing violated from {src_coord} to {dst_coord}: {dist}"
                )
            