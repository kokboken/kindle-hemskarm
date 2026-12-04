"""Web server.

  /dash.png?key=...         the image the Kindle shows (current mode)
  /toggle.png?key=...       switch mode and return the new image (Kindle tap)
  /?key=...                 phone page with buttons to switch mode + preview
  /mode/<jobb|alla|kvall>?key=... set mode from the phone page

A tap on the Kindle cycles jobb -> alla -> kvall -> jobb.
From EVENING_START until the night view the evening mode ("kvall") shows by itself.
A tap or the phone page shows another mode for EVENING_HOLD_MINUTES, then the evening returns.
Chosen during the day (e.g. working from home), "kvall" stays until the next morning.
"""
import hmac
import logging
import threading
import time
from datetime import datetime
from urllib.parse import quote

from flask import Flask, Response, abort, redirect, request

from html import escape

from dash import config, keep
from dash.render import render_png

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
app = Flask(__name__)

MODES = {"jobb": "Jobbresor", "alla": "Alla avgångar", "kvall": "Kväll"}
_state = {"mode": config.DEFAULT_MODE if config.DEFAULT_MODE in MODES else "jobb", "set_at": 0.0}
_cache = {}  # mode -> (png, rendered_at, minute)
_lock = threading.Lock()
CACHE_SECONDS = 45


def _check_key():
    if config.DASH_KEY and not hmac.compare_digest(request.args.get("key", ""), config.DASH_KEY):
        abort(403)


def _key_qs():
    key = request.args.get("key", "")
    return f"?key={quote(key)}" if key else ""


def _set_mode(mode):
    with _lock:
        _state["mode"] = mode
        _state["set_at"] = time.time()


def _current_mode():
    """The mode the Kindle should show now. In the evening: "kvall", unless someone just switched."""
    now = datetime.now(config.TZ)
    if config.is_evening(now.hour):
        evening_began = now.replace(hour=config.EVENING_START, minute=0, second=0, microsecond=0).timestamp()
        recent = time.time() - _state["set_at"] < config.EVENING_HOLD_MINUTES * 60
        if not (recent and _state["set_at"] >= evening_began - config.EVENING_HOLD_MINUTES * 60):
            return "kvall"
    elif _state["mode"] == "kvall":
        # Picked during the day it stays all day; the next morning starts with the work view again.
        morning = now.replace(hour=config.NIGHT_END, minute=0, second=0, microsecond=0).timestamp()
        if now.hour < config.NIGHT_END or _state["set_at"] < morning:
            return "jobb"
    return _state["mode"]


NEXT_MODE = {"jobb": "alla", "alla": "kvall", "kvall": "jobb"}


def _note_battery():
    """The Kindle sends ?batt=87&chg=1 with each fetch; remember it for the header."""
    b = request.args.get("batt", "")
    if b.isdigit() and 0 <= int(b) <= 100:
        _state["battery"] = (int(b), request.args.get("chg") == "1", time.time())


def _battery():
    bat = _state.get("battery")
    if bat and time.time() - bat[2] < 15 * 60:  # older than 15 min = the Kindle isn't reporting
        return bat[:2]
    return None


def _png_response(mode=None):
    """Image for `mode` (default: the current mode). Re-rendered every new minute so the clock is right."""
    _note_battery()
    mode = mode if mode in MODES else _current_mode()
    minute = time.strftime("%Y%m%d%H%M")
    battery = _battery()
    with _lock:
        hit = _cache.get(mode)
        if not hit or hit[2] != minute or time.time() - hit[1] > CACHE_SECONDS or hit[3] != battery:
            hit = (render_png(mode, battery=battery), time.time(), minute, battery)
            _cache[mode] = hit
    return Response(hit[0], mimetype="image/png",
                    headers={"Cache-Control": "no-store", "X-Dash-Mode": mode,
                             "X-Dash-Hour": datetime.now(config.TZ).strftime("%H")})


@app.get("/dash.png")
def dash_png():
    """?mode=jobb|alla fetches that mode without changing which one is current."""
    _check_key()
    return _png_response(request.args.get("mode"))


@app.get("/toggle.png")
def toggle_png():
    _check_key()
    _set_mode(NEXT_MODE[_current_mode()])
    return _png_response()


@app.get("/mode.txt")
def mode_txt():
    """Kindle tells the server which mode it switched to (instant tap)."""
    _check_key()
    mode = request.args.get("mode", "")
    if mode in MODES:
        _set_mode(mode)
    return Response(_current_mode(), mimetype="text/plain")


@app.get("/mode/<mode>")
def set_mode(mode):
    _check_key()
    if mode not in MODES:
        abort(404)
    _set_mode(mode)
    return redirect("/" + _key_qs())


@app.post("/note")
def save_note():
    _check_key()
    text = "" if "clear" in request.form else request.form.get("text", "")
    keep.set_note(text)
    with _lock:
        _cache.clear()  # show the new note right away
    return redirect("/" + _key_qs())


@app.get("/")
def phone_page():
    _check_key()
    qs = _key_qs()
    current = _current_mode()
    try:
        note = keep.get_note()
        note_err = ""
    except Exception as e:  # Keep down – the rest of the page still works
        note, note_err = "", f"<p>Kunde inte läsa lappen: {escape(str(e))}</p>"
    buttons = "".join(
        f"<a class='btn{' on' if m == current else ''}' href='/mode/{m}{qs}'>{label}</a>"
        for m, label in MODES.items()
    )
    return f"""<!doctype html><html lang=sv><meta charset=utf-8>
<meta name=viewport content='width=device-width,initial-scale=1'>
<title>Hemskärmen</title>
<style>
  :root {{ color-scheme: light dark; }}
  body {{ margin:0; font:17px system-ui,sans-serif; background:#f2f2f2; color:#111; }}
  main {{ max-width:520px; margin:0 auto; padding:16px; }}
  h1 {{ font-size:20px; margin:4px 0 12px; }}
  .row {{ display:flex; gap:10px; margin-bottom:14px; }}
  .btn {{ flex:1; text-align:center; padding:16px 8px; border-radius:12px; border:2px solid #111;
          color:#111; text-decoration:none; font-weight:600; background:#fff; }}
  .btn.on {{ background:#111; color:#fff; }}
  img {{ width:100%; border-radius:8px; background:#fff; box-shadow:0 1px 4px #0003; }}
  p {{ color:#666; font-size:14px; }}
  form {{ margin:0 0 16px; }}
  textarea {{ width:100%; box-sizing:border-box; min-height:84px; font:17px system-ui,sans-serif;
              padding:10px; border-radius:10px; border:2px solid #111; }}
  form .row {{ margin:8px 0 0; }}
  button {{ flex:1; padding:12px 8px; border-radius:10px; border:2px solid #111; font:600 16px system-ui;
            background:#111; color:#fff; }}
  button.sec {{ background:#fff; color:#111; }}
  h2 {{ font-size:16px; margin:18px 0 6px; }}
  @media (prefers-color-scheme: dark) {{
    body {{ background:#1b1b1b; color:#eee; }}
    .btn {{ background:#2a2a2a; color:#eee; border-color:#eee; }}
    .btn.on {{ background:#eee; color:#111; }}
    p {{ color:#aaa; }}
    textarea {{ background:#2a2a2a; color:#eee; border-color:#eee; }}
    button {{ background:#eee; color:#111; border-color:#eee; }}
    button.sec {{ background:#2a2a2a; color:#eee; }}
  }}
</style>
<main>
  <h1>Hemskärmen</h1>
  <div class=row>{buttons}</div>
  <h2>Lapp på skärmen</h2>
  {note_err}
  <form method=post action='/note{qs}'>
    <textarea name=text maxlength=300 placeholder='T.ex. Middag hos mamma 18'>{escape(note)}</textarea>
    <div class=row><button>Spara lapp</button><button class=sec name=clear value=1>Ta bort</button></div>
  </form>
  <img src='/dash.png{qs}' alt='Det som visas på Kindlen'>
  <p>Kindlen visar ändringar vid nästa minutskifte. Kväll {config.EVENING_START:02d}–{config.NIGHT_START:02d}:
  kvällsvyn kommer av sig själv; trycker man fram något annat gäller det i {config.EVENING_HOLD_MINUTES} min.
  Väljer man Kväll på dagen ligger den kvar tills nästa morgon.</p>
</main></html>"""


@app.get("/status")
def status():
    """Which version runs and which sources are set up – never the secrets themselves."""
    _check_key()
    import os
    from dash import calendar, vasttrafik
    from dash import keep as keep_mod
    info = {
        "version": (os.environ.get("RENDER_GIT_COMMIT") or "lokal")[:7],
        "vasttrafik": vasttrafik.configured(),
        "keep": keep_mod.configured(),
        "kalender": calendar.configured(),
        "jobbresor": os.environ.get("VT_WORK", "(standard i koden)"),
        "kalender_lank_borjar_med": (config.ICAL_URL[:10] + "…") if config.ICAL_URL else "",
    }
    from dash import news
    try:
        items, source = news.fetch()
        info["nyheter"] = f"{len(items)} rubriker från {source}"
    except Exception as e:
        info["nyheter_fel"] = str(e)[:200]
    info["nyhetsfloden"] = dict(news.status)
    try:
        info["kalender_handelser_denna_vecka"] = sum(len(e) for _, e in calendar.week()) if calendar.configured() else None
    except Exception as e:
        info["kalender_fel"] = str(e)[:200]
    return info


@app.get("/health")
def health():
    return "ok"


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000, debug=False)
