"""demo.py — บ้านสมมติทั้งหลังสำหรับลองแอปและทดสอบ. เลขเที่ยว TG9xxx ไม่มีจริง ไม่ต่อกับอะไรเลย."""
import datetime as dt
import json
import os

import roster
import server

TZ = roster.TZ
HERE = os.path.dirname(os.path.abspath(__file__))


def _ev(n, title, a, b, desc=""):
    def z(x):
        return x.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return (f"BEGIN:VEVENT\nUID:demo{n}\nDTSTART:{z(a)}\nDTEND:{z(b)}\nSUMMARY:{title}\n"
            f"DESCRIPTION:{desc}\nEND:VEVENT\n")


def ics(today):
    """ตารางสมมติรอบๆ วันนี้: บินหลังเที่ยงคืน, ไปกลับวันเดียว, ข้ามเดือน, Standby, Reserve, กิจกรรม."""
    def t(day, h, m=0):
        return dt.datetime.combine(today + dt.timedelta(days=day), dt.time(h, m), TZ)

    def leg(no, a, b, s, e, dep, arr, sign=""):
        return (f"✈ TG{no} {a}→{b}", s, e, f"Departure: {dep}L {a}\\nArrival: {arr}L {b}" + (f"\\nSign-in: {sign}L {a}" if sign else ""))
    rows = [leg(9001, "BKK", "NRT", t(1, 0, 30), t(1, 6, 15), "00:30", "08:15", "22:30"),
            leg(9002, "NRT", "BKK", t(2, 15), t(2, 21, 40), "17:00", "21:40", "15:15"),
            leg(9011, "BKK", "SIN", t(4, 8), t(4, 10, 25), "08:00", "11:25", "06:20"),
            leg(9012, "SIN", "BKK", t(4, 11, 40), t(4, 14, 5), "12:40", "14:05"),
            ("Family lunch", t(5, 11), t(5, 13, 30)), ("Standby", t(6, 10), t(6, 18)),
            leg(9031, "BKK", "LHR", t(9, 0, 55), t(9, 13, 40), "00:55", "06:40", "23:05"),
            leg(9032, "LHR", "BKK", t(11, 18, 30), t(12, 6, 10), "11:30", "06:10", "10:00"),
            ("RESERVE", t(14, 6), t(14, 14)), ("Air-con service", t(16, 10), t(16, 12)),
            leg(9041, "BKK", "CTS", t(19, 23, 45), t(20, 6), "23:45", "08:00", "22:00"),
            leg(9042, "CTS", "BKK", t(21, 10), t(21, 16, 45), "12:00", "16:45", "10:30"),
            ("RESERVE", t(-3, 6), t(-3, 14)),
            leg(9021, "BKK", "HKG", t(-7, 9), t(-7, 11, 50), "09:00", "12:50", "07:30"),
            leg(9022, "HKG", "BKK", t(-7, 13, 10), t(-7, 16), "14:10", "16:00")]
    return "BEGIN:VCALENDAR\n" + "".join(_ev(n, *r) for n, r in enumerate(rows)) + "END:VCALENDAR\n"


class FakeHome:
    """แทน Home Assistant: จำสถานะไว้ในหน่วยความจำ และจดทุกคำสั่งที่ได้รับ."""

    def __init__(self, config, now=None):
        self.calls, now = [], (now or dt.datetime.now(TZ)).isoformat()
        self.s = {}

        def put(e, v, **a):
            self.s[e] = {"entity_id": e, "state": str(v), "attributes": a, "last_changed": now}
        for r in config["rooms"]:
            for n, i in enumerate(r["items"]):
                put(i["entity"], "on" if r["name"] in ("Living room", "Study") and n == 0 else "off")
        for a, v in zip(config["air"], ((26.4, 58, 720, 11), (27.1, 61, 690, 13), (25.2, 54, 1240, 9),
                                        (25.8, 56, 810, 8), (25.9, 57, 780, 8)), strict=True):
            for k, x in zip(("temperature", "humidity", "co2", "pm25"), v, strict=True):
                put(a[k], x)
        put(config["weather"], "partlycloudy", temperature=29)
        put(config["gate"]["cover"], "closed")
        for e, v in zip(config["gate"]["events"], ("Family car", "Someone we know", "Unknown car"), strict=True):
            put(e["entity"], v)
        for s in config["system"]:
            put(s["entity"], s["ok"][0])
        for k, v in (("flight", "TG9107"), ("eta", 12), ("distance", 34), ("count", 41)):
            put(config["sky"][k], v)

    def states(self):
        return dict(self.s)

    def service(self, domain, name, entity):
        self.calls.append((domain, name, entity))
        self.s[entity] = {**self.s[entity], "state": {"turn_on": "on", "turn_off": "off", "open_cover": "open",
                                                      "close_cover": "closed"}[name]}

    def camera(self, entity):
        raise OSError("demo has no camera")

    def forecast(self, entity):
        return {"templow": 24, "temperature": 34}


def planes(_url):
    pts = ((-9, 11, "TG9007", 8200, -900, 200), (12, 5, "TG9033", 11500, 1400, 95), (-22, -14, "DEMO21", 36000, 0, 310),
           (27, -20, "DEMO15", 24000, 0, 20))
    return {"aircraft": [{"flight": n, "lat": y / 60, "lon": x / 60, "alt_baro": alt, "baro_rate": r, "track": tr}
                         for x, y, n, alt, r, tr in pts]}


def make_panel(now=None):
    with open(os.path.join(HERE, "config.example.json"), encoding="utf-8") as f:
        config = json.load(f)
    config["sky"].update(aircraft_url="demo", home=[0, 0])
    now = now or (lambda: dt.datetime.now(TZ))
    p = server.Panel(config, FakeHome(config, now() - dt.timedelta(minutes=27)), server.Guard(server.hash_pin("1234", rounds=1000)),
                     lambda: ics(now().date()), now=now, fetch_json=planes)
    p.refresh_calendar()
    p.refresh_states()
    p.refresh_forecast()
    p.refresh_planes()
    return p
