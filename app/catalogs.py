"""Conversion entre los codigos del front y las columnas de la BD."""


def age_range_bounds(code: str | None) -> tuple[int | None, int | None]:
    """'20-30' -> (20, 30); '40+' -> (40, None); 'any' -> (None, None)."""
    if not code or code == "any":
        return None, None
    if code.endswith("+"):
        return int(code[:-1]), None
    low, high = code.split("-")
    return int(low), int(high)


_RANGES = {(18, 20): "18-20", (20, 30): "20-30", (30, 40): "30-40", (40, None): "40+"}


def age_range_code(low: int | None, high: int | None) -> str:
    """Inverso de age_range_bounds; un rango que no coincide con el catalogo es 'any'."""
    return _RANGES.get((low, high), "any")
