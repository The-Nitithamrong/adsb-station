#!/usr/bin/env python3
"""home-panel — แอปสมาร์ตโฮมบนจอทัชติดผนัง (รันบน Pi#2 ข้าง Home Assistant). stdlib ล้วน.

จอ (Pi อีกตัวหลังจอ) เปิดเบราว์เซอร์เต็มจอมาที่ http://<ชื่อ Pi#2>.local:8090 อย่างเดียว ไม่ถือกุญแจอะไรเลย:
  - กุญแจ Home Assistant, ลิงก์ปฏิทิน, รหัส PIN อยู่ที่นี่ (/etc/home-panel.env) ไม่ถูกส่งไปที่จอ
  - จอสั่งได้เฉพาะอุปกรณ์ที่อยู่ใน /etc/home-panel.json · ประตูรั้วถาม PIN ทุกครั้ง ตรวจที่นี่ ไม่ใช่ที่จอ
  - ปฏิทิน กล้อง และบันทึกประตู ส่งให้เฉพาะตอนปลดล็อก และล็อกเองเมื่อไม่มีใครแตะ 5 นาที

    python3 server.py --demo        # ลองได้ทันทีด้วยข้อมูลสมมติ ไม่ต่อกับอะไรเลย (PIN 1234)
    python3 server.py --hash-pin    # สร้างบรรทัด PANEL_PIN_HASH สำหรับไฟล์ env
    python3 server.py               # ของจริง

env: HA_URL, HA_TOKEN, GCAL_ICS_URL, PANEL_PIN_HASH, PANEL_PORT(8090), PANEL_BIND(0.0.0.0),
     PANEL_CONFIG(/etc/home-panel.json), STATE_DIRECTORY(systemd ตั้งให้)
"""
import argparse
import datetime as dt
import getpass
import hashlib
import hmac
import ipaddress
import json
import math
import os
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "..", "shared", "pylib"))
import layout  # noqa: E402
import roster  # noqa: E402

TZ = roster.TZ
IDLE_S = 300                     # ไม่มีใครแตะนานเท่านี้ = ล็อก
HA_POLL_S = 5
VIEWER_S = 30                    # ไม่มีจอเปิดอยู่ = หยุดถาม HA (ไม่กินไฟเปล่า)
HA_STALE_S = 30
ICS_REFRESH_S = 900
FORECAST_S = 3600
SWITCHABLE = {"light", "switch", "fan", "input_boolean"}
STATIC = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8")}
CO2_HIGH, PM25_HIGH = 1000, 37.5
OFFLINE = {None, "unavailable", "unknown", ""}


def log(*a):
    print("home-panel:", *a, flush=True)


# ---------------- PIN + การปลดล็อก ----------------
def hash_pin(pin, salt=None, rounds=300_000):
    salt = salt or secrets.token_hex(16)
    return f"pbkdf2:{rounds}:{salt}:{hashlib.pbkdf2_hmac('sha256', pin.encode(), bytes.fromhex(salt), rounds).hex()}"


class Guard:
    """ตรวจ PIN (ผิด 5 ครั้ง = พัก 1 นาที แล้วนานขึ้นเรื่อยๆ) และจำว่าจอไหนปลดล็อกอยู่."""

    def __init__(self, pin_hash, clock=time.monotonic):
        self.pin_hash, self.clock, self.lock = pin_hash, clock, threading.Lock()
        self.fails, self.wait_until, self.sessions = 0, 0.0, {}

    def check(self, pin):
        """(ถูกไหม, ต้องรอกี่วินาที)."""
        with self.lock:                                  # ถือ lock ตลอด: ยิงพร้อมกันหลายเส้นก็นับครบ
            left = self.wait_until - self.clock()
            if left > 0:
                return False, math.ceil(left)
            ok = False
            if self.pin_hash and isinstance(pin, str) and 4 <= len(pin) <= 12 and pin.isascii() and pin.isdigit():
                try:
                    _, rounds, salt, _ = self.pin_hash.split(":")
                    ok = hmac.compare_digest(hash_pin(pin, salt, int(rounds)), self.pin_hash)
                except ValueError:
                    log("PANEL_PIN_HASH อ่านไม่ได้ — สร้างใหม่ด้วย --hash-pin")
            if ok:
                self.fails = 0
                return True, 0
            self.fails += 1
            if self.fails % 5 == 0:
                self.wait_until = self.clock() + min(900, 60 * 2 ** (self.fails // 5 - 1))
            return False, max(0, math.ceil(self.wait_until - self.clock()))

    def open(self):
        with self.lock:
            now = self.clock()
            self.sessions = {k: v for k, v in self.sessions.items() if now - v < IDLE_S}
            token = secrets.token_urlsafe(32)
            self.sessions[token] = now
            return token

    def is_open(self, token, touch=False):
        with self.lock:
            seen = self.sessions.get(token)
            if seen is None or self.clock() - seen >= IDLE_S:
                self.sessions.pop(token, None)
                return False
            if touch:
                self.sessions[token] = self.clock()
            return True

    def close(self, token):
        with self.lock:
            self.sessions.pop(token, None)


# ---------------- Home Assistant ----------------
class HomeAssistant:
    def __init__(self, url, token):
        self.url, self.token = url.rstrip("/"), token

    def call(self, path, body=None, raw=False, timeout=8):
        req = urllib.request.Request(self.url + path, None if body is None else json.dumps(body).encode(),
                                     {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read(8_000_000)
            return (data, r.headers.get_content_type()) if raw else json.loads(data)

    def states(self):
        return {s["entity_id"]: s for s in self.call("/api/states")}

    def service(self, domain, name, entity):
        self.call(f"/api/services/{domain}/{name}", {"entity_id": entity})

    def camera(self, entity):
        return self.call(f"/api/camera_proxy/{urllib.parse.quote(entity)}", raw=True)

    def forecast(self, entity):
        r = self.call("/api/services/weather/get_forecasts?return_response", {"entity_id": entity, "type": "daily"})
        return r["service_response"][entity]["forecast"][0]


# ---------------- ตั้งค่า ----------------
def check_config(c):
    """จับที่ผิดตั้งแต่เปิดเครื่อง ดีกว่าไปพังตอนกดปุ่ม. คืน error เป็นข้อความเดียวรวมทุกข้อ."""
    bad = []
    for r in c.get("rooms", []):
        for i in r.get("items", []):
            if i.get("entity", "").split(".")[0] not in SWITCHABLE:
                bad.append(f"rooms: {i.get('entity')!r} ต้องเป็น {', '.join(sorted(SWITCHABLE))} (ประตูใส่ใน gate เท่านั้น)")
    if len(c.get("rooms", [])) > 6 or any(len(r.get("items", [])) > 3 for r in c.get("rooms", [])):
        bad.append("rooms: ใส่ได้ 6 ห้อง ห้องละ 3 อย่าง (มากกว่านี้ปุ่มจะเล็กเกินกด)")
    known = {i["entity"] for r in c.get("rooms", []) for i in r.get("items", []) if "entity" in i}
    bad += [f"quick: {q!r} ไม่อยู่ใน rooms" for q in c.get("quick", []) if q not in known]
    g = c.get("gate") or {}
    if g.get("cover") and not g["cover"].startswith("cover."):
        bad.append("gate.cover: ต้องเป็น cover.*")
    if g.get("camera") and not g["camera"].startswith("camera."):
        bad.append("gate.camera: ต้องเป็น camera.*")
    if bad:
        raise ValueError("home-panel.json: " + " | ".join(bad))
    return c


# ---------------- ข้อมูลทั้งหมดของแอป ----------------
class Panel:
    def __init__(self, config, ha, guard, fetch_ics, state_dir=None, now=None, fetch_json=None):
        self.c, self.ha, self.guard, self.fetch_ics = check_config(config), ha, guard, fetch_ics
        self.now = now or (lambda: dt.datetime.now(TZ))
        self.fetch_json = fetch_json or self._get_json
        self.cache = os.path.join(state_dir, "calendar.ics") if state_dir else None
        self.states, self.states_at, self.seen_at = {}, 0.0, 0.0
        self.events, self.events_at, self.high_low = None, None, None
        self.planes, self.wake, self.items = [], threading.Event(), {}
        for ri, r in enumerate(self.c.get("rooms", [])):
            for n, i in enumerate(r["items"]):
                self.items[f"{ri}-{n}"] = i["entity"]
        self._load_cache()

    # ---- ปฏิทิน ----
    def _load_cache(self):
        """ไฟดับแล้วเน็ตยังไม่มา ก็ยังมีปฏิทินล่าสุดให้ดู."""
        try:
            with open(self.cache, encoding="utf-8") as f:
                self.events = roster.parse_ics(f.read())
            self.events_at = dt.datetime.fromtimestamp(os.path.getmtime(self.cache), TZ)
        except (OSError, TypeError, ValueError):
            pass

    def refresh_calendar(self):
        try:
            text = self.fetch_ics()
            self.events = roster.parse_ics(text)
        except Exception as e:                            # noqa: BLE001 — ข้อมูลเดิมยังใช้ได้ ห้ามล้ม
            log("ดึงปฏิทินไม่ได้ ใช้ของเดิม:", type(e).__name__)      # ไม่พิมพ์ e: ข้อความอาจมีลิงก์ลับ
            return False
        self.events_at = self.now()
        if self.cache:
            tmp = self.cache + ".tmp"
            try:
                with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
                    f.write(text)
                os.replace(tmp, self.cache)
            except OSError as e:
                log("เก็บปฏิทินสำรองไม่ได้:", e)
        return True

    def span(self, a, b):
        return roster.build_items(self.events or [], layout.midnight(a, TZ), layout.midnight(b, TZ))

    def calendar(self, view, start):
        today = self.now().date()
        if view == "month":
            a, b = layout.month_range(start.year, start.month)
            items = self.span(a, b)
            out = layout.month(items, start.year, start.month, today)
        else:
            items = self.span(start, start + dt.timedelta(days=7))
            out = layout.week(items, start, today, TZ)
        out["details"] = [{"title": i["title"], "lines": layout.details(i)} for i in items]
        return out

    # ---- Home Assistant ----
    def refresh_states(self):
        try:
            self.states = self.ha.states()
            self.states_at = time.monotonic()
            return True
        except Exception as e:                            # noqa: BLE001
            log("Home Assistant ไม่ตอบ:", type(e).__name__)
            return False

    def refresh_forecast(self):
        try:
            f = self.ha.forecast(self.c["weather"])
            self.high_low = [f.get("templow"), f.get("temperature")]
        except Exception as e:                            # noqa: BLE001
            log("พยากรณ์อากาศไม่ได้:", type(e).__name__)

    def ha_ok(self):
        return bool(self.states_at) and time.monotonic() - self.states_at < HA_STALE_S

    def value(self, entity):
        s = self.states.get(entity) if entity else None
        return None if s is None or s.get("state") in OFFLINE else s["state"]

    def number(self, entity, digits=0):
        try:
            v = float(self.value(entity))
            return None if not math.isfinite(v) else round(v, digits) if digits else round(v)
        except (TypeError, ValueError):
            return None

    def word(self, entity):
        v = self.value(entity)
        return "No signal" if v is None else "OK" if v.lower() == "ok" else v[:1].upper() + v[1:]

    def since(self, entity):
        try:
            t = dt.datetime.fromisoformat(self.states[entity]["last_changed"]).astimezone(TZ)
        except (KeyError, TypeError, ValueError):
            return ""
        return layout.hm(t) if t.date() == self.now().date() else layout.short(t.date())

    def switch(self, item, on):
        entity = self.items[item]                         # KeyError = ไม่อยู่ในรายการ → 404
        self.ha.service("homeassistant", "turn_on" if on else "turn_off", entity)
        self.wake.set()

    def all_off(self):
        """ปิดทั้งบ้าน = เฉพาะไฟและพัดลมในรายการ · ปลั๊ก/สวิตช์อื่นไม่แตะ (อาจเป็นตู้เย็นหรือเราเตอร์)."""
        for e in self.items.values():
            if e.split(".")[0] in ("light", "fan") and self.value(e) == "on":
                self.ha.service("homeassistant", "turn_off", e)
        self.wake.set()

    # ---- เครื่องบิน ----
    @staticmethod
    def _get_json(url):
        with urllib.request.urlopen(url, timeout=4) as r:
            return json.loads(r.read(4_000_000))

    def refresh_planes(self):
        """อ่าน aircraft.json แบบ dump1090/readsb ถ้าตั้ง sky.aircraft_url ไว้."""
        sky = self.c.get("sky") or {}
        if not sky.get("aircraft_url") or not sky.get("home"):
            return
        try:
            la0, lo0 = sky["home"]
            out = []
            for p in self.fetch_json(sky["aircraft_url"]).get("aircraft", []):
                if not isinstance(p.get("lat"), (int, float)) or not isinstance(p.get("lon"), (int, float)):
                    continue
                y = (p["lat"] - la0) * 60
                x = (p["lon"] - lo0) * 60 * math.cos(math.radians(la0))
                nm = math.hypot(x, y)
                alt = p.get("alt_baro", p.get("altitude"))
                if nm > 60 or alt == "ground":
                    continue
                rate = p.get("baro_rate", p.get("vert_rate")) or 0
                out.append({"name": str(p.get("flight") or p.get("hex", "")).strip()[:8], "x": round(x, 1),
                            "y": round(y, 1), "nm": round(nm), "alt": alt if isinstance(alt, (int, float)) else None,
                            "track": p.get("track") or 0,
                            "doing": "Descending" if rate < -300 else "Climbing" if rate > 300 else "Level"})
            self.planes = sorted(out, key=lambda q: q["nm"])[:25]
        except Exception as e:                            # noqa: BLE001
            self.planes = []
            log("อ่านเครื่องบินไม่ได้:", type(e).__name__)

    # ---- สิ่งที่ส่งให้จอ ----
    def air(self):
        out = []
        for a in self.c.get("air", []):
            co2, pm = self.number(a.get("co2")), self.number(a.get("pm25"))
            t, h = self.number(a.get("temperature"), 1), self.number(a.get("humidity"))
            empty = t is None and h is None and co2 is None and pm is None
            todo = "No reading" if empty else "Stuffy, open a door" if (co2 or 0) >= CO2_HIGH else \
                "Dusty, keep windows shut" if (pm or 0) > PM25_HIGH else "Fine"
            out.append({"room": a["room"], "t": t, "h": h, "co2": co2, "pm25": pm, "do": todo,
                        "warn": todo not in ("Fine", "No reading")})
        return out

    def view(self, unlocked):
        now, c = self.now(), self.c
        rooms = []
        for ri, r in enumerate(c.get("rooms", [])):
            its = []
            for n, i in enumerate(r["items"]):
                v = self.value(i["entity"])
                its.append({"id": f"{ri}-{n}", "name": i["name"], "on": v == "on", "ok": v is not None and self.ha_ok(),
                            "light": i["entity"].startswith("light."), "quick": i["entity"] in c.get("quick", [])})
            rooms.append({"name": r["name"], "items": its})
        w = self.states.get(c.get("weather") or "", {})
        sky = c.get("sky") or {}
        system = [{"name": s["name"], "ok": self.value(s["entity"]) in s.get("ok", ["on", "ok", "online", "home"]),
                   "text": self.word(s["entity"])} for s in c.get("system", [])]
        out = {"now": now.isoformat(), "date": f"{layout.day_name(now.date())} {now.day} {layout.MONTHS[now.month - 1]}",
               "night": not 6 <= now.hour < 18, "unlocked": unlocked, "has_pin": bool(self.guard.pin_hash),
               "ha_ok": self.ha_ok(), "idle_s": IDLE_S, "rooms": rooms, "air": self.air(),
               "weather": {"text": (w.get("state") or "").replace("partlycloudy", "partly cloudy").replace("-", " "),
                           "t": (w.get("attributes") or {}).get("temperature"), "range": self.high_low},
               "sky": {"flight": self.value(sky.get("flight")), "eta": self.number(sky.get("eta")),
                       "nm": self.number(sky.get("distance")), "count": self.number(sky.get("count")),
                       "map": bool(sky.get("aircraft_url") and sky.get("home")), "planes": self.planes},
               "system": system, "gate_set": bool(c.get("gate"))}
        cal = self.events_at
        out["system"].append({"name": "Calendar", "ok": bool(cal) and now - cal < dt.timedelta(hours=2),
                              "text": f"Updated {layout.hm(cal) if cal.date() == now.date() else layout.short(cal.date())}"
                              if cal else "Not connected"})
        if unlocked:
            today = now.date()
            items = self.span(today, today + dt.timedelta(days=15))
            out["next"] = layout.upcoming(items, now) if self.events is not None else None
            out["has_calendar"] = self.events is not None
            out["strip"] = [{"name": "Today" if r["today"] else f"{r['name'][:3]} {r['n']}", "chips": self._chips(items, r)}
                            for r in layout.week(items, today, today, TZ)["rows"]]
            g = c.get("gate") or {}
            out["gate"] = {"cover": bool(g.get("cover")), "state": self.value(g.get("cover")) or "No signal",
                           "camera": bool(g.get("camera")),
                           "events": [{"name": e["name"], "text": self.word(e["entity"]),
                                       "at": self.since(e["entity"])} for e in g.get("events", [])]}
        return out

    @staticmethod
    def _chips(items, row):
        out, seen = [], set()
        if row["tag"]:
            out.append({"kind": "sign", "text": row["tag"]["t2"]})
        for b in row["blocks"]:
            if b["id"] in seen:
                continue
            seen.add(b["id"])
            out.append({"kind": "trip" if items[b["id"]]["kind"] == "trip" else b["kind"], "text": items[b["id"]]["title"]})
        return out[:3]

    # ---- งานเบื้องหลัง ----
    def loop(self):
        cal = fc = 0.0
        while True:
            now = time.monotonic()
            if now >= cal:
                cal = now + (ICS_REFRESH_S if self.refresh_calendar() else 60)
            if now - self.seen_at < VIEWER_S:
                self.refresh_states()
                self.refresh_planes()
                if self.c.get("weather") and now >= fc:
                    self.refresh_forecast()
                    fc = now + FORECAST_S
            self.wake.wait(HA_POLL_S)
            if self.wake.is_set():
                self.wake.clear()
                time.sleep(.3)                            # ให้ HA เปลี่ยนสถานะก่อนถามซ้ำ


# ---------------- HTTP ----------------
def host_ok(host):
    """กัน DNS rebinding: รับเฉพาะเลข IP, localhost และชื่อ .local ในบ้าน."""
    name = urllib.parse.urlsplit("//" + (host or "")).hostname or ""
    if name == "localhost" or name.endswith(".local"):
        return True
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


class Handler(BaseHTTPRequestHandler):
    panel = None
    server_version, sys_version = "home-panel", ""
    timeout = 20

    def _send(self, code, body=b"", kind="application/json; charset=utf-8", cookie=None):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                     ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"),
                     ("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                                 "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")):
            self.send_header(k, v)
        if cookie is not None:
            self.send_header("Set-Cookie", f"panel={cookie}; Path=/; HttpOnly; SameSite=Strict" + ("" if cookie else "; Max-Age=0"))
        self.end_headers()
        self.wfile.write(body)

    def _token(self):
        try:
            m = SimpleCookie(self.headers.get("Cookie", "")).get("panel")
        except CookieError:
            return ""
        return m.value if m else ""

    def do_GET(self):
        if not host_ok(self.headers.get("Host")):
            return self._send(421, {"error": "unknown host"})
        url, p = urllib.parse.urlsplit(self.path), self.panel
        if url.path in STATIC:
            name, kind = STATIC[url.path]
            with open(os.path.join(HERE, "static", name), "rb") as f:
                return self._send(200, f.read(), kind)
        is_open = p.guard.is_open(self._token())
        if url.path == "/api/state":
            first = time.monotonic() - p.seen_at > VIEWER_S
            p.seen_at = time.monotonic()
            if first:
                p.wake.set()
            return self._send(200, p.view(is_open))
        if url.path not in ("/api/calendar", "/api/camera"):
            return self._send(404, {"error": "not found"})
        if not is_open:
            return self._send(403, {"error": "locked"})
        if url.path == "/api/camera":
            cam = (p.c.get("gate") or {}).get("camera")
            if not cam:
                return self._send(404, {"error": "no camera"})
            try:
                data, kind = p.ha.camera(cam)
            except Exception:                             # noqa: BLE001
                return self._send(502, {"error": "camera did not answer"})
            return self._send(200, data, kind) if kind in ("image/jpeg", "image/png") else self._send(502, {"error": "not a picture"})
        q = urllib.parse.parse_qs(url.query)
        try:
            start = dt.date.fromisoformat(q["start"][0])
            view = q["view"][0]
            if view not in ("week", "month") or abs((start - p.now().date()).days) > 800:
                raise ValueError
        except (KeyError, ValueError):
            return self._send(400, {"error": "bad date"})
        return self._send(200, p.calendar(view, start))

    def do_POST(self):
        p, host = self.panel, self.headers.get("Host")
        try:
            size = int(self.headers.get("Content-Length", ""))
        except ValueError:
            size = -1
        # อ่านให้หมดก่อนตอบเสมอ: ปิดสายทั้งที่ยังมีข้อมูลค้าง อีกฝั่งจะเห็นเป็นสายหลุดแทนคำตอบ
        raw = self.rfile.read(size) if 0 <= size <= 65536 else b""
        # คำสั่งต้องมาจากหน้าของเราเอง ไม่ใช่เว็บอื่นที่เปิดในบ้าน
        if not host_ok(host) or self.headers.get("Origin") != f"http://{host}" or \
                self.headers.get_content_type() != "application/json":
            return self._send(403, {"error": "not allowed"})
        try:
            if not 0 <= size <= 2000:
                raise ValueError
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self._send(400, {"error": "bad request"})
        token, path = self._token(), self.path
        is_open = p.guard.is_open(token, touch=True)
        try:
            if path == "/api/touch":
                return self._send(200, {"unlocked": is_open})
            if path == "/api/lock":
                p.guard.close(token)
                return self._send(200, {"unlocked": False}, cookie="")
            if path == "/api/unlock":
                ok, wait = p.guard.check(body.get("pin"))
                if not ok:
                    return self._send(429 if wait else 401, {"error": "wrong pin", "wait": wait})
                return self._send(200, {"unlocked": True}, cookie=p.guard.open())
            if path == "/api/switch":
                if not isinstance(body.get("on"), bool) or not isinstance(body.get("id"), str):
                    return self._send(400, {"error": "bad request"})
                if body["id"] not in p.items:
                    return self._send(404, {"error": "not in the list"})
                p.switch(body["id"], body["on"])
                return self._send(200, {"ok": True})
            if path == "/api/all-off":
                p.all_off()
                return self._send(200, {"ok": True})
            if path == "/api/gate":
                cover = (p.c.get("gate") or {}).get("cover")
                if not cover or body.get("do") not in ("open", "close"):
                    return self._send(404, {"error": "no gate"})
                if not is_open:
                    return self._send(403, {"error": "locked"})
                ok, wait = p.guard.check(body.get("pin"))
                if not ok:
                    return self._send(429 if wait else 401, {"error": "wrong pin", "wait": wait})
                p.ha.service("cover", f"{body['do']}_cover", cover)
                p.wake.set()
                log("ประตูรั้ว:", body["do"])
                return self._send(200, {"ok": True})
        except Exception as e:                            # noqa: BLE001
            log("คำสั่งไม่สำเร็จ:", path, type(e).__name__)
            return self._send(502, {"error": "Home Assistant did not answer"})
        return self._send(404, {"error": "not found"})

    def log_message(self, *a):
        pass


def make_server(panel, bind, port):
    srv = ThreadingHTTPServer((bind, port), type("H", (Handler,), {"panel": panel}))
    srv.daemon_threads = True
    return srv


def fetch_url(url):
    def get():
        req = urllib.request.Request(url, headers={"User-Agent": "home-panel/1"})
        with urllib.request.urlopen(req, timeout=25) as r:
            return r.read(20_000_000).decode("utf-8", "replace")
    return get


def main():
    ap = argparse.ArgumentParser(description="Smart home app for a wall touchscreen")
    ap.add_argument("--demo", action="store_true", help="invented data, connects to nothing, PIN 1234")
    ap.add_argument("--hash-pin", action="store_true", help="print the PANEL_PIN_HASH line")
    a = ap.parse_args()
    env = os.environ
    port = int(env.get("PANEL_PORT", "8090"))
    if a.hash_pin:
        pin = getpass.getpass("New PIN (4-12 digits): ")
        if not (4 <= len(pin) <= 12 and pin.isascii() and pin.isdigit()) or pin != getpass.getpass("Again: "):
            sys.exit("PIN ต้องเป็นตัวเลข 4-12 ตัว และพิมพ์ตรงกันสองครั้ง")
        print("PANEL_PIN_HASH=" + hash_pin(pin))
        return
    if a.demo:
        import demo
        panel, bind = demo.make_panel(), env.get("PANEL_BIND", "127.0.0.1")
    else:
        missing = [k for k in ("HA_URL", "HA_TOKEN", "GCAL_ICS_URL", "PANEL_PIN_HASH") if not env.get(k)]
        if missing:
            sys.exit("ยังไม่ได้ตั้งใน /etc/home-panel.env: " + ", ".join(missing))
        with open(env.get("PANEL_CONFIG", "/etc/home-panel.json"), encoding="utf-8") as f:
            config = json.load(f)
        panel = Panel(config, HomeAssistant(env["HA_URL"], env["HA_TOKEN"]), Guard(env["PANEL_PIN_HASH"]),
                      fetch_url(env["GCAL_ICS_URL"]), env.get("STATE_DIRECTORY"))
        bind = env.get("PANEL_BIND", "0.0.0.0")
    threading.Thread(target=panel.loop, daemon=True).start()
    srv = make_server(panel, bind, port)
    log(f"http://{'127.0.0.1' if bind == '0.0.0.0' else bind}:{port}" + ("  (demo, PIN 1234)" if a.demo else ""))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
