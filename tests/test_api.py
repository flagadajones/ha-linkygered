"""Tests du client et de la lecture des réponses."""

from datetime import UTC, date, datetime, timedelta

import aiohttp
import pytest

from custom_components.geredis_linky import api

from .conftest import PASSWORD, curve_values


def curve_payload(values):
    return {"periodesActivite": [{"courbe": None}, {"courbe": {"valeurs": values}}]}


@pytest.fixture
async def session(socket_enabled):
    async with aiohttp.ClientSession(
        cookie_jar=aiohttp.CookieJar(unsafe=True)
    ) as client_session:
        yield client_session


async def test_login_and_token_renewal(portal, session):
    client = api.GeredisClient(session, " Moi@Example.com ", PASSWORD)
    assert await client.get_meters() == [api.Meter(42, "17000000000001")]
    portal.expire_tokens = 1
    assert len(await client.get_meters()) == 1
    assert portal.logins == 2
    portal.expire_tokens = 2
    with pytest.raises(api.GeredisError):
        await client.get_meters()


async def test_login_errors(portal, session):
    with pytest.raises(api.GeredisAuthError):
        await api.GeredisClient(session, "a@b.c", "faux").login()
    portal.state = "1"
    with pytest.raises(api.GeredisAccountError):
        await api.GeredisClient(session, "a@b.c", PASSWORD).login()


async def test_missing_curve_service_differs_from_outage(portal, session):
    client = api.GeredisClient(session, "a@b.c", PASSWORD)
    start = datetime.now(UTC) - timedelta(days=2)
    portal.curve_status = 400
    assert await client.get_load_curve(api.Meter(42, "x"), start) == []
    portal.curve_status = 503
    with pytest.raises(api.GeredisError):
        await client.get_load_curve(api.Meter(42, "x"), start)


@pytest.mark.parametrize(
    ("day", "hours"),
    [
        (date(2026, 6, 10), 24),
        (date(2026, 3, 29), 23),
        (date(2026, 10, 25), 25),
    ],
)
@pytest.mark.parametrize("step", [10, 30, 60])
def test_curve_days_including_clock_changes(day, hours, step):
    points = api.parse_load_curve(curve_payload(curve_values(day, step=step)))
    result = api.curve_by_day(points)
    assert list(result) == [day]
    assert list(result[day].values()) == pytest.approx([1.0] * hours)
    assert min(result[day]) == api.day_start(day)


def test_curve_labelled_at_interval_start():
    day = date(2026, 6, 10)
    values = [
        {"date": "10/06/2026", "heure": f"{h:02}:{m:02}", "valeur": 100 * h}
        for h in range(24)
        for m in (0, 30)
    ]
    result = api.curve_by_day(api.parse_load_curve(curve_payload(values)))
    assert list(result[day].values()) == pytest.approx([h / 10 for h in range(24)])


def test_incomplete_day_is_ignored():
    day = date(2026, 6, 10)
    values = curve_values(day) + curve_values(day + timedelta(days=1))
    del values[10]
    values[20]["valeur"] = "NaN"
    points = api.parse_load_curve(curve_payload(values))
    assert list(api.curve_by_day(points)) == [day + timedelta(days=1)]


def test_curve_empty_or_single_point():
    assert api.curve_by_day([]) == {}
    assert api.curve_by_day([(datetime(2026, 6, 10, tzinfo=UTC), 5.0)]) == {}


def test_daily_label_references_units_and_nan():
    def slot(label, *items):
        return {"etiquette": label, "consommationsJournalieres": list(items)}

    payload = {
        "periodesActivite": [
            {
                "blocFournisseur": {
                    "postesHorosaisonnier": [
                        slot(
                            {"id": "1", "mnemo": "HP"},
                            {"date": "01/06/2026", "consommation": "5.5"},
                            {"date": "02/06/2026", "consommation": "NaN"},
                        )
                    ]
                },
                "blocGRD": {
                    "postesHorosaisonnier": [
                        slot("1", {"date": "01/06/2026", "consommation": 5.5})
                    ]
                },
            },
            {
                "blocFournisseur": None,
                "blocGRD": {
                    "postesHorosaisonnier": [
                        slot(
                            "1",
                            {
                                "date": "03/06/2026",
                                "consommation": 2500,
                                "uniteConsommation": "Wh",
                            },
                        )
                    ]
                },
            },
        ]
    }
    assert api.parse_daily(payload) == {
        date(2026, 6, 1): {"HP": 5.5},
        date(2026, 6, 3): {"HP": 2.5},
    }
