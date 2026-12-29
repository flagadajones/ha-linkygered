"""Client du portail Geredis et lecture de ses réponses.

Ce module ne dépend pas de Home Assistant, afin de pouvoir être utilisé par
scripts/test_connexion.py. L'API n'est pas documentée : elle a été déduite du
code JavaScript public du portail.
"""

from __future__ import annotations

import base64
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
import hashlib
from http import HTTPStatus
import math
import secrets
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit
from zoneinfo import ZoneInfo

import aiohttp

PORTAL_URL = "https://espace-client.linkygeredis.fr"
CLIENT_ID = "aelGRD"
PARIS = ZoneInfo("Europe/Paris")

GROUP_LOAD_CURVE = "0"
GROUP_CONSUMPTION = "2"
GROUP_MAX_POWER = "4"

# Codes renvoyés par le portail alors que l'identifiant et le mot de passe
# sont corrects.
STATE_PASSWORD_EXPIRED = "1"
STATE_PENDING_VALIDATION = "6"

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=180)
MAX_REDIRECTS = 5
HOUR = timedelta(hours=1)


class GeredisError(Exception):
    """Le portail est injoignable ou sa réponse est inattendue."""


class GeredisAuthError(GeredisError):
    """Identifiant ou mot de passe refusé."""


class GeredisAccountError(GeredisAuthError):
    """Une action est nécessaire sur le portail (mot de passe expiré...)."""


class GeredisRequestRejected(GeredisError):
    """Le portail a refusé la demande (4xx), par exemple faute de service."""


@dataclass(frozen=True)
class Meter:
    """Un point de livraison du compte."""

    id: Any
    reference: str


@dataclass(frozen=True)
class MaxPower:
    """Puissance maximale atteinte pendant une journée."""

    when: datetime
    volt_amperes: float


@dataclass
class Measures:
    """Mesures lues sur le portail."""

    # Consommation en kWh par jour, puis par poste horosaisonnier.
    daily: dict[date, dict[str, float]] = field(default_factory=dict)
    max_power: MaxPower | None = None


@dataclass
class DayEnergy:
    """Énergie d'une journée répartie par heure (début d'heure en UTC)."""

    hours: dict[datetime, float]
    # False : seul le total du jour est connu, il est placé à minuit.
    detailed: bool


class GeredisClient:
    """Client HTTP du portail."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password: str,
        portal_url: str = PORTAL_URL,
    ) -> None:
        """Initialiser le client. La session doit lui être réservée."""
        self._session = session
        self._username = username.strip().lower()
        self._password = password
        self._portal_url = portal_url
        self._api_url = f"{portal_url}/application"
        self._token: str | None = None

    async def login(self) -> None:
        """Se connecter et obtenir un jeton (OAuth2 avec PKCE)."""
        self._token = None
        self._session.cookie_jar.clear()

        state = await self._request_json(
            "POST",
            f"{self._api_url}/auth/externe/authentification",
            unauthorized=GeredisAuthError("identifiants refusés"),
            data={
                "username": self._username,
                "password": self._password,
                "client_id": CLIENT_ID,
            },
        )
        code = str(state.get("code")) if isinstance(state, dict) else None
        if code == STATE_PASSWORD_EXPIRED:
            raise GeredisAccountError("mot de passe expiré")
        if code == STATE_PENDING_VALIDATION:
            raise GeredisAccountError("compte en attente de validation")

        verifier = secrets.token_urlsafe(64)
        redirect_uri = f"{self._portal_url}/autorisation-callback.html"
        token = await self._request_json(
            "POST",
            f"{self._api_url}/auth/tokenUtilisateurInternet",
            data={
                "client_id": CLIENT_ID,
                "code": await self._authorize(verifier, redirect_uri),
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
                "code_verifier": verifier,
            },
        )
        if not isinstance(token, dict) or not token.get("access_token"):
            raise GeredisError("jeton absent de la réponse")
        self._token = token["access_token"]

    async def _authorize(self, verifier: str, redirect_uri: str) -> str:
        """Obtenir le code d'autorisation, transmis dans une redirection."""
        digest = hashlib.sha256(verifier.encode()).digest()
        url = f"{self._api_url}/auth/authorize-internet"
        params: dict[str, str] | None = {
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode(),
            "code_challenge_method": "S256",
            "client_id": CLIENT_ID,
        }
        for _ in range(MAX_REDIRECTS):
            try:
                async with self._session.get(
                    url,
                    params=params,
                    allow_redirects=False,
                    timeout=REQUEST_TIMEOUT,
                ) as response:
                    status = response.status
                    location = response.headers.get("Location")
            except (aiohttp.ClientError, TimeoutError) as err:
                raise GeredisError(f"portail injoignable : {err!r}") from err
            if not location:
                raise GeredisError(f"autorisation refusée (HTTP {status})")
            url, params = urljoin(url, location), None
            if code := parse_qs(urlsplit(url).query).get("code"):
                return code[0]
            if urlsplit(url).netloc != urlsplit(self._portal_url).netloc:
                break
        raise GeredisError("code d'autorisation introuvable")

    async def get_meters(self) -> list[Meter]:
        """Lister les points de livraison du compte."""
        payload = await self._api(
            "GET",
            "/rest/produits/pointsAccesServicesClient",
            params={"expand": "pointDeService(espaceDeLivraison)"},
        )
        return parse_meters(payload)

    async def get_measures(self, meter: Meter, start: datetime) -> Measures:
        """Lire les consommations journalières et la puissance maximale."""
        payload = await self._history(meter, start, GROUP_CONSUMPTION, GROUP_MAX_POWER)
        return Measures(parse_daily(payload), parse_max_power(payload))

    async def get_load_curve(
        self, meter: Meter, start: datetime
    ) -> list[tuple[datetime, float]]:
        """Lire la courbe de charge, vide si elle n'est pas disponible."""
        try:
            payload = await self._history(meter, start, GROUP_LOAD_CURVE)
        except GeredisRequestRejected:
            return []
        return parse_load_curve(payload)

    async def _history(self, meter: Meter, start: datetime, *groups: str) -> Any:
        return await self._api(
            "POST",
            "/rest/interfaces/aelgrd/historiqueDeMesure",
            json={
                "typeObjet": "DonneesHistoriqueMesureRepresentation",
                "dateDebut": _format_datetime(start),
                "dateFin": _format_datetime(datetime.now(UTC)),
                "pointAccesServicesClient": {
                    "typeObjet": "produit.PointAccesServicesClient",
                    "id": meter.id,
                },
                "groupesDeGrandeurs": [
                    {
                        "typeObjet": "produit.GroupeGrandeur",
                        "codeGroupeGrandeur": {"code": group},
                    }
                    for group in groups
                ],
            },
        )

    async def _api(self, method: str, path: str, **kwargs: Any) -> Any:
        """Appeler l'API, en renouvelant une fois un jeton expiré."""
        if self._token is None:
            await self.login()
        for retry in (True, False):
            try:
                return await self._request_json(
                    method,
                    f"{self._api_url}{path}",
                    unauthorized=_TokenExpired(),
                    headers={"Authorization": f"Bearer {self._token}"},
                    **kwargs,
                )
            except _TokenExpired:
                if retry:
                    await self.login()
        raise GeredisError("jeton refusé par le portail")

    async def _request_json(
        self,
        method: str,
        url: str,
        unauthorized: GeredisError | None = None,
        **kwargs: Any,
    ) -> Any:
        path = urlsplit(url).path
        try:
            async with self._session.request(
                method, url, timeout=REQUEST_TIMEOUT, **kwargs
            ) as response:
                if response.status == HTTPStatus.UNAUTHORIZED and unauthorized:
                    raise unauthorized
                if response.status in (
                    HTTPStatus.BAD_REQUEST,
                    HTTPStatus.NOT_FOUND,
                    HTTPStatus.UNPROCESSABLE_ENTITY,
                ):
                    raise GeredisRequestRejected(f"HTTP {response.status} sur {path}")
                if response.status >= HTTPStatus.BAD_REQUEST:
                    raise GeredisError(f"HTTP {response.status} sur {path}")
                return await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError) as err:
            raise GeredisError(f"portail injoignable : {err!r}") from err
        except ValueError as err:
            raise GeredisError(f"réponse illisible sur {path}") from err


class _TokenExpired(GeredisError):
    """Le jeton n'est plus accepté."""


def day_start(day: date) -> datetime:
    """Renvoyer minuit, heure de Paris, exprimé en UTC."""
    return datetime.combine(day, time(), PARIS).astimezone(UTC)


def _format_datetime(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _number(value: Any) -> float | None:
    """Lire un nombre ; le portail renvoie "NaN" quand la mesure manque."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _periods(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        raise GeredisError("format d'historique inattendu")
    return [p for p in payload.get("periodesActivite") or [] if p]


def parse_meters(payload: Any) -> list[Meter]:
    """Lire la liste des points de livraison, sans doublon."""
    if not isinstance(payload, list):
        raise GeredisError("liste des compteurs inattendue")
    meters: dict[str, Meter] = {}
    # Un même point peut avoir plusieurs contrats : on garde le plus récent.
    for item in sorted(payload, key=lambda i: i.get("dateDebut") or "", reverse=True):
        point = item.get("pointDeService")
        reference = point.get("reference") if isinstance(point, dict) else None
        reference = str(reference or item.get("reference") or item["id"])
        meters.setdefault(reference, Meter(item["id"], reference))
    return list(meters.values())


def parse_daily(payload: Any) -> dict[date, dict[str, float]]:
    """Lire les consommations journalières par poste, en kWh."""
    periods = _periods(payload)
    # Une étiquette n'est détaillée qu'une fois, puis citée par son identifiant.
    labels: dict[str, dict[str, Any]] = {}
    for period in periods:
        for block in ("blocFournisseur", "blocGRD"):
            for slot in (period.get(block) or {}).get("postesHorosaisonnier") or []:
                if isinstance(label := slot.get("etiquette"), dict):
                    labels[str(label.get("id"))] = label

    result: dict[date, dict[str, float]] = {}
    for period in periods:
        # Les deux blocs décrivent la même énergie : ne jamais les additionner.
        for block in ("blocFournisseur", "blocGRD"):
            values = _parse_block(period.get(block) or {}, labels)
            for day, name, energy in values:
                slots = result.setdefault(day, {})
                slots[name] = slots.get(name, 0.0) + energy
            if values:
                break
    return dict(sorted(result.items()))


def _parse_block(
    block: dict[str, Any], labels: dict[str, dict[str, Any]]
) -> list[tuple[date, str, float]]:
    values = []
    for slot in block.get("postesHorosaisonnier") or []:
        label = slot.get("etiquette")
        if not isinstance(label, dict):
            label = labels.get(str(label), {"id": label})
        name = str(label.get("mnemo") or label.get("libelle") or label.get("id"))
        for item in slot.get("consommationsJournalieres") or []:
            energy = _number(item.get("consommation"))
            if energy is None:
                continue
            if item.get("uniteConsommation") == "Wh":
                energy /= 1000
            day = datetime.strptime(item["date"], "%d/%m/%Y").date()
            values.append((day, name, energy))
    return values


def parse_max_power(payload: Any) -> MaxPower | None:
    """Lire la puissance maximale du dernier jour disponible."""
    powers = []
    for period in _periods(payload):
        for item in (period.get("puissancesMaximales") or {}).get(
            "puissancesJournalieres"
        ) or []:
            if (value := _number(item.get("valeur"))) is None:
                continue
            if item.get("unitePuissance") != "VA":
                value *= 1000  # kVA, unité par défaut du portail
            powers.append(MaxPower(_parse_local(item), value))
    return max(powers, key=lambda power: power.when, default=None)


def _parse_local(item: dict[str, Any]) -> datetime:
    naive = datetime.strptime(f"{item['date']} {item['heure']}", "%d/%m/%Y %H:%M")
    return naive.replace(tzinfo=PARIS)


def parse_load_curve(payload: Any) -> list[tuple[datetime, float]]:
    """Lire la courbe de charge : horodatages UTC et puissances en W."""
    points: dict[datetime, float] = {}
    for period in _periods(payload):
        for item in (period.get("courbe") or {}).get("valeurs") or []:
            power = _number(item.get("valeur"))
            unit = item.get("unite") or "W"
            if power is None or unit not in ("W", "kW"):
                continue
            when = _parse_local(item)
            # Au passage à l'heure d'hiver, la même heure locale revient deux fois.
            if when.astimezone(UTC) in points:
                when = when.replace(fold=1)
            points[when.astimezone(UTC)] = power * 1000 if unit == "kW" else power
    return sorted(points.items())


def _curve_step(points: list[tuple[datetime, float]]) -> timedelta | None:
    """Trouver le pas de mesure le plus fréquent."""
    gaps = Counter(b[0] - a[0] for a, b in zip(points, points[1:], strict=False))
    if not gaps:
        return None
    step = gaps.most_common(1)[0][0]
    return step if step <= HOUR and HOUR % step == timedelta(0) else None


def curve_labels_interval_start(points: list[tuple[datetime, float]]) -> bool:
    """Dire si chaque horodatage marque le début (et non la fin) du pas.

    Les mesures étant livrées par jours entiers, le dernier point vaut 00:00 si
    les horodatages marquent la fin du pas, 23:30 (par exemple) s'ils marquent
    le début. Dans le doute, on retient la fin, convention habituelle du Linky.
    """
    step = _curve_step(points[-48:])
    if step is None:
        return False
    return (points[-1][0] + step).astimezone(PARIS).time() == time()


def curve_by_day(
    points: list[tuple[datetime, float]],
) -> dict[date, dict[datetime, float]]:
    """Convertir la courbe en kWh par heure, pour les seuls jours complets."""
    from_start = curve_labels_interval_start(points)
    by_day: dict[date, list[tuple[datetime, float]]] = {}
    for when, power in points:
        # Un point de fin de pas à 00:00 appartient à la veille.
        inside = when if from_start else when - timedelta(seconds=1)
        by_day.setdefault(inside.astimezone(PARIS).date(), []).append((when, power))

    result = {}
    for day, day_points in by_day.items():
        if (step := _curve_step(day_points)) is None:
            continue
        begin, end = day_start(day), day_start(day + timedelta(days=1))
        if len(day_points) * step != end - begin:
            continue
        hours = {begin + HOUR * n: 0.0 for n in range((end - begin) // HOUR)}
        for when, power in day_points:
            start = when if from_start else when - step
            hour = start.replace(minute=0, second=0)
            if hour not in hours:
                break
            hours[hour] += power / 1000 * (step / HOUR)
        else:
            result[day] = hours
    return result


def merge_energy(
    daily: dict[date, dict[str, float]],
    curve: dict[date, dict[datetime, float]],
) -> dict[date, DayEnergy]:
    """Combiner les totaux journaliers et la courbe, qui est prioritaire."""
    result = {}
    for day in sorted(daily.keys() | curve.keys()):
        if day in curve:
            result[day] = DayEnergy(curve[day], True)
            continue
        begin, end = day_start(day), day_start(day + timedelta(days=1))
        hours = {begin + HOUR * n: 0.0 for n in range((end - begin) // HOUR)}
        hours[begin] = sum(daily[day].values())
        result[day] = DayEnergy(hours, False)
    return result
