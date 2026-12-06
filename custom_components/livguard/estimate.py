"""Backup time estimate, shared by the sensors and the alerts."""

from __future__ import annotations

from typing import Any, Mapping

from .const import CONF_LOSSES, CONF_RESERVE, DEFAULT_LOSSES, DEFAULT_RESERVE, NOMINAL_CELL_V


def backup_minutes(data: Mapping[str, Any], load_w: float, options: Mapping[str, Any]) -> int | None:
    """Minutes the battery lasts at `load_w`, keeping a reserve and allowing for losses.

        usable Ah = full Ah x (charge % - reserve %) / 100
        usable Wh = usable Ah x nominal voltage (3.2 V x cells) x (1 - losses %)
        minutes   = usable Wh / load W x 60
    """
    reserve = float(options.get(CONF_RESERVE, DEFAULT_RESERVE))
    losses = float(options.get(CONF_LOSSES, DEFAULT_LOSSES))
    charge = data.get("soc_precise") or data.get("soc")
    remaining_ah = data.get("remaining_capacity")
    if not charge or remaining_ah is None or load_w <= 0:
        return None
    full_ah = remaining_ah / (charge / 100)
    usable_ah = max(full_ah * (charge - reserve) / 100, 0.0)
    cells = sum(1 for i in range(1, 17) if data.get(f"cell_{i}")) or 8
    usable_wh = usable_ah * NOMINAL_CELL_V * cells * (1 - losses / 100)
    return round(usable_wh / load_w * 60)
