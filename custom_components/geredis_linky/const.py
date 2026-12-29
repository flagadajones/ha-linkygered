"""Constantes de l'intégration Geredis Linky."""

from datetime import timedelta

DOMAIN = "geredis_linky"

# Le portail publie les mesures une fois par jour : inutile d'interroger plus.
UPDATE_INTERVAL = timedelta(hours=6)

# Premier import : deux ans, comme le portail lui-même.
HISTORY_DAYS = 729
# Ensuite, on relit six semaines pour récupérer les mesures tardives ou corrigées.
REFRESH_DAYS = 45
