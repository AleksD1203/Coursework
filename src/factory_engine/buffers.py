from collections.abc import Callable, Mapping

from factory_engine.constants import require_strict_int, validate_item_name


class ItemBuffer:
    """Bounded item counter without zero entries and with deterministic item order."""

    def __init__(
        self,
        *,
        max_total: int | None = None,
        max_per_item: int | None = None,
    ) -> None:
        self._counts: dict[str, int] = {}
        self._max_total = max_total
        self._max_per_item = max_per_item

    def total(self) -> int:
        return sum(self._counts.values())

    def is_empty(self) -> bool:
        return not self._counts

    def can_add(self, item_type: str, count: int = 1) -> bool:
        if self._max_total is not None and self.total() + count > self._max_total:
            return False
        if (
            self._max_per_item is not None
            and self._counts.get(item_type, 0) + count > self._max_per_item
        ):
            return False
        return True

    def add(self, item_type: str, count: int = 1) -> bool:
        name = validate_item_name(item_type)
        amount = require_strict_int(count, "count")
        if amount <= 0:
            raise ValueError(f"Count must be positive, got {amount}")
        if not self.can_add(name, amount):
            return False
        self._counts[name] = self._counts.get(name, 0) + amount
        return True

    def take_matching(
        self, predicate: Callable[[str], bool] | None = None
    ) -> str | None:
        for item_type in sorted(self._counts):
            if predicate is None or predicate(item_type):
                left = self._counts[item_type] - 1
                if left == 0:
                    del self._counts[item_type]
                else:
                    self._counts[item_type] = left
                return item_type
        return None

    def has_all(self, requirements: Mapping[str, int]) -> bool:
        return all(
            self._counts.get(item_type, 0) >= needed
            for item_type, needed in requirements.items()
        )

    def consume_many(self, requirements: Mapping[str, int]) -> None:
        if not self.has_all(requirements):
            raise ValueError("Not enough items in buffer to consume requirements")
        for item_type, needed in requirements.items():
            left = self._counts[item_type] - needed
            if left == 0:
                del self._counts[item_type]
            else:
                self._counts[item_type] = left

    def items_sorted(self) -> tuple[tuple[str, int], ...]:
        if not self._counts:
            return ()
        if len(self._counts) == 1:
            return tuple(self._counts.items())
        return tuple(sorted(self._counts.items()))

    def as_dict(self) -> dict[str, int]:
        return dict(sorted(self._counts.items()))

    def _validate_counts(self, counts: Mapping[str, int]) -> dict[str, int]:
        cleaned: dict[str, int] = {}
        running_total = 0

        for raw_name, raw_count in counts.items():
            name = validate_item_name(raw_name)
            amount = require_strict_int(raw_count, f"buffer[{name!r}]")
            if amount <= 0:
                raise ValueError(f"Buffer count for {name!r} must be positive: {amount}")
            if self._max_per_item is not None and amount > self._max_per_item:
                raise ValueError(
                    f"Count for {name!r} exceeds per-item limit {self._max_per_item}: {amount}"
                )
            running_total += amount
            cleaned[name] = amount

        if self._max_total is not None and running_total > self._max_total:
            raise ValueError(
                f"Buffer total {running_total} exceeds limit {self._max_total}"
            )
        return cleaned

    def load_counts(self, counts: Mapping[str, int]) -> None:
        self._counts = self._validate_counts(counts)

    def validate(self) -> None:
        self._validate_counts(self._counts)
