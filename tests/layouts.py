from factory_engine import FactoryEngine, LaneSide


def place_factory_cell(
    e: FactoryEngine,
    ox: int,
    oy: int,
    *,
    active: bool,
) -> None:
    """Place one 26x6 ore->plate->gear production module with 26 entities."""
    if active:
        e.add_resource_patch(ox, oy + 2, 2, 2, "iron-ore", 10000)

    assert e.place_entity("generator", ox, oy)
    for px in (2, 9, 16, 23):
        assert e.place_entity("pole", ox + px, oy + 1)

    assert e.place_entity("miner", ox, oy + 2)
    assert e.place_entity("inserter", ox + 2, oy + 2, "E")
    for bx in range(3, 10):
        assert e.place_entity("belt", ox + bx, oy + 2, "E")
    assert e.place_entity("inserter", ox + 10, oy + 2, "E")

    assert e.place_entity("assembler", ox + 11, oy + 2)
    assert e.set_recipe(ox + 11, oy + 2, "iron-plate")
    assert e.place_entity("inserter", ox + 14, oy + 2, "E")
    for bx in (15, 16):
        assert e.place_entity("belt", ox + bx, oy + 2, "E")
    assert e.place_entity("inserter", ox + 17, oy + 2, "E")

    assert e.place_entity("assembler", ox + 18, oy + 2)
    assert e.set_recipe(ox + 18, oy + 2, "gear")
    assert e.place_entity("inserter", ox + 21, oy + 2, "E")
    for bx in (22, 23):
        assert e.place_entity("belt", ox + bx, oy + 2, "E")
    assert e.place_entity("inserter", ox + 24, oy + 2, "E")
    assert e.place_entity("chest", ox + 25, oy + 2)

    if active:
        assert e.drop_item_on_belt(ox + 3, oy + 2, "iron-ore", LaneSide.LEFT)
        assert e.drop_item_on_belt(ox + 8, oy + 2, "iron-ore", LaneSide.RIGHT)
        assert e.drop_item_on_belt(ox + 15, oy + 2, "iron-plate", LaneSide.LEFT)
        assert e.drop_item_on_belt(ox + 16, oy + 2, "iron-plate", LaneSide.RIGHT)


def build_factory_grid(
    cols: int,
    rows: int,
    *,
    active_cells: int | None = None,
    use_sleeping: bool = True,
) -> FactoryEngine:
    """Build a cols x rows grid of production modules (26 * cols * rows entities)."""
    cell_w = 26
    cell_h = 6
    e = FactoryEngine(cols * cell_w, rows * cell_h, use_sleeping=use_sleeping)
    placed_cells = 0

    for col in range(cols):
        ox = col * cell_w
        for row in range(rows):
            oy = row * cell_h
            is_active = active_cells is None or placed_cells < active_cells
            place_factory_cell(e, ox, oy, active=is_active)
            placed_cells += 1

    return e


def build_dense_belt_loops(
    width: int = 50,
    height: int = 50,
    *,
    use_sleeping: bool = True,
) -> FactoryEngine:
    """Build height//2 closed horizontal belt loops densely packed with items."""
    e = FactoryEngine(width, height, use_sleeping=use_sleeping)

    for r in range(height // 2):
        y_top = r * 2
        y_bot = y_top + 1
        for x in range(width - 1):
            assert e.place_entity("belt", x, y_top, "E")
        assert e.place_entity("belt", width - 1, y_top, "S")

        for x in range(width - 1, 0, -1):
            assert e.place_entity("belt", x, y_bot, "W")
        assert e.place_entity("belt", 0, y_bot, "N")

    for y in range(height):
        for x in range(0, width, 2):
            assert e.drop_item_on_belt(x, y, "iron-ore", LaneSide.LEFT)
            assert e.drop_item_on_belt(x, y, "iron-plate", LaneSide.RIGHT)

    return e
