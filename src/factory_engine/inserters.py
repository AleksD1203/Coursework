from collections.abc import Callable
from dataclasses import dataclass

from factory_engine.constants import (
    InserterState,
    require_strict_int,
    ticks_to_progress,
    validate_item_name,
)


@dataclass(frozen=True, slots=True)
class HeldItem:
    """Item currently carried by an inserter arm (uid and item_type stay coupled)."""

    uid: int
    item_type: str

    def __post_init__(self) -> None:
        uid = require_strict_int(self.uid, "held_item.uid")
        if uid <= 0:
            raise ValueError(f"HeldItem uid must be positive: {uid}")
        validate_item_name(self.item_type)


@dataclass(frozen=True, slots=True)
class IdleState:
    @property
    def label(self) -> InserterState:
        return InserterState.IDLE

    @property
    def held(self) -> HeldItem | None:
        return None

    @property
    def progress(self) -> int:
        return 0


@dataclass(frozen=True, slots=True)
class SwingingToDropState:
    held: HeldItem
    progress: int = 0

    def __post_init__(self) -> None:
        prog = require_strict_int(self.progress, "inserter.progress")
        if prog < 0:
            raise ValueError(f"Inserter progress cannot be negative: {prog}")

    @property
    def label(self) -> InserterState:
        return InserterState.SWING_TO_DROP


@dataclass(frozen=True, slots=True)
class WaitingDropState:
    held: HeldItem

    @property
    def label(self) -> InserterState:
        return InserterState.WAIT_DROP

    @property
    def progress(self) -> int:
        return 0


@dataclass(frozen=True, slots=True)
class SwingingBackState:
    progress: int = 0

    def __post_init__(self) -> None:
        prog = require_strict_int(self.progress, "inserter.progress")
        if prog < 0:
            raise ValueError(f"Inserter progress cannot be negative: {prog}")

    @property
    def label(self) -> InserterState:
        return InserterState.SWING_BACK

    @property
    def held(self) -> HeldItem | None:
        return None


InserterFSMState = (
    IdleState | SwingingToDropState | WaitingDropState | SwingingBackState
)


def build_inserter_state(
    label: InserterState,
    held: HeldItem | None,
    progress: int,
) -> InserterFSMState:
    prog = require_strict_int(progress, "inserter.progress")
    if label is InserterState.IDLE:
        if held is not None or prog != 0:
            raise ValueError("IDLE inserter must have no held item and progress == 0")
        return IdleState()
    if label is InserterState.SWING_TO_DROP:
        if held is None:
            raise ValueError("SWING_TO_DROP inserter must hold an item")
        return SwingingToDropState(held=held, progress=prog)
    if label is InserterState.WAIT_DROP:
        if held is None or prog != 0:
            raise ValueError(
                "WAIT_DROP inserter must hold an item and have progress == 0"
            )
        return WaitingDropState(held=held)
    if label is InserterState.SWING_BACK:
        if held is not None:
            raise ValueError("SWING_BACK inserter cannot hold an item")
        return SwingingBackState(progress=prog)
    raise ValueError(f"Unknown inserter state: {label!r}")


def step_inserter(
    state: InserterFSMState,
    satisfaction: int,
    swing_ticks: int,
    try_take: Callable[[], HeldItem | None],
    try_drop: Callable[[HeldItem], bool],
) -> InserterFSMState:
    """Advance an inserter FSM by one tick using satisfaction (0..1000) and I/O callbacks."""
    if satisfaction <= 0:
        return state

    swing_needed = ticks_to_progress(swing_ticks)

    if isinstance(state, IdleState):
        held = try_take()
        return SwingingToDropState(held=held, progress=0) if held is not None else state

    if isinstance(state, SwingingToDropState):
        new_progress = state.progress + satisfaction
        if new_progress < swing_needed:
            return SwingingToDropState(held=state.held, progress=new_progress)
        if try_drop(state.held):
            return SwingingBackState(progress=0)
        return WaitingDropState(held=state.held)

    if isinstance(state, WaitingDropState):
        if try_drop(state.held):
            return SwingingBackState(progress=0)
        return state

    new_progress = state.progress + satisfaction
    if new_progress >= swing_needed:
        return IdleState()
    return SwingingBackState(progress=new_progress)
