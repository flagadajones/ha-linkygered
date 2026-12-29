"""Diagnostic sans donnée personnelle (ni identifiants, ni n° de compteur)."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from .coordinator import GeredisConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: GeredisConfigEntry
) -> dict[str, Any]:
    """Comparer totaux journaliers et courbe, pour contrôler leur cohérence."""
    coordinator = entry.runtime_data
    return {
        "last_update_success": coordinator.last_update_success,
        "meters": [
            {
                "days": len(data.measures.main.daily),
                "days_with_production": len(data.production.daily),
                "days_with_max_power": len(data.measures.max_powers),
                "days_with_load_curve": len(data.curve),
                "recent_days_kwh": [
                    {
                        "date": day.isoformat(),
                        "slots": data.measures.main.daily[day],
                        "load_curve_total": (
                            round(sum(data.curve[day].values()), 3)
                            if day in data.curve
                            else None
                        ),
                    }
                    for day in sorted(data.measures.main.daily)[-10:]
                ],
            }
            for data in coordinator.data.values()
        ],
        # Noms seulement : aide à repérer des données pas encore exploitées.
        "portal_fields": coordinator.fields,
    }
