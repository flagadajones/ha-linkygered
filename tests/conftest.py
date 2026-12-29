"""Faux portail Geredis : connexion OAuth2/PKCE et historique de mesures."""

import annotationlib
import base64
from datetime import UTC, date, datetime, timedelta
import functools
import hashlib
import inspect

from aiohttp import CookieJar, web
from aiohttp.test_utils import TestServer
import pytest

from custom_components import geredis_linky
from custom_components.geredis_linky import api, config_flow

PASSWORD = "bon mot de passe"

# Python 3.14 évalue les annotations quand les fixtures simulent une fonction,
# alors que Home Assistant n'importe certains types que pour leur vérification.
inspect.signature = functools.partial(
    inspect.signature, annotation_format=annotationlib.Format.FORWARDREF
)


def curve_values(day: date, watts: float = 1000, step: int = 30) -> list[dict]:
    """Un jour de courbe, horodatée en fin de pas comme sur un Linky."""
    when, end = api.day_start(day), api.day_start(day + timedelta(days=1))
    values = []
    while when < end:
        when += timedelta(minutes=step)
        local = when.astimezone(api.PARIS)
        values.append(
            {
                "date": local.strftime("%d/%m/%Y"),
                "heure": local.strftime("%H:%M"),
                "valeur": watts,
                "unite": "W",
            }
        )
    return values


class FakePortal:
    """État et réponses du faux portail."""

    def __init__(self) -> None:
        self.state = "0"
        self.logins = 0
        self.expire_tokens = 0
        self.curve_status = 200
        self.curve_days: list[date] = []
        self.production: dict[date, tuple[float, float]] = {}
        self.ignore_groups = False
        self.slots = ("HP", "HC")
        self.optional_status = 200
        self.daily: dict[date, tuple[float, float]] = {}
        self.requests: list[dict] = []
        self.challenge = ""

    async def authenticate(self, request: web.Request) -> web.Response:
        form = await request.post()
        if form["password"] != PASSWORD or form["client_id"] != "aelGRD":
            return web.json_response({"error": "access_denied"}, status=401)
        self.logins += 1
        response = web.json_response({"code": self.state})
        response.set_cookie("SESSION", "abc")
        return response

    async def authorize(self, request: web.Request) -> web.Response:
        if request.cookies.get("SESSION") != "abc":
            return web.json_response({"error": "Unauthorized"}, status=401)
        self.challenge = request.query["code_challenge"]
        raise web.HTTPFound(request.query["redirect_uri"] + "?code=le-code")

    async def token(self, request: web.Request) -> web.Response:
        form = await request.post()
        digest = hashlib.sha256(form["code_verifier"].encode()).digest()
        assert base64.urlsafe_b64encode(digest).rstrip(b"=").decode() == self.challenge
        assert form["code"] == "le-code"
        return web.json_response({"access_token": f"jeton{self.logins}"})

    def _authorized(self, request: web.Request) -> bool:
        if self.expire_tokens:
            self.expire_tokens -= 1
            return False
        return request.headers.get("Authorization") == f"Bearer jeton{self.logins}"

    async def meters(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.Response(status=401)
        return web.json_response(
            [
                {
                    "id": 42,
                    "reference": "C1",
                    "dateDebut": "2020-01-01T00:00:00Z",
                    "statut": {"code": "1", "libelle": "en service"},
                    "pointDeService": {
                        "reference": "17000000000001",
                        "niveauDeTension": {"code": "3", "libelle": "BT"},
                    },
                }
            ]
        )

    async def curve_state(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.Response(status=401)
        if self.optional_status != 200:
            return web.Response(status=self.optional_status)
        assert request.match_info["id"] == "42"
        collection = request.match_info["action"] == "determinerEtatCollecte"
        return web.json_response({"code": "0" if collection else "3"})

    async def history(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.Response(status=401)
        body = await request.json()
        self.requests.append(body)
        start = datetime.fromisoformat(body["dateDebut"])
        groups = {g["codeGroupeGrandeur"]["code"] for g in body["groupesDeGrandeurs"]}
        if groups == {"0"}:
            if self.curve_status != 200:
                return web.Response(status=self.curve_status)
            values = [
                v
                for day in self.curve_days
                if api.day_start(day) >= start
                for v in curve_values(day)
            ]
            return web.json_response(
                {"periodesActivite": [{"courbe": {"valeurs": values}}]}
            )
        source = self.daily
        if groups == {"3"}:
            if self.optional_status != 200:
                return web.Response(status=self.optional_status)
            if not self.ignore_groups:
                source = self.production
        days = {d: v for d, v in source.items() if api.day_start(d) >= start}
        slots = [
            {
                "etiquette": {"id": f"e{i}", "mnemo": mnemo, "libelle": mnemo},
                "consommationsJournalieres": [
                    {
                        "date": d.strftime("%d/%m/%Y"),
                        "consommation": v[i],
                        "uniteConsommation": "kWh",
                        "index": 1000 * (i + 1) + d.toordinal(),
                        "natureReleve": {"code": "1"},
                    }
                    for d, v in days.items()
                ],
            }
            for i, mnemo in enumerate(self.slots)
        ]
        powers = [
            {
                "dateMesure": d.strftime("%d/%m/%Y"),
                "puissanceMaximale": "6.5" if v[0] <= 10 else "8.25",
                "unitePuissance": "kVA",
            }
            for d, v in days.items()
        ]
        grd_slots = [
            {**slot, "etiquette": {"id": f"g{i}", "mnemo": mnemo}}
            for i, (slot, mnemo) in enumerate(zip(slots, ("HPB", "HCB"), strict=True))
        ]
        return web.json_response(
            {
                "periodesActivite": [
                    {
                        "blocFournisseur": {
                            "libelleCalendrier": "Heures creuses",
                            "postesHorosaisonnier": slots,
                        },
                        "blocGRD": {"postesHorosaisonnier": grd_slots},
                        "puissancesMaximales": {"puissancesJournalieres": powers},
                    }
                ]
            }
        )


@pytest.fixture(autouse=True)
def _custom_integrations(request: pytest.FixtureRequest) -> None:
    # La base de statistiques doit être prête avant Home Assistant.
    if "recorder_mock" in request.fixturenames:
        request.getfixturevalue("recorder_mock")
    if "hass" in request.fixturenames:
        request.getfixturevalue("enable_custom_integrations")


@pytest.fixture
async def portal(socket_enabled, monkeypatch):
    """Démarrer le faux portail et y diriger le client."""
    fake = FakePortal()
    app = web.Application()
    prefix = "/application"
    app.router.add_post(f"{prefix}/auth/externe/authentification", fake.authenticate)
    app.router.add_get(f"{prefix}/auth/authorize-internet", fake.authorize)
    app.router.add_post(f"{prefix}/auth/tokenUtilisateurInternet", fake.token)
    app.router.add_get(f"{prefix}/rest/produits/pointsAccesServicesClient", fake.meters)
    app.router.add_get(
        f"{prefix}/rest/produits/pointsAccesServicesClient/{{id}}/{{action}}",
        fake.curve_state,
    )
    app.router.add_post(
        f"{prefix}/rest/interfaces/aelgrd/historiqueDeMesure", fake.history
    )
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    url = str(server.make_url("")).rstrip("/")
    monkeypatch.setattr(api.GeredisClient.__init__, "__defaults__", (url,))
    # Par défaut, aiohttp refuse les cookies d'un serveur désigné par son IP.
    for module in (geredis_linky, config_flow):
        monkeypatch.setattr(
            module, "CookieJar", functools.partial(CookieJar, unsafe=True)
        )
    yield fake
    await server.close()


@pytest.fixture
def today() -> date:
    return datetime.now(UTC).astimezone(api.PARIS).date()
