"""Read your roster and the free-agent list from a public Yahoo league.

Works when the league is publicly viewable (no login, no Yahoo developer
app): the team page and the player-list page are server-rendered HTML. Only
the few fields we need are pulled out of each player row -- name, Yahoo team,
eligible positions, and (roster) the lineup slot -- so cosmetic page changes
don't matter, but a structural redesign would need this parser updated.

For a private league use the Yahoo Fantasy API (OAuth) instead.
"""
from __future__ import annotations

import datetime
import html
import re
from dataclasses import dataclass

import httpx

from src import net

BASE = "https://hockey.fantasysports.yahoo.com/hockey"
HEADERS = {"User-Agent": (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")}
PAGE_SIZE = 25
# Yahoo abbreviations that differ from the NHL's.
YAHOO_TO_NHL = {"TB": "TBL", "SJ": "SJS", "LA": "LAK", "NJ": "NJD",
                "UTAH": "UTA"}
# Lineup slots that aren't part of the active roster.
INACTIVE_SLOTS = {"IR", "IR+", "NA"}

_ROW = re.compile(r"<tr\b.*?</tr>", re.S)
_NAME = re.compile(r'<a class="Nowrap name F-link[^"]*"[^>]*>([^<]+)</a>')
_TEAM_POS = re.compile(r'<span class="Fz-xxs">([A-Za-z]{2,4}) - ([A-Za-z,+]+)</span>')
_SLOT = re.compile(r'data-pos="([^"]+)"')
# injury tag next to the name, e.g. <span ... F-injury ...><span ...>IR-LT</span>
_INJURY = re.compile(r'F-injury[^"]*"[^>]*>\s*<span[^>]*>([^<]+)</span>')
# roster-status cell on player lists: "FA" or "W (Nov 2)"
_WAIVER = re.compile(r'>\s*W \(([A-Z][a-z]{2}) (\d{1,2})\)\s*<')
# injury codes that mean "not playing": don't stream / add them
OUT_CODES = {"O", "IR", "IR-LT", "IR-NR", "NA", "SUSP", "IR+"}
_MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct",
     "Nov", "Dec"], start=1)}


def _waiver_date(mon: str, day: str, today: datetime.date | None = None) -> str:
    """'Nov', '2' -> ISO date in the current hockey season."""
    today = today or datetime.date.today()
    d = datetime.date(today.year, _MONTHS[mon], int(day))
    if (d - today).days < -180:          # Dec list read in Jan, etc.
        d = d.replace(year=today.year + 1)
    elif (d - today).days > 180:
        d = d.replace(year=today.year - 1)
    return d.isoformat()


@dataclass(frozen=True)
class YPlayer:
    name: str
    team: str          # NHL abbreviation
    positions: tuple[str, ...]
    slot: str | None = None   # roster lineup slot (C, BN, IR+ ...)
    injury: str | None = None  # Yahoo tag: DTD, O, IR-LT ...
    waiver_until: str | None = None  # ISO date he clears waivers

    @property
    def inactive(self) -> bool:
        return self.slot in INACTIVE_SLOTS

    @property
    def out(self) -> bool:
        return (self.injury or "").upper() in OUT_CODES

    def line(self) -> str:
        """List-file line. 4th field: IR (your IR slot), OUT (injured free
        agent), or W <date> (on waivers until then). DTD is a comment."""
        base = f"{self.name} | {self.team} | {','.join(self.positions)}"
        if self.inactive:
            base += " | IR"
        elif self.out:
            base += " | OUT"
        elif self.waiver_until:
            base += f" | W {self.waiver_until}"
        if self.injury and not self.inactive:
            base += f"  # {self.injury}"
        return base


def count_player_rows(page: str) -> int:
    """Player rows on a page whether or not parse_rows can read them -- used
    to page through lists (a row we can't parse mustn't end pagination)."""
    return sum(1 for row in _ROW.findall(page) if _NAME.search(row))


class YahooPageError(RuntimeError):
    """Yahoo served something other than the page we asked for (login or
    consent wall, error page, redesign). Never treated as "no players"."""


# hosts Yahoo redirects to instead of serving a public league page
_WALL_HOSTS = ("login.yahoo.", "consent.yahoo.", "guce.yahoo.", "guce.oath.")


def parse_rows(page: str, today: datetime.date | None = None) -> list[YPlayer]:
    """Every player row in an HTML fragment."""
    out = []
    for row in _ROW.findall(page):
        name, tp = _NAME.search(row), _TEAM_POS.search(row)
        if not name or not tp:
            continue
        team = tp.group(1).upper()
        slot, inj, w = _SLOT.search(row), _INJURY.search(row), _WAIVER.search(row)
        out.append(YPlayer(
            html.unescape(name.group(1)).strip(),
            YAHOO_TO_NHL.get(team, team),
            tuple(p for p in tp.group(2).split(",") if p),
            slot.group(1) if slot else None,
            inj.group(1).strip() if inj else None,
            _waiver_date(w.group(1), w.group(2), today) if w else None))
    return out


def parse_roster(page: str, include_goalies: bool = False,
                 include_inactive: bool = False) -> list[YPlayer]:
    """Players on a team page, excluding IR / IR+ / NA slots.

    Skaters come from statTable0; goalies (statTable1) only when
    ``include_goalies`` -- the streaming planner covers skater slots.
    """
    start = page.find('id="statTable0"')
    if start < 0:
        raise ValueError("team page has no roster table (statTable0); is the "
                         "league public and the team id right?")
    g = page.find('id="statTable1"', start)
    players = parse_rows(page[start:g if g > 0 else None])
    if include_goalies and g > 0:
        end = page.find("</table>", g)
        players += parse_rows(page[g:end if end > 0 else None])
    return [p for p in players if include_inactive or not p.inactive]


_TEAM_LINK = re.compile(
    r'href="(?:https://hockey\.fantasysports\.yahoo\.com)?/hockey/(\d+)/(\d+)"'
    r'[^>]*>([^<]{2,80})</a>')


def parse_team_links(page: str, league_id: int) -> dict[int, str]:
    """{team_id: team name} from the league home page."""
    out: dict[int, str] = {}
    for lid, tid, name in _TEAM_LINK.findall(page):
        if int(lid) == league_id and int(tid) not in out:
            out[int(tid)] = html.unescape(name).strip()
    return out


def fetch_league(league_id: int, client: httpx.Client | None = None,
                 ) -> dict[int, dict]:
    """Every team: {team_id: {"name": str, "players": [YPlayer]}} (goalies
    included, IR excluded). One request for the league page + one per team."""
    own = client is None
    client = client or httpx.Client(headers=HEADERS, timeout=30,
                                    follow_redirects=True)
    try:
        teams = parse_team_links(_get(client, f"{BASE}/{league_id}"), league_id)
        if not teams:
            raise ValueError("no teams found on the league page; is it public?")
        return {tid: {"name": name, "players": parse_roster(
                    _get(client, f"{BASE}/{league_id}/{tid}"), include_goalies=True,
                    include_inactive=True)}
                for tid, name in sorted(teams.items())}
    finally:
        if own:
            client.close()


def _get(client: httpx.Client, url: str) -> str:
    r = net.get(client, url, attempts=YAHOO_ATTEMPTS)
    host = r.url.host or ""
    if any(w in host for w in _WALL_HOSTS):
        raise YahooPageError(f"Yahoo redirected to {host} (login/consent wall) "
                             f"instead of {url}; is the league still public?")
    return r.text


# Yahoo is a public web page, not an API: retry transient errors, but
# fewer times than the NHL API so a struggling site isn't hammered.
YAHOO_ATTEMPTS = 3

MAX_PAGES = 60   # safety stop for "all" (60 x 25 = 1500 players)


def fetch_lists(league_id: int, team_id: int, fa_pages: int = 0,
                client: httpx.Client | None = None,
                stats: dict | None = None,
                ) -> tuple[list[YPlayer], list[YPlayer]]:
    """(your roster, available players) -- skaters AND goalies.

    Available = free agents AND waiver players (status=A), injured ones
    included; skaters (pos=P) and goalies (pos=G) are separate Yahoo lists,
    each paged the same way. ``fa_pages`` <= 0 (default) reads EVERY page of the list.
    A positive ``fa_pages`` reads that many pages by current-season rank
    (AR) plus that many by preseason rank (OR) -- current rank alone buries
    slow starters (Mike Matheson was 234th) the blended model may like.

    Pagination goes by RAW player rows, so a row the parser can't read
    doesn't end the list early; those are counted in ``stats["unparsed"]``.
    A first page with no player rows at all raises YahooPageError (a wall
    or a redesign) instead of returning an empty list.
    """
    own = client is None
    client = client or httpx.Client(headers=HEADERS, timeout=30,
                                    follow_redirects=True)
    try:
        # IR players are kept (marked "| IR") so they're protected, not lost
        roster = parse_roster(_get(client, f"{BASE}/{league_id}/{team_id}"),
                              include_goalies=True, include_inactive=True)
        fas: list[YPlayer] = []
        seen: set[str] = set()
        plan = ([("AR", MAX_PAGES)] if fa_pages <= 0
                else [("AR", fa_pages), ("OR", fa_pages)])
        unparsed = 0
        for pos, (sort, pages) in [(g, sp) for g in ("P", "G") for sp in plan]:
            for page in range(pages):
                html_page = _get(client, (
                    f"{BASE}/{league_id}/players?status=A&pos={pos}&sort={sort}"
                    f"&sdir=1&count={page * PAGE_SIZE}"))
                raw = count_player_rows(html_page)
                # a league always has free-agent skaters; zero rows on the
                # first skater page is a wall or a redesign, not "nobody"
                if pos == "P" and page == 0 and raw == 0:
                    raise YahooPageError(
                        f"the available-players page ({sort}) has no player "
                        "rows: login/consent wall or a page redesign")
                rows = parse_rows(html_page)
                unparsed += raw - len(rows)
                if stats is not None:     # % rostered etc. for trend history
                    stats.setdefault("market", []).extend(parse_market_rows(html_page))
                new = [p for p in rows if (p.name, p.team) not in seen]
                seen.update((p.name, p.team) for p in new)
                fas += new
                if raw < PAGE_SIZE:
                    break
        if stats is not None:
            stats["unparsed"] = unparsed
    finally:
        if own:
            client.close()
    if not roster:
        raise ValueError("no skaters found on the team page")
    return roster, fas


def render(players: list[YPlayer], title: str) -> str:
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    return (f"# {title}, from Yahoo {stamp} (Name | TEAM | Yahoo positions"
            f" | IR / OUT / W <clears>)\n"
            + "".join(p.line() + "\n" for p in players))


# ── market data: how Yahoo managers value players ──────────────────────
# Player-list rows carry, after the GP cell: Fan Pts (season to date, in
# the league's scoring), Pre-Season rank, Current rank and % Ros (share of
# all Yahoo leagues rostering him). The Roster Status cell links the
# owning team in this league.

_TD = re.compile(r"<td\b([^>]*)>(.*?)</td>", re.S)
_TAG = re.compile(r"<[^>]+>")
_OWNER = re.compile(r'href="(?:https://hockey\.fantasysports\.yahoo\.com)?/hockey/\d+/(\d+)"')


def _num(text: str) -> float | None:
    t = text.replace(",", "").replace("%", "").strip()
    try:
        return float(t)
    except ValueError:
        return None


def parse_market_rows(page: str) -> list[dict]:
    """{name, team, positions, owner, gp, fpts, pre_rank, cur_rank,
    pct_ros} for every player row whose stat cells can be read. Cells are
    located from the Fan Pts cell (class "pts"), not by absolute position."""
    out = []
    for row in _ROW.findall(page):
        name, tp = _NAME.search(row), _TEAM_POS.search(row)
        if not name or not tp:
            continue
        cells = _TD.findall(row)
        texts = [html.unescape(_TAG.sub("", c)).strip() for _, c in cells]
        i = next((k for k, (attrs, _) in enumerate(cells)
                  if re.search(r'class="[^"]*\bpts\b', attrs)), None)
        if i is None or i + 3 >= len(cells) or not texts[i + 3].endswith("%"):
            continue
        owner = None
        for attrs, body in cells[:i]:
            m = _OWNER.search(body)
            if m and "playernote" not in body:
                owner = int(m.group(1))
        team = tp.group(1).upper()
        out.append({
            "name": html.unescape(name.group(1)).strip(),
            "team": YAHOO_TO_NHL.get(team, team),
            "positions": [p for p in tp.group(2).split(",") if p],
            "owner": owner,
            "gp": _num(texts[i - 1]) if i else None,
            "fpts": _num(texts[i]),
            "pre_rank": _num(texts[i + 1]),
            "cur_rank": _num(texts[i + 2]),
            "pct_ros": _num(texts[i + 3]),
        })
    return out


def fetch_market(league_id: int, client: httpx.Client | None = None) -> list[dict]:
    """Market data (parse_market_rows) for every player ROSTERED in the
    league (status=T), skaters and goalies -- the trade market."""
    own = client is None
    client = client or httpx.Client(headers=HEADERS, timeout=30,
                                    follow_redirects=True)
    out: list[dict] = []
    try:
        for pos in ("P", "G"):
            for page in range(MAX_PAGES):
                html_page = _get(client, (
                    f"{BASE}/{league_id}/players?status=T&pos={pos}&sort=AR"
                    f"&sdir=1&count={page * PAGE_SIZE}"))
                raw = count_player_rows(html_page)
                if pos == "P" and page == 0 and raw == 0:
                    raise YahooPageError("the rostered-players page has no "
                                         "player rows: wall or redesign")
                out += parse_market_rows(html_page)
                if raw < PAGE_SIZE:
                    break
    finally:
        if own:
            client.close()
    return out


# ── this week's matchups ──────────────────────────────────────────────
# The league home page's "Matchups" module lists every head-to-head pair
# (a link to /matchup?week=W&mid1=A&mid2=B) with each side's current score
# and Yahoo's own projection (the italic number). A matchup page's header
# names the week's days ("Mon 11/16" ... "Sun 11/22"); the rest of it is
# drawn by script, so only the dates are read from it.

# Yahoo writes these with either quote style and with & or &amp; (Dec 2026:
# single quotes, bare & -- the old pattern found nothing)
_MATCHUP_LI = re.compile(r'<li\b[^>]*data-target=["\'][^"\']*matchup\?week=(\d+)&(?:amp;)?'
                         r'mid1=(\d+)&(?:amp;)?mid2=(\d+)["\'].*?</li>', re.S)
_SCORE = re.compile(r'<div class=["\']Fz-lg[^"\']*["\']>\s*(-?[\d.]+)\s*</div>\s*'
                    r'<div class=["\']F-shade Italic[^"\']*["\']>\s*(-?[\d.]+)\s*</div>')
_DAY = re.compile(r'\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) (\d{1,2})/(\d{1,2})\b')


def parse_matchups(page: str) -> dict:
    """{"week": int | None, "matchups": [{"week", "teams": [a, b],
    "score": [a, b], "yahoo_proj": [a, b]}]} from the league home page."""
    out = []
    week = None
    for m in _MATCHUP_LI.finditer(page):
        w, a, b = (int(x) for x in m.groups())
        week = week or w
        sc = _SCORE.findall(m.group(0))
        if len(sc) < 2:
            continue
        out.append({"week": w, "teams": [a, b],
                    "score": [float(sc[0][0]), float(sc[1][0])],
                    "yahoo_proj": [float(sc[0][1]), float(sc[1][1])]})
    return {"week": week, "matchups": out}


def parse_week_dates(page: str, today: datetime.date | None = None) -> list[str]:
    """The week's days from a matchup page header, as ISO dates in order."""
    today = today or datetime.date.today()
    seen: list[str] = []
    for mon, day in _DAY.findall(page):
        d = _waiver_date(list(_MONTHS)[int(mon) - 1], day, today)
        if d not in seen:
            seen.append(d)
    return seen


def fetch_matchups(league_id: int, client: httpx.Client | None = None) -> dict:
    """This week's matchups, scores and dates (two page loads). Raises
    ValueError when the league page has no matchups (preseason, or a
    rotisserie league)."""
    own = client is None
    client = client or httpx.Client(headers=HEADERS, timeout=30,
                                    follow_redirects=True)
    try:
        m = parse_matchups(_get(client, f"{BASE}/{league_id}"))
        if not m["matchups"]:
            raise ValueError("no head-to-head matchups on the league page")
        a, b = m["matchups"][0]["teams"]
        m["dates"] = parse_week_dates(_get(
            client, f"{BASE}/{league_id}/matchup?week={m['week']}&mid1={a}&mid2={b}"))
        m["fetched"] = datetime.datetime.now().isoformat(timespec="minutes")
        return m
    finally:
        if own:
            client.close()
