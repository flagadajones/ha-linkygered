"""Tester la connexion au portail Geredis, sans Home Assistant.

    pip install aiohttp tzdata
    python scripts/test_connexion.py

Le mot de passe n'est ni affiché ni enregistré. Le résultat ne contient ni
identifiant, ni numéro de compteur.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from getpass import getpass
import importlib.util
from pathlib import Path
import sys

import aiohttp

API = Path(__file__).parents[1] / "custom_components" / "geredis_linky" / "api.py"
spec = importlib.util.spec_from_file_location("geredis_api", API)
api = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = api
spec.loader.exec_module(api)


async def main(username: str, password: str) -> None:
    """Lire les 14 derniers jours et comparer totaux et courbe de charge."""
    start = datetime.now(UTC) - timedelta(days=14)
    async with aiohttp.ClientSession(
        cookie_jar=aiohttp.CookieJar(quote_cookie=False), trust_env=True
    ) as session:
        client = api.GeredisClient(session, username, password)
        await client.login()
        print("Connexion : OK")
        meters = await client.get_meters()
        print(f"Compteurs : {len(meters)}")
        for number, meter in enumerate(meters, 1):
            measures = await client.get_measures(meter, start)
            points = await client.get_load_curve(meter, start)
            curve = api.curve_by_day(points)
            print(f"\nCompteur {number}")
            print(f"  Points de courbe de charge : {len(points)}")
            if points:
                first, last = (
                    p[0].astimezone(api.PARIS) for p in (points[0], points[-1])
                )
                print(f"  Du {first:%d/%m/%Y %H:%M} au {last:%d/%m/%Y %H:%M}")
                kind = "début" if api.curve_labels_interval_start(points) else "fin"
                print(f"  Horodatage interprété comme : {kind} du pas de mesure")
            production = await client.get_production(meter, start)
            print(f"  Calendrier : {measures.main.calendar}")
            print(f"  Postes avec index : {', '.join(measures.main.indexes) or '-'}")
            print(f"  Jours de production : {len(production.daily)}")
            for peak in measures.max_powers[-1:]:
                print(f"  Puissance maximale : {peak.volt_amperes:.0f} VA")
            print("  Jour         Total portail   Total courbe   Postes")
            for day in sorted(measures.main.daily.keys() | curve.keys()):
                slots = measures.main.daily.get(day, {})
                total = f"{sum(slots.values()):.2f} kWh" if slots else "-"
                detail = f"{sum(curve[day].values()):.2f} kWh" if day in curve else "-"
                print(f"  {day:%d/%m/%Y}  {total:>13}  {detail:>13}   {slots}")
        print("\nChamps renvoyés par le portail (noms seulement) :")
        for source, names in client.fields.items():
            print(f"  {source} : {', '.join(names)}")


if __name__ == "__main__":
    try:
        asyncio.run(
            main(input("Adresse e-mail du portail : "), getpass("Mot de passe : "))
        )
    except api.GeredisError as err:
        sys.exit(f"Échec : {err}")
