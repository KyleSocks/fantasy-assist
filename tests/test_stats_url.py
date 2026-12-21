"""api.nhle.com/stats/rest query shape (Dec 2026 API change)."""
from urllib.parse import parse_qs, urlsplit

from src.ingest.models import stats_url

BASE = "https://api.nhle.com/stats/rest/en/skater/summary"


def _q(url):
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def test_season_becomes_sorted_range_with_json_sort():
    q = _q(stats_url(f"{BASE}?cayenneExp=gameTypeId=2 and seasonId=20262027",
                     200, 100))
    assert q["cayenneExp"] == ("gameTypeId=2 and seasonId<=20262027"
                               " and seasonId>=20262027")
    assert q["sort"] == '[{"property":"playerId","direction":"ASC"}]'
    assert (q["isAggregate"], q["isGame"], q["start"], q["limit"]) == (
        "false", "false", "200", "100")


def test_date_range_drops_season_and_keeps_flags():
    url = (f'{BASE}?isAggregate=true&isGame=true&cayenneExp=gameTypeId=2'
           f' and gameDate>="2026-12-14" and gameDate<="2026-12-20 23:59:59"'
           f' and seasonId=20262027')
    q = _q(stats_url(url, 0, 100))
    assert q["cayenneExp"] == ('gameDate<="2026-12-20 23:59:59" and '
                               'gameDate>="2026-12-14" and gameTypeId=2')
    assert (q["isAggregate"], q["isGame"]) == ("true", "true")
    assert "%20" in stats_url(url, 0, 100) and "+" not in stats_url(url, 0, 100)
