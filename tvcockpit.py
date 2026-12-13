#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# dependencies = ["pywebostv>=0.8.9", "segno", "pillow"]
# ///
"""
tvcockpit.py — a clean phone/Mac remote for an LG webOS TV on your LAN.

Big tiles for the apps you actually use, one-tap PS5 -> HDMI2, inputs, volume,
power. Talks to the TV's local control API (SSAP over wss://<ip>:3001) and uses
Wake-on-LAN to switch the TV on from standby (the control API is dead while the
TV is off, so power-ON must be a magic packet).

First time:
    uv run tvcockpit.py --pair --ip <tv-ip> --mac <tv-mac>
  -> accept the pairing prompt on the TV with the remote. It saves a client key
     and auto-discovers your installed apps + HDMI inputs into state.json.

Then, any time:
    uv run tvcockpit.py            # serves the cockpit + prints a QR for your phone
    uv run tvcockpit.py --port 8795

State (TV ip, client key, app/input maps) lives in ./state.json next to this file.

ponytail: single global TV client behind a lock; fine for a one-household remote.
          swap the TVController internals for aiowebostv if webOS ever drops SSAP.
"""
import argparse
import json
import socket
import ssl
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

HERE = Path(__file__).resolve().parent
STATE_FILE = HERE / "state.json"
HTML_FILE = HERE / "cockpit.html"
ICONS_DIR = HERE / "icons"

# Newer webOS firmware 403s the *signed* manifest every open-source client shares
# ("Pairing rejected: blacklisted certificate detected") but still accepts an
# unsigned one with the same permissions. Fix from OmkarK97/webos-vibehack.
PERMISSIONS = [
    "LAUNCH", "LAUNCH_WEBAPP", "APP_TO_APP", "CLOSE", "TEST_OPEN", "TEST_PROTECTED", "CONTROL_AUDIO",
    "CONTROL_DISPLAY", "CONTROL_INPUT_JOYSTICK", "CONTROL_INPUT_MEDIA_RECORDING",
    "CONTROL_INPUT_MEDIA_PLAYBACK", "CONTROL_INPUT_TV", "CONTROL_POWER", "CONTROL_TV_SCREEN",
    "READ_APP_STATUS", "READ_CURRENT_CHANNEL", "READ_INPUT_DEVICE_LIST", "READ_NETWORK_STATE",
    "READ_RUNNING_APPS", "READ_TV_CHANNEL_LIST", "WRITE_NOTIFICATION_TOAST", "READ_POWER_STATE",
    "READ_COUNTRY_INFO", "CONTROL_INPUT_TEXT", "CONTROL_MOUSE_AND_KEYBOARD", "READ_INSTALLED_APPS",
    "READ_SETTINGS", "READ_STORAGE_DEVICE_LIST",
]
UNSIGNED_REGISTRATION = {
    "forcePairing": False,
    "pairingType": "PROMPT",
    "manifest": {"manifestVersion": 1, "appVersion": "1.1", "permissions": PERMISSIONS},
}

# The apps you use, in tile order. `match` is matched (case-insensitive
# substring) against the TV's real installed-app titles during --pair, so we
# never hard-guess the appId. `color` themes the tile.
WANTED_APPS = [
    {"key": "netflix",  "name": "Netflix",     "match": ["netflix"],               "color": "#E50914", "glow": "#e50914"},
    {"key": "prime",    "name": "Prime Video", "match": ["prime video", "amazon"], "color": "#1FA2FF", "glow": "#1a8cff"},
    {"key": "max",      "name": "HBO Max",     "match": ["hbo max", "hbo"],        "color": "#7B2FF7", "glow": "#8a3ffc"},
    {"key": "appletv",  "name": "Apple TV+",   "match": ["apple tv", "appletv"],   "color": "#111111", "glow": "#a1a1aa"},
    {"key": "disney",   "name": "Disney+",     "match": ["disney"],                "color": "#0B1D5C", "glow": "#2f6bff"},
    {"key": "youtube",  "name": "YouTube",     "match": ["youtube"],               "color": "#FF0033", "glow": "#ff2a2a"},
    {"key": "rakuten",  "name": "Rakuten TV",  "match": ["rakuten"],               "color": "#BF0000", "glow": "#d0101d"},
    {"key": "filmin",   "name": "Filmin",      "match": ["filmin"],                "color": "#05060F", "glow": "#18e6a0"},
]


# ----------------------------- state -----------------------------------------
def load_state() -> dict:
    if STATE_FILE.is_file():
        try:
            return json.loads(STATE_FILE.read_text())
        except Exception:
            pass
    return {"ip": None, "mac": None, "client_key": None, "apps": {}, "inputs": []}


def save_state(st: dict) -> None:
    STATE_FILE.write_text(json.dumps(st, indent=2))


def update_state(state: dict, **changes) -> None:
    """Merge changes into state.json. Another process (--sync) may have written newer keys,
    so never write a whole in-memory copy back from a long-running process."""
    disk = load_state()
    disk.update(changes)
    save_state(disk)
    state.update(changes)


LG_HOME = "com.webos.app.home"
COCKPIT_ID = "com.tvcockpit.app"
ESCAPE_SECONDS = 3.0


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# ----------------------------- wake on lan -----------------------------------
def wake_on_lan(mac: str) -> None:
    """Broadcast a WoL magic packet. mac like 'aa:bb:cc:dd:ee:ff'."""
    clean = mac.replace(":", "").replace("-", "").strip()
    if len(clean) != 12:
        raise ValueError(f"bad MAC: {mac!r}")
    payload = bytes.fromhex("f" * 12 + clean * 16)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    # hit the broadcast address a few times; cheap and more reliable over wifi
    for addr in ("255.255.255.255", lan_ip().rsplit(".", 1)[0] + ".255"):  # ponytail: assumes a /24 LAN
        for _ in range(3):
            try:
                s.sendto(payload, (addr, 9))
            except OSError:
                pass
    s.close()


# ----------------------------- tv control ------------------------------------
class TVController:
    """Thin, resilient wrapper over pywebostv. All public methods lock + reconnect."""

    def __init__(self, state: dict):
        self.state = state
        self.lock = threading.Lock()
        self.client = None
        self.app_ctl = None
        self.media_ctl = None
        self.system_ctl = None
        self.source_ctl = None

    # -- connection --
    def _connect_locked(self):
        from pywebostv.connection import WebOSClient
        from pywebostv.controls import (
            ApplicationControl, InputControl, MediaControl, SystemControl, SourceControl,
        )
        import pywebostv.connection as _conn
        _conn.REGISTRATION_PAYLOAD.clear()          # register() reads this global
        _conn.REGISTRATION_PAYLOAD.update(UNSIGNED_REGISTRATION)
        ip = self.state["ip"]
        # webOS 2018+ needs secure wss://:3001; pass secure=True when supported.
        try:
            client = WebOSClient(ip, secure=True)
        except TypeError:
            client = WebOSClient(ip)  # older pywebostv -> ws://:3000
        client.connect()
        store = {"client_key": self.state.get("client_key")} if self.state.get("client_key") else {}
        registered = False
        for status in client.register(store, timeout=60):
            if status == WebOSClient.REGISTERED:
                registered = True
                break
        if not registered:
            raise RuntimeError("TV did not register (accept the prompt on the TV)")
        if store.get("client_key") and store["client_key"] != self.state.get("client_key"):
            update_state(self.state, client_key=store["client_key"])
        self.client = client
        self.app_ctl = ApplicationControl(client)
        self.media_ctl = MediaControl(client)
        self.system_ctl = SystemControl(client)
        self.source_ctl = SourceControl(client)
        self.input_ctl = InputControl(client)
        self._pointer = False  # remote-button socket opens lazily, per connection

    def _ensure(self):
        if self.client is None:
            self._connect_locked()

    def _retry(self, fn):
        """Run fn(); on any failure reconnect once and retry."""
        with self.lock:
            try:
                self._ensure()
                return fn()
            except Exception:
                self.client = None
                self._ensure()
                return fn()

    # -- actions --
    def launch(self, app_id: str):
        from pywebostv.model import Application
        return self._retry(lambda: self.app_ctl.launch(Application({"id": app_id})))

    def set_input(self, input_id: str):
        def go():
            for src in self.source_ctl.list_sources():
                sid = getattr(src, "data", {}).get("id") or getattr(src, "id", None)
                if sid == input_id:
                    return self.source_ctl.set_source(src)
            raise RuntimeError(f"input {input_id} not found")
        return self._retry(go)

    def volume(self, direction: str):
        def go():
            if direction == "up":
                return self.media_ctl.volume_up()
            return self.media_ctl.volume_down()
        return self._retry(go)

    def mute_toggle(self):
        def go():
            vol = self.media_ctl.get_volume()
            muted = bool(vol.get("muted") or vol.get("mute"))
            return self.media_ctl.mute(not muted)
        return self._retry(go)

    def power_off(self):
        return self._retry(lambda: self.system_ctl.power_off())

    # -- keyboard: goes into whatever text field is focused on the TV --
    def type_text(self, text: str):
        return self._retry(lambda: self.input_ctl.type(text))

    def ime_enter(self):
        return self._retry(lambda: self.input_ctl.enter())

    def ime_delete(self, n: int = 1):
        return self._retry(lambda: self.input_ctl.delete(n))

    BUTTONS = {"up", "down", "left", "right", "ok", "back", "home"}

    def button(self, name: str):
        if name not in self.BUTTONS:
            raise ValueError(f"unknown button {name!r}")

        def go():
            if not self._pointer:
                self.input_ctl.connect_input()
                self._pointer = True
            getattr(self.input_ctl, name)()
            return True
        return self._retry(go)

    def discover(self) -> dict:
        """Return {apps: {key: {id,name,color}}, inputs: [{id,label}]}."""
        from pywebostv.controls import ApplicationControl
        def go():
            installed = self.app_ctl.list_apps()
            by_title = []
            for a in installed:
                data = getattr(a, "data", {}) or {}
                by_title.append((data.get("title", ""), data.get("id", "")))
            apps = {}
            for w in WANTED_APPS:
                found = None
                for title, aid in by_title:
                    tl = title.lower()
                    if any(m in tl for m in w["match"]):
                        found = aid
                        break
                apps[w["key"]] = {
                    "id": found, "name": w["name"], "color": w["color"],
                    "found": bool(found),
                }
            inputs = []
            for src in self.source_ctl.list_sources():
                data = getattr(src, "data", {}) or {}
                inputs.append({"id": data.get("id"), "label": data.get("label") or data.get("id")})
            return {"apps": apps, "inputs": inputs, "all_titles": by_title}
        return self._retry(go)

    def status(self) -> dict:
        """Light liveness + volume probe; never raises."""
        try:
            def go():
                vol = self.media_ctl.get_volume()
                return {
                    "on": True,
                    "volume": vol.get("volume"),
                    "muted": bool(vol.get("muted") or vol.get("mute")),
                }
            return self._retry(go)
        except Exception:
            self.client = None
            return {"on": False, "volume": None, "muted": None}


# ----------------------------- home watch ------------------------------------
def home_watch(state: dict):
    """Background thread: whenever LG's home comes to the front, put Cockpit on top.

    Home twice within ESCAPE_SECONDS stays on LG's home. Paused while state['home_takeover']
    is False (phone remote toggle). Pattern from OmkarK97/webos-vibehack's home-watch.py.
    ponytail: lives on the Mac, so it only works while the Mac is awake on the home Wi-Fi;
    the upgrade path is Clean Your TV's on-TV Home Helper.
    """
    from pywebostv.model import Application
    while True:
        tv = TVController(state)
        try:
            with tv.lock:
                tv._ensure()
            last = [0.0]

            def launch_cockpit():
                try:
                    tv.app_ctl.launch(Application({"id": COCKPIT_ID}))
                except Exception as e:
                    log("home watch: launch failed:", e)

            def on_app(ok, app_id):
                if not ok or app_id != LG_HOME or not state.get("home_takeover", True):
                    return
                now = time.monotonic()
                if now - last[0] < ESCAPE_SECONDS:
                    last[0] = 0.0
                    log("Home twice: staying on LG home")
                    return
                last[0] = now
                # this callback runs on the socket's reader thread; a blocking call here deadlocks
                threading.Thread(target=launch_cockpit, daemon=True).start()
                log("LG home -> Cockpit")

            tv.app_ctl.subscribe_get_current(on_app)
            log("home watch: connected")
            while True:  # heartbeat: after TV standby the socket dies without saying so
                time.sleep(15)
                tv.app_ctl.request("ssap://com.webos.applicationManager/getForegroundAppInfo",
                                   {}, block=True, timeout=8)
        except Exception as e:
            log("home watch: waiting for the TV:", type(e).__name__)
        try:
            tv.client.close()
        except Exception:
            pass
        time.sleep(3)


# ----------------------------- http server -----------------------------------
def tv_is_up(ip: str, timeout=0.6) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        return s.connect_ex((ip, 3001)) == 0
    finally:
        s.close()


def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80)); return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def build_handler(tv: TVController, state: dict):
    class H(BaseHTTPRequestHandler):
        def _json(self, obj, code=200):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlparse(self.path)
            p, q = u.path, parse_qs(u.query)
            if p == "/" or p == "/index.html":
                html = HTML_FILE.read_text()
                cfg = {
                    "apps": load_state().get("apps", {}),  # fresh: --sync may have added apps
                    "inputs": state.get("inputs", []),
                    "ps5_input": state.get("ps5_input", "HDMI_2"),
                }
                html = html.replace("/*__CONFIG__*/", "window.__CFG__ = " + json.dumps(cfg) + ";")
                data = html.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return
            if p == "/favicon.ico":
                self.send_response(204); self.end_headers(); return
            if p.startswith("/icons/"):
                import os
                f = ICONS_DIR / os.path.basename(p)
                if not f.is_file():  # no hand-picked icon: use the TV's own, synced by --sync
                    app = load_state().get("apps", {}).get(f.stem) or {}
                    f = HERE / "webos-app" / "icons" / f"{os.path.basename(str(app.get('id')))}.png"
                if f.is_file() and f.suffix.lower() in (".png", ".jpg", ".jpeg"):
                    data = f.read_bytes()
                    ct = "image/png" if f.suffix.lower() == ".png" else "image/jpeg"
                    self.send_response(200)
                    self.send_header("Content-Type", ct)
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "max-age=86400")
                    self.end_headers(); self.wfile.write(data); return
                self.send_error(404); return
            try:
                if p == "/api/state":
                    takeover = state.get("home_takeover", True)
                    if not tv_is_up(state["ip"]):
                        return self._json({"on": False, "takeover": takeover})
                    return self._json({**tv.status(), "takeover": takeover})
                if p == "/api/takeover":  # Home button -> Cockpit (1) or LG's home (0)
                    update_state(state, home_takeover=q.get("on", ["1"])[0] == "1")
                    log("home takeover:", "on" if state["home_takeover"] else "off")
                    return self._json({"takeover": state["home_takeover"]})
                if p == "/api/on":
                    wake_on_lan(state["mac"]); return self._json({"ok": True})
                if p == "/api/launch":
                    return self._json({"ok": bool(tv.launch(q["id"][0]))})
                if p == "/api/input":
                    return self._json({"ok": bool(tv.set_input(q["id"][0]))})
                if p == "/api/vol":
                    return self._json({"ok": bool(tv.volume(q.get("d", ["up"])[0]))})
                if p == "/api/mute":
                    return self._json({"ok": bool(tv.mute_toggle())})
                if p == "/api/off":
                    return self._json({"ok": bool(tv.power_off())})
                if p == "/api/enter":
                    tv.ime_enter(); return self._json({"ok": True})
                if p == "/api/del":
                    tv.ime_delete(int(q.get("n", ["1"])[0])); return self._json({"ok": True})
                if p == "/api/btn":
                    return self._json({"ok": bool(tv.button(q.get("k", [""])[0]))})
                return self._json({"error": "unknown"}, 404)
            except Exception as e:
                return self._json({"error": str(e)}, 500)

        def do_POST(self):
            # Text travels in the body (never the URL) and is never logged: it may be a password.
            if urlparse(self.path).path != "/api/type":
                return self._json({"error": "unknown"}, 404)
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if not 0 < n <= 4096:
                    return self._json({"error": "bad length"}, 400)
                text = json.loads(self.rfile.read(n)).get("text", "")
                tv.type_text(str(text))
                return self._json({"ok": True})
            except Exception as e:
                return self._json({"error": str(e)}, 500)

        def log_message(self, *a):
            pass
    return H


def serve(state: dict, port: int, watch: bool = True):
    if not state.get("ip") or not state.get("client_key"):
        print("✗ Not paired yet. Run:  uv run tvcockpit.py --pair --ip <tv-ip>", file=sys.stderr)
        sys.exit(1)
    if not state.get("mac"):
        print("! No MAC saved — power-ON (Wake-on-LAN) will be disabled.", file=sys.stderr)
    tv = TVController(state)
    if watch:
        threading.Thread(target=home_watch, args=(state,), daemon=True).start()
    ip = lan_ip()
    url = f"http://{ip}:{port}/"
    srv = ThreadingHTTPServer(("0.0.0.0", port), build_handler(tv, state))
    print(f"\n  ┌─ 📺  TV COCKPIT — scan on your phone ─┐\n")
    print(f"  URL: {url}\n")
    try:
        import segno
        segno.make(url, error="m").terminal(compact=True)
    except Exception:
        pass
    print("\n  ⏹  Ctrl+C to stop.\n")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n  ✓ stopped\n")
    finally:
        srv.server_close()


def pair(state: dict, ip: str, mac: str, ps5_input: str):
    state["ip"] = ip
    if mac:
        state["mac"] = mac
    state["ps5_input"] = ps5_input
    save_state(state)
    if not tv_is_up(ip):
        print(f"✗ TV at {ip} is not answering on :3001.\n"
              f"  Turn the TV ON (home screen showing), same Wi-Fi, then re-run.", file=sys.stderr)
        sys.exit(2)
    tv = TVController(state)
    print("→ Connecting… ACCEPT THE PAIRING PROMPT ON THE TV with the remote (one time).")
    disc = tv.discover()
    save_state(state)  # client_key saved during connect
    apps = {}
    for w in WANTED_APPS:
        got = disc["apps"].get(w["key"], {})
        apps[w["key"]] = got
    state["apps"] = apps
    state["inputs"] = disc["inputs"]
    save_state(state)
    print("\n✓ Paired. Client key saved to state.json\n")
    print("Apps found on the TV:")
    for w in WANTED_APPS:
        g = apps[w["key"]]
        tick = "✓" if g.get("found") else "✗ NOT FOUND"
        print(f"   {tick}  {w['name']:<12} id={g.get('id')}")
    print("\nInputs:")
    for i in state["inputs"]:
        print(f"   • {i['label']:<16} id={i['id']}")
    print(f"\nPS5 button is wired to input: {ps5_input}")
    print("\nNow run:  uv run tvcockpit.py\n")


INPUT_GLOW = {"ps5": "#2b6fff", "other": "#6d757f", "settings": "#8e8e93"}


def render_assets(dock: list, inputs: list, app_dir: Path) -> None:
    """Pre-render everything expensive on the Mac, so the TV only composites finished images.

    Measured on the UR81: live gradients and blur glows dropped Cockpit to ~4 fps; crossfading
    and scaling plain images runs at ~56 fps. Writes tiles/<id>.png and bg/<id>.jpg.
    """
    from PIL import Image, ImageChops, ImageDraw, ImageFilter
    tiles, bgs = app_dir / "tiles", app_dir / "bg"
    tiles.mkdir(exist_ok=True)
    bgs.mkdir(exist_ok=True)
    S = 400  # tile pixels: shown at 200 CSS px, 2x for the 4K panel

    def rounded(im):
        big = Image.new("L", (S * 4, S * 4), 0)
        ImageDraw.Draw(big).rounded_rectangle([0, 0, S * 4 - 1, S * 4 - 1], radius=int(S * 4 * .22), fill=255)
        im = im.convert("RGBA").resize((S, S), Image.LANCZOS)
        im.putalpha(big.resize((S, S), Image.LANCZOS))  # corners baked in: no CSS clipping on the TV
        return im

    def tile(a):
        hd = HERE / "icons" / f"{a['key']}.png"  # 512 px official App Store icon
        if hd.is_file():
            im = Image.open(hd).convert("RGB")
            c = int(im.width * .07)  # trim the baked iOS bevel + rounding
            return rounded(im.crop((c, c, im.width - c, im.height - c)))
        im = Image.new("RGB", (S, S), a.get("color") or "#222222")  # fall back to the TV's own icon
        if a.get("icon"):
            ic = Image.open(app_dir / a["icon"]).convert("RGBA").resize((S, S), Image.LANCZOS)
            im.paste(ic, (0, 0), ic)
        return rounded(im)

    def backdrop(hexcolor, out):
        w, h = 480, 270  # render small, blur, upscale: smooth and fast
        rgb = tuple(int(hexcolor[i:i + 2], 16) for i in (1, 3, 5))
        glow = Image.new("RGB", (w, h), (0, 0, 0))
        d = ImageDraw.Draw(glow)
        d.ellipse([-130, -170, 290, 170], fill=rgb)                                # bloom behind clock + title
        d.ellipse([330, 140, 640, 420], fill=tuple(v // 4 for v in rgb))          # faint counter-light
        glow = glow.filter(ImageFilter.GaussianBlur(70))
        img = ImageChops.add(Image.new("RGB", (w, h), (5, 6, 10)),
                             ImageChops.multiply(glow, Image.new("RGB", (w, h), (100, 100, 100))))
        W, H = 960, 540  # half-res: the TV scales it 2x on the GPU (it's a blur, nothing is lost)
        img = img.resize((W, H), Image.BICUBIC)
        shade = Image.linear_gradient("L").resize((W, H)).point(lambda v: int(v * .6))
        img = Image.composite(Image.new("RGB", (W, H), (0, 0, 0)), img, shade)  # darker toward the dock
        noise = Image.effect_noise((W, H), 3).convert("RGB")
        img = ImageChops.add(img, noise, 1.0, -128)  # dither so the LED panel doesn't band
        img.save(out, quality=86, optimize=True)

    def with_shadow(im, pad=40):
        # soft drop shadow baked into the PNG: the TV never computes a blur
        size = (S + 2 * pad, S + 2 * pad)
        m = Image.new("L", size, 0)
        ImageDraw.Draw(m).rounded_rectangle([pad, pad + 18, pad + S, pad + 18 + S], radius=int(S * .22), fill=140)
        shadow = Image.new("RGBA", size, (0, 0, 0, 255))
        shadow.putalpha(m.filter(ImageFilter.GaussianBlur(22)))
        shadow.alpha_composite(im, (pad, pad))
        return shadow

    for a in dock:
        with_shadow(tile(a)).save(tiles / f"{a['id']}.png")
        backdrop(a["glow"], bgs / f"{a['id']}.jpg")
        a["tile"], a["bg"] = f"tiles/{a['id']}.png", f"bg/{a['id']}.jpg"
    for i in inputs:
        backdrop(INPUT_GLOW["ps5" if i["ps5"] else "other"], bgs / f"{i['id']}.jpg")
        i["bg"] = f"bg/{i['id']}.jpg"
    backdrop(INPUT_GLOW["settings"], bgs / "settings.jpg")


def sync_tv_app(state: dict):
    """READ-ONLY: copy the TV's launch points + icons into webos-app/ (apps.js, icons/).

    A Developer Mode app can't list installed apps itself, so the Mac bundles them in.
    Sends no launch/input/volume commands; nothing changes on screen.
    """
    import ssl
    import urllib.request
    app_dir = HERE / "webos-app"
    icon_dir = app_dir / "icons"
    icon_dir.mkdir(parents=True, exist_ok=True)
    tv = TVController(state)
    res = tv._retry(lambda: tv.app_ctl.request(
        "ssap://com.webos.applicationManager/listLaunchPoints", {}, block=True, timeout=20))
    pts = {p["id"]: p for p in res["payload"]["launchPoints"]}
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # the TV serves icons with a cert from LG's own CA

    def grab(p):
        try:
            with urllib.request.urlopen(p.get("largeIcon") or p.get("icon"), context=ctx, timeout=10) as r:
                (icon_dir / f"{p['id']}.png").write_bytes(r.read())
            return f"icons/{p['id']}.png"
        except Exception as e:
            print(f"  ! no icon for {p['id']}: {e}")
            return None

    titles = {pid: (p.get("title") or "").lower() for pid, p in pts.items()}

    def find(w):
        aid = (state.get("apps", {}).get(w["key"]) or {}).get("id")
        if aid in pts:
            return aid
        for pid, t in titles.items():  # exact title first: "YouTube", not "YouTube Kids"
            if t == w["name"].lower():
                return pid
        return next((pid for pid, t in titles.items() if any(m in t for m in w["match"])), None)

    dock = []
    for w in WANTED_APPS:
        aid = find(w)
        if not aid:
            print(f"  ! {w['name']} isn't installed on the TV, skipped")
            continue
        p = pts[aid]
        dock.append({"id": aid, "key": w["key"], "title": w["name"], "icon": grab(p), "glow": w["glow"],
                     "color": p.get("iconColor") or p.get("bgColor") or "#222222"})
        state.setdefault("apps", {})[w["key"]] = {"id": aid, "name": w["name"], "color": w["color"], "found": True}
    update_state(state, apps=state["apps"])  # the phone remote reads these ids too
    ps5 = "com.webos.app." + state.get("ps5_input", "HDMI_2").lower().replace("_", "")
    inputs = []
    for pid in sorted(pts):
        if pid.startswith("com.webos.app.hdmi"):
            p = pts[pid]
            inputs.append({"id": pid, "title": p.get("title") or pid, "port": "HDMI " + pid[-1],
                           "icon": grab(p), "ps5": pid == ps5})
    inputs.sort(key=lambda i: not i["ps5"])  # PS5 first
    render_assets(dock, inputs, app_dir)
    (app_dir / "apps.js").write_text(
        "window.TV = " + json.dumps({"dock": dock, "inputs": inputs}, indent=1) + ";\n")
    print(f"✓ synced {len(dock)} apps + {len(inputs)} inputs into webos-app/")
    for a in dock + inputs:
        print(f"   {a['id']:<22} {a['title']}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pair", action="store_true")
    ap.add_argument("--sync", action="store_true", help="read apps + icons from the TV into webos-app/")
    ap.add_argument("--type", nargs="?", const="", default=None, metavar="TEXT",
                    help="type TEXT into the focused TV field; no TEXT = hidden prompt (passwords)")
    ap.add_argument("--enter", action="store_true", help="press Enter on the TV keyboard (after --type)")
    ap.add_argument("--key", choices=sorted(TVController.BUTTONS), help="press a remote button")
    ap.add_argument("--ip", default=None)
    ap.add_argument("--mac", default=None, help="TV MAC for Wake-on-LAN (TV: Settings > General > About This TV)")
    ap.add_argument("--ps5-input", default="HDMI_2")
    ap.add_argument("--port", type=int, default=8795)
    ap.add_argument("--no-watch", action="store_true", help="serve the phone remote without the Home watcher")
    args = ap.parse_args()
    state = load_state()
    if args.pair:
        ip = args.ip or state.get("ip")
        if not ip:
            print("✗ need --ip on first pair", file=sys.stderr); sys.exit(1)
        pair(state, ip, args.mac, args.ps5_input)
    elif args.sync:
        sync_tv_app(state)
    elif args.type is not None or args.enter or args.key:
        tv = TVController(state)
        if args.key:
            tv.button(args.key)
        if args.type is not None:
            import getpass
            tv.type_text(args.type or getpass.getpass("Text to type on the TV (hidden): "))
        if args.enter:
            tv.ime_enter()
        print("✓ sent")
    else:
        serve(state, args.port, watch=not args.no_watch)


if __name__ == "__main__":
    main()
