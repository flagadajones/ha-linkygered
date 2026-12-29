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
    assert await client.get_meters() == [
        api.Meter(42, "17000000000001", "en service", "BT", date(2020, 1, 1))
    ]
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
    assert api.parse_measures(payload).main.daily == {
        date(2026, 6, 1): {"HP": 5.5},
        date(2026, 6, 3): {"HP": 2.5},
    }


def test_periods_indexes_and_peaks():
    def item(day, energy, index, nature="1"):
        return {
            "date": day,
            "consommation": energy,
            "index": index,
            "natureReleve": nature,
        }

    def period(label, calendar, days, month, peaks):
        slot = {
            "etiquette": {"id": label, "mnemo": label},
            "consommationsJournalieres": days,
            "consommationsMensuelles": [
                {"annee": 2026, "mois": 6, "consommation": month},
                {"annee": 2026, "mois": 5, "consommation": "NaN"},
            ],
            "consommationsAnnuelles": [{"annee": "2026", "consommation": month}],
        }
        return {
            "blocFournisseur": {
                "libelleCalendrier": calendar,
                "postesHorosaisonnier": [slot],
            },
            "puissancesMaximales": peaks,
        }

    peaks = {
        "puissancesJournalieres": [
            {"dateMesure": "20/06/2026", "puissanceMaximale": 3},
            {"dateMesure": "21/06/2026", "puissanceMaximale": "NaN"},
        ],
        "puissancesMensuelles": [
            {
                "dateMesure": "02/06/2026",
                "puissanceMaximale": 7000,
                "unitePuissance": "VA",
            }
        ],
    }
    measures = api.parse_measures(
        {
            "periodesActivite": [
                period("BASE", "Base", [item("01/06/2026", 5, 100)], 5, None),
                period("HP", "HPHC", [item("20/06/2026", 7, 10, "3")], 7, peaks),
            ]
        }
    )
    assert measures.main.calendar == "HPHC"
    # L'index de l'ancienne option n'est plus d'actualité.
    assert measures.main.indexes == {"HP": api.Index(date(2026, 6, 20), 10)}
    assert measures.monthly == {(2026, 6): 12}
    assert measures.yearly == {2026: 12}
    assert measures.reading_nature == "3"
    assert measures.max_powers == [
        api.MaxPower(date(2026, 6, 2), 7000),
        api.MaxPower(date(2026, 6, 20), 3000),
    ]


def test_power_by_hour():
    points = api.parse_load_curve(curve_payload(curve_values(date(2026, 6, 10))))
    points[1] = (points[1][0], 3000.0)
    hours = api.power_by_hour(points)
    assert len(hours) == 24
    assert hours[api.day_start(date(2026, 6, 10))] == (1000, 2000, 3000)


def test_field_names_hide_values():
    assert api.field_names([{"a": "secret", "b": [{"c": 1}, "secret"]}]) == [
        "a",
        "b",
        "b.c",
    ]


def tempo_curve(day):
    points = api.parse_load_curve(curve_payload(curve_values(day)))
    return api.curve_by_day(points)


def test_tempo_split_follows_color_change():
    day = date(2026, 12, 7)
    daily = {
        day - timedelta(days=1): {"BUHC": 8, "BUHP": 16, "RHP": 0},
        day: {"BUHC": 6, "BUHP": 0, "RHC": 2, "RHP": 15},
    }
    split = api.split_tempo(daily, tempo_curve(day))[day]
    totals = {slot: sum(hours.values()) for slot, hours in split.items()}
    assert totals == {"BUHC": 6, "BUHP": 0, "BCHC": 0, "BCHP": 0, "RHC": 2, "RHP": 16}
    assert split["BUHC"][api.day_start(day)] == 1
    assert split["RHC"][api.day_start(day) + timedelta(hours=22)] == 1
    assert all(len(hours) == 24 for hours in split.values())


def test_tempo_split_rejects_mismatch_and_other_tariffs():
    day = date(2026, 12, 7)
    curve = tempo_curve(day)
    assert api.split_tempo({day: {"BUHC": 12, "BUHP": 12}}, curve) == {}
    assert api.split_tempo({day: {"HC": 8, "HP": 16}}, curve) == {}
    assert api.split_tempo({}, curve) == {}
