"""Departures from Västtrafik Planera Resa v4."""
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import requests

from . import config

log = logging.getLogger(__name__)

TOKEN_URL = "https://ext-api.vasttrafik.se/token"
API = "https://ext-api.vasttrafik.se/pr/v4"

_token = {"value": None, "expires": 0.0}
_stop_gids = {config.VT_STOP_NAME.lower(): config.VT_STOP_GID} if config.VT_STOP_GID else {}


@dataclass
class LineDepartures:
    line: str
    direction: str
    mode: str
    times: list = field(default_factory=list)  # list of (datetime, cancelled)
    label: str = ""  # whose work route this is, in "jobb" mode
    via: str = ""  # e.g. "byte Linnéplatsen" when a connection is shown
    via_line: str = ""  # the connecting line, e.g. "25"
    journeys: list = field(default_factory=list)  # serviceJourney gid per time (same trip at the transfer stop)
    waits: list = field(default_factory=list)  # per time: minutes to wait for the connection, or None
    connections: list = field(default_factory=list)  # per time: datetime of the connecting departure or None


def configured():
    return bool(config.VT_CLIENT_ID and config.VT_CLIENT_SECRET)


def _get_token():
    if _token["value"] and time.time() < _token["expires"] - 60:
        return _token["value"]
    r = requests.post(
        TOKEN_URL,
        data={"grant_type": "client_credentials"},
        auth=(config.VT_CLIENT_ID, config.VT_CLIENT_SECRET),
        timeout=15,
    )
    r.raise_for_status()
    data = r.json()
    _token["value"] = data["access_token"]
    _token["expires"] = time.time() + float(data.get("expires_in", 3600))
    return _token["value"]


def _get(path, params):
    r = requests.get(
        f"{API}{path}",
        params=params,
        headers={"Authorization": f"Bearer {_get_token()}"},
        timeout=15,
    )
    r.raise_for_status()
    return r.json()


def _resolve_stop(name=None):
    name = name or config.VT_STOP_NAME
    if name.lower() in _stop_gids:
        return _stop_gids[name.lower()]
    data = _get("/locations/by-text", {"q": name, "types": "stoparea", "limit": 5})
    results = data.get("results") or []
    if not results:
        raise RuntimeError(f"Hittade ingen hållplats som heter {name!r}")
    # Prefer an exact name match ("Järntorget, Göteborg")
    want = name.lower()
    best = next((x for x in results if x.get("name", "").lower().startswith(want)), results[0])
    _stop_gids[name.lower()] = best["gid"]
    log.info("Västtrafik stop %s -> %s", best.get("name"), best["gid"])
    return best["gid"]


def _parse_time(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(config.TZ)


_dep_cache = {}  # gid -> (data, fetched_at); both modes share one fetch
DEP_CACHE_SECONDS = 30


def _departures(gid, per_line=5):
    hit = _dep_cache.get(gid)
    if hit and time.time() - hit[1] < DEP_CACHE_SECONDS:
        return hit[0]
    data = _fetch_departures(gid, per_line)
    _dep_cache[gid] = (data, time.time())
    return data


def _fetch_departures(gid, per_line=5, start=None, span=120):
    params = {"timeSpanInMinutes": span, "limit": 200, "maxDeparturesPerLineAndDirection": per_line}
    if start is not None:  # a later time, e.g. tomorrow morning (default: now)
        params["startDateTime"] = start.isoformat(timespec="seconds")
    try:
        return _get(f"/stop-areas/{gid}/departures", params)
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code == 400:
            params["limit"] = 60  # in case the API caps the limit lower
            return _get(f"/stop-areas/{gid}/departures", params)
        raise


def _work_match(name, direction, journey=None, when=None, passing=None):
    """Return the person's name if this departure is one of the work routes, else None.

    passing: {via stop: {journey gid: time there}} – a route with a via stop only matches
    trips that reach that stop after leaving ours."""
    for line, dir_part, person, via in config.VT_WORK:
        if line.lower() != name.lower():
            continue
        if dir_part and dir_part not in direction.lower():
            continue
        if via:
            later = (passing or {}).get(via, {}).get(journey)
            if journey is not None and passing is not None and not (later and when and later > when):
                continue
        return person or ""
    return None


def _via_passing(start=None):
    """{via stop: {journey gid: time}} for every work route that uses a via stop."""
    out = {}
    for _, _, _, via in config.VT_WORK:
        if via and via not in out:
            # More per line than at our stop: the via stop's list starts "now", so the
            # trips we show leave there later and would otherwise fall off the end.
            gid = _resolve_stop(via)
            data = _departures(gid, per_line=10) if start is None else _fetch_departures(gid, 10, start, 180)
            out[via] = {}
            for d in data.get("results") or []:
                sj = d.get("serviceJourney") or {}
                t = d.get("estimatedOtherwisePlannedTime") or d.get("estimatedTime") or d.get("plannedTime")
                if sj.get("gid") and t:
                    out[via][sj["gid"]] = _parse_time(t)
    return out


def fetch(mode="alla"):
    """Return a list of LineDepartures, grouped by line + direction."""
    if not configured():
        if config.DEMO_WHEN_UNCONFIGURED:
            return demo(mode)
        raise RuntimeError("Västtrafik-nyckel saknas")

    gid = _resolve_stop()
    data = _departures(gid)
    groups = {}
    dirs = {}
    passing = _via_passing() if mode == "jobb" else None
    for d in data.get("results") or []:
        sj = d.get("serviceJourney") or {}
        line = sj.get("line") or {}
        tmode = (line.get("transportMode") or "").lower()
        name = line.get("shortName") or line.get("designation") or line.get("name") or "?"
        direction = (sj.get("direction") or "").split(", Påstigning")[0]
        label = ""
        if mode == "jobb":
            t0 = d.get("estimatedOtherwisePlannedTime") or d.get("estimatedTime") or d.get("plannedTime")
            label = _work_match(name, direction, sj.get("gid"), _parse_time(t0) if t0 else None, passing)
            if label is None:
                continue
        else:
            if config.VT_MODES and tmode not in config.VT_MODES:
                continue
            if config.VT_LINES and name.lower() not in config.VT_LINES:
                continue
            if any(h in direction.lower() for h in config.VT_HIDE_DIRECTIONS):
                continue
        t = d.get("estimatedOtherwisePlannedTime") or d.get("estimatedTime") or d.get("plannedTime")
        if not t:
            continue
        key = (name, label) if mode == "jobb" else (name, direction)  # work routes: one row whatever the end stop
        g = groups.setdefault(key, LineDepartures(name, direction, tmode, label=label))
        if mode == "jobb":
            dirs.setdefault(key, {})
            dirs[key][direction] = dirs[key].get(direction, 0) + 1
        g.times.append((_parse_time(t), bool(d.get("isCancelled")), sj.get("gid")))
    for key, counts in dirs.items():  # most common end stop, "+ m.fl." when trips end at several
        ranked = sorted(counts, key=lambda k: -counts[k])
        groups[key].direction = ranked[0] + (" m.fl." if len(ranked) > 1 else "")
    out = _finish(list(groups.values()), mode)
    if mode == "jobb":
        for g in out:
            conn = config.VT_CONNECTIONS.get(g.line.lower())
            if conn:
                try:
                    _add_connection(g, conn, *_connection_times(conn))
                except Exception:
                    log.exception("connection lookup failed")
    return out


_morning_cache = {}  # start -> (list, fetched_at)


def morning(start, count=3):
    """First work-route departures from `start` (e.g. tomorrow 07:00): [LineDepartures] in VT_WORK order."""
    if not configured():
        if config.DEMO_WHEN_UNCONFIGURED:
            out = []
            for i, (line, _, person, _) in enumerate(config.VT_WORK):
                times = [(start + timedelta(minutes=4 + 15 * n + 6 * i), False) for n in range(count)]
                out.append(LineDepartures(line, "(exempel)", "", times, label=person))
            return out
        raise RuntimeError("Västtrafik-nyckel saknas")
    key = start.isoformat()
    hit = _morning_cache.get(key)
    if hit and time.time() - hit[1] < 15 * 60:
        return hit[0]
    data = _fetch_departures(_resolve_stop(), per_line=count + 3, start=start)
    passing = _via_passing(start)
    groups, dirs = {}, {}
    for d in data.get("results") or []:
        sj = d.get("serviceJourney") or {}
        line = sj.get("line") or {}
        name = line.get("shortName") or line.get("designation") or line.get("name") or "?"
        direction = (sj.get("direction") or "").split(", Påstigning")[0]
        t = d.get("estimatedOtherwisePlannedTime") or d.get("estimatedTime") or d.get("plannedTime")
        if not t:
            continue
        label = _work_match(name, direction, sj.get("gid"), _parse_time(t), passing)
        if label is None:
            continue
        g = groups.setdefault((name, label), LineDepartures(name, direction, "", label=label))
        dirs.setdefault((name, label), {}).setdefault(direction, 0)
        dirs[(name, label)][direction] += 1
        g.times.append((_parse_time(t), bool(d.get("isCancelled"))))
    for key2, counts in dirs.items():
        ranked = sorted(counts, key=lambda k: -counts[k])
        groups[key2].direction = ranked[0] + (" m.fl." if len(ranked) > 1 else "")
    order = [w[0].lower() for w in config.VT_WORK]
    out = sorted(groups.values(), key=lambda g: order.index(g.line.lower()) if g.line.lower() in order else 99)
    for g in out:
        g.times = sorted(g.times)[:count]
    _morning_cache.clear()
    _morning_cache[key] = (out, time.time())
    return out


def _connection_times(conn):
    """Departure times of the connecting line at the transfer stop."""
    data = _departures(_resolve_stop(conn["stop"]))
    times = []
    passing = {}  # journey gid -> time at the transfer stop, for every trip passing it
    for d in data.get("results") or []:
        sj = d.get("serviceJourney") or {}
        tt = d.get("estimatedOtherwisePlannedTime") or d.get("estimatedTime") or d.get("plannedTime")
        if sj.get("gid") and tt:
            passing[sj["gid"]] = _parse_time(tt)
        line = sj.get("line") or {}
        name = line.get("shortName") or line.get("designation") or line.get("name") or ""
        if name.lower() != conn["line"].lower() or d.get("isCancelled"):
            continue
        if conn["direction"] and conn["direction"] not in (sj.get("direction") or "").lower():
            continue
        t = d.get("estimatedOtherwisePlannedTime") or d.get("estimatedTime") or d.get("plannedTime")
        if t:
            times.append(_parse_time(t))
    return sorted(times), passing


def _add_connection(g, conn, conn_times, passing=None):
    """For each departure in g: the first connecting departure we can catch, and the wait for it.

    Arrival at the transfer stop is the same trip's time there (from Västtrafik) when known,
    otherwise departure + the configured ride minutes."""
    passing = passing or {}
    stop = conn["stop"].split(",")[0]
    g.via = f"byte {conn['line']} {stop}"
    g.via_line = conn["line"]
    change = timedelta(minutes=config.VT_CHANGE_MINUTES)
    g.connections, g.waits = [], []
    for i, (t, _) in enumerate(g.times):
        jid = g.journeys[i] if i < len(g.journeys) else None
        arrive = passing.get(jid) or t + timedelta(minutes=conn["ride"])
        c = next((c for c in conn_times if c >= arrive + change), None)
        g.connections.append(c)
        g.waits.append(int((c - arrive).total_seconds() // 60) if c else None)


def _finish(out, mode):
    n = config.VT_WORK_TIMES if mode == "jobb" else config.VT_TIMES_PER_ROW
    for g in out:
        g.times.sort(key=lambda x: x[0])
        g.times = g.times[:n]
        g.journeys = [x[2] if len(x) > 2 else None for x in g.times]
        g.times = [(x[0], x[1]) for x in g.times]
    if mode == "jobb":
        order = [w[0].lower() for w in config.VT_WORK]
        out.sort(key=lambda g: (order.index(g.line.lower()) if g.line.lower() in order else 99, g.direction))
    else:
        out.sort(key=lambda g: g.times[0][0])  # soonest first
    return out


def demo(mode="alla"):
    now = datetime.now(config.TZ)
    rows = [
        ("1", "Östra sjukhuset", [3, 12, 21, 30]),
        ("1", "Tynnered", [6, 16, 26, 36]),
        ("X2", "Billdal", [5, 20, 35, 50]),
        ("X2", "Kungälv", [14, 29, 44, 59]),
        ("3", "Kålltorp", [1, 9, 19, 29]),
        ("3", "Marklandsgatan", [7, 15, 25, 35]),
        ("6", "Kortedala", [4, 14, 24, 34]),
        ("6", "Länsmansgården", [10, 20, 30, 40]),
        ("9", "Angered centrum", [2, 13, 23, 33]),
        ("9", "Kungssten", [8, 18, 28, 38]),
        ("11", "Bergsjön", [11, 17, 29, 41]),
    ]
    out = []
    for l, d, mins in rows:
        label = ""
        if mode == "jobb":
            label = _work_match(l, d)
            if label is None:
                continue
        out.append(LineDepartures(l, d, "bus" if l.startswith("X") else "tram",
                                  [(now + timedelta(minutes=m), m == 18) for m in mins], label=label))
    out = _finish(out, mode)
    if mode == "jobb":
        for g in out:
            conn = config.VT_CONNECTIONS.get(g.line.lower())
            if conn:
                _add_connection(g, conn, [now + timedelta(minutes=m) for m in range(2, 120, 7)])
    return out
