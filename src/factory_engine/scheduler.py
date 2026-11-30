from collections.abc import Callable
import heapq

from factory_engine.belts import BeltSystem
from factory_engine.constants import EntityType
from factory_engine.entities import (
    Assembler,
    Chest,
    ConveyorTile,
    Entity,
    Inserter,
    Miner,
    Splitter,
)
from factory_engine.world import World


class ActiveScheduler:
    """Event-driven scheduler that tracks active machines, conveyor components, and inserters."""

    def __init__(self) -> None:
        self._built_version: int = -1
        self.active_miners: set[Miner] = set()
        self.active_assemblers: set[Assembler] = set()
        self.active_inserters: set[Inserter] = set()
        self.active_components: set[int] = set()
        self._entity_watchers: dict[Entity, list[Inserter]] = {}

        # Active Phase-4 cursor so same-tick wake-ups preserve exact (x, y) scan order.
        self._phase4_heap: list[tuple[tuple[int, int], Inserter]] | None = None
        self._phase4_queued: set[Inserter] | None = None
        self._phase4_current_key: tuple[int, int] | None = None

    def sync(self, world: World, belt_system: BeltSystem) -> None:
        """Rebuild wake-up dependencies and wake all entities after any topology change."""
        if self._built_version == world.topology_version:
            return

        watchers: dict[Entity, list[Inserter]] = {}
        inserters = world.get_entities_of_class(EntityType.INSERTER, Inserter)
        for inserter in inserters:
            src = world.get_entity_at(*inserter.pickup_cell())
            if src is not None:
                watchers.setdefault(src, []).append(inserter)
            dst = world.get_entity_at(*inserter.drop_cell())
            if dst is not None and dst is not src:
                watchers.setdefault(dst, []).append(inserter)

        self._entity_watchers = watchers
        self.active_miners = set(world.get_entities_of_class(EntityType.MINER, Miner))
        self.active_assemblers = set(
            world.get_entities_of_class(EntityType.ASSEMBLER, Assembler)
        )
        self.active_inserters = set(inserters)
        self.active_components = set(range(belt_system.component_count))
        self._built_version = world.topology_version

    def _is_synced(self, world: World) -> bool:
        return self._built_version == world.topology_version

    def wake_entity(self, entity: Entity, belt_system: BeltSystem) -> None:
        if isinstance(entity, Miner):
            self.active_miners.add(entity)
        elif isinstance(entity, Assembler):
            self.active_assemblers.add(entity)
        elif isinstance(entity, Inserter):
            self._wake_inserter(entity)
        elif isinstance(entity, (ConveyorTile, Splitter)):
            comp_id = belt_system.get_component_id(entity)
            if comp_id is not None:
                self.active_components.add(comp_id)

    def _wake_inserter(self, inserter: Inserter) -> None:
        self.active_inserters.add(inserter)
        if (
            self._phase4_heap is not None
            and self._phase4_queued is not None
            and self._phase4_current_key is not None
        ):
            key = (inserter.x, inserter.y)
            if key > self._phase4_current_key and inserter not in self._phase4_queued:
                self._phase4_queued.add(inserter)
                heapq.heappush(self._phase4_heap, (key, inserter))

    def wake_watchers(self, entity: Entity) -> None:
        watchers = self._entity_watchers.get(entity)
        if not watchers:
            return
        for inserter in watchers:
            self._wake_inserter(inserter)

    def on_chest_insert(self, world: World, chest: Chest) -> None:
        if self._is_synced(world):
            self.wake_watchers(chest)

    def on_belt_drop(
        self,
        world: World,
        entity: ConveyorTile | Splitter,
        belt_system: BeltSystem,
    ) -> None:
        if self._is_synced(world):
            self.wake_entity(entity, belt_system)
            self.wake_watchers(entity)

    def on_recipe_change(self, world: World, assembler: Assembler) -> None:
        if self._is_synced(world):
            self.active_assemblers.add(assembler)
            self.wake_watchers(assembler)

    def on_resource_patch(
        self, world: World, x: int, y: int, w: int, h: int
    ) -> None:
        if not self._is_synced(world):
            return
        for entity in world.iter_entities_in_box(x, y, x + w - 1, y + h - 1):
            if isinstance(entity, Miner):
                self.active_miners.add(entity)

    def on_entity_mutated(
        self, entity: Entity, belt_system: BeltSystem
    ) -> None:
        self.wake_entity(entity, belt_system)
        self.wake_watchers(entity)

    def run_miners(self, step_fn: Callable[[Miner], tuple[bool, bool]]) -> None:
        if not self.active_miners:
            return
        for miner in sorted(self.active_miners, key=lambda m: (m.x, m.y)):
            stayed_active, produced = step_fn(miner)
            if produced:
                self.wake_watchers(miner)
            if not stayed_active:
                self.active_miners.discard(miner)

    def run_assemblers(
        self, step_fn: Callable[[Assembler], tuple[bool, bool]]
    ) -> None:
        if not self.active_assemblers:
            return
        for assembler in sorted(self.active_assemblers, key=lambda a: (a.x, a.y)):
            stayed_active, crafted = step_fn(assembler)
            if crafted:
                self.wake_watchers(assembler)
            if not stayed_active:
                self.active_assemblers.discard(assembler)

    def run_belt_components(
        self, world: World, belt_system: BeltSystem
    ) -> None:
        if not self.active_components:
            return
        for comp_id in sorted(self.active_components):
            changed_entities = belt_system.update_component(world, comp_id)
            if not changed_entities:
                self.active_components.discard(comp_id)
            else:
                for entity in changed_entities:
                    self.wake_watchers(entity)

    def run_inserters(self, step_fn: Callable[[Inserter], bool]) -> None:
        if not self.active_inserters:
            return

        heap: list[tuple[tuple[int, int], Inserter]] = [
            ((ins.x, ins.y), ins) for ins in self.active_inserters
        ]
        heapq.heapify(heap)
        queued = set(self.active_inserters)

        self._phase4_heap = heap
        self._phase4_queued = queued
        try:
            while heap:
                key, inserter = heapq.heappop(heap)
                self._phase4_current_key = key
                stayed_active = step_fn(inserter)
                if not stayed_active:
                    self.active_inserters.discard(inserter)
        finally:
            self._phase4_heap = None
            self._phase4_queued = None
            self._phase4_current_key = None

    def active_counts(self) -> dict[str, int]:
        """Diagnostic counts of currently awake entities and belt components."""
        return {
            "miners": len(self.active_miners),
            "assemblers": len(self.active_assemblers),
            "inserters": len(self.active_inserters),
            "belt_components": len(self.active_components),
        }
    