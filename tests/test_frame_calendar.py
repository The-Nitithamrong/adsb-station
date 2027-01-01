"""ทดสอบ frame/ กับ The Frame จำลอง: REST :8001 + websocket เข้ารหัส :8002 + ช่องรับไฟล์ บน 127.0.0.x จริง
และใช้ไลบรารี samsungtvws ตัวจริง — จำลองเฉพาะฝั่งทีวี. ตารางบินทั้งหมดในไฟล์นี้แต่งขึ้น.

    pip install -r frame/requirements.txt && python3 -m unittest tests.test_frame_calendar -v
"""
import base64, datetime as dt, hashlib, io, json, os, shutil, socket, ssl, struct, subprocess, sys, tempfile, threading, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "frame"))
try:
    import samsungtvws  # noqa: F401
    from PIL import Image
    import dateutil  # noqa: F401
except ImportError as e:
    raise unittest.SkipTest(f"ต้องมี frame/requirements.txt ({e.name})") from e
import draw, frame_calendar as fc, frame_roster as roster, tv  # noqa: E402

TZ = roster.TZ


def ics(*evs):
    out = ["BEGIN:VCALENDAR"]
    for n, (summary, a, b, extra) in enumerate(evs):
        typ = ";VALUE=DATE" if len(a) == 8 else "" if a.endswith("Z") else ";TZID=Asia/Bangkok"
        out += ["BEGIN:VEVENT", f"UID:{n}", f"DTSTART{typ}:{a}", f"DTEND{typ}:{b}", f"SUMMARY:{summary}", *extra, "END:VEVENT"]
    return "\r\n".join([*out, "END:VCALENDAR"])


def sign(t):
    return [f"DESCRIPTION:Acting: FC\\nSign-in: {t}L BKK\\n77B"]


OUT = ("✈ TG901 BKK→NRT", "20270313T000500", "20270313T060000", sign("22:20"))
BACK = ("✈ TG902 NRT→BKK", "20270315T100000", "20270315T165000", [])


def items(*evs, a=dt.date(2027, 2, 28), b=dt.date(2027, 4, 3)):
    return roster.load(ics(*evs), a, b)[0]


class Roster(unittest.TestCase):
    def test_flight_after_midnight_marks_evening_before(self):
        (t,) = items(OUT, BACK)
        self.assertEqual((t.label, t.first, t.last), ("Tokyo Narita", dt.date(2027, 3, 12), dt.date(2027, 3, 15)))
        self.assertEqual(t.signin_day, dt.date(2027, 3, 12))
        self.assertEqual(t.notes, {dt.date(2027, 3, 12): "Sign-in 22:20", dt.date(2027, 3, 13): "TG901 dep 00:05",
                                   dt.date(2027, 3, 15): "TG902 arr 16:50"})

    def test_missing_signin_is_estimated_not_blank(self):
        (t,) = items((*OUT[:3], []), BACK)
        self.assertEqual(t.notes[dt.date(2027, 3, 12)], "Sign-in ~22:20")

    def test_turnaround_is_one_bar(self):
        (t,) = items(("✈ TG903 BKK→SIN", "20270311T080000", "20270311T102500", sign("06:15")),
                     ("✈ TG904 SIN→BKK", "20270311T113000", "20270311T135500", []))
        self.assertEqual((t.first, t.last, t.notes), (dt.date(2027, 3, 11),) * 2 + ({dt.date(2027, 3, 11): "dep 08:00 · arr 13:55"},))

    def test_utc_times_as_google_sends_them(self):
        (t,) = items(("✈ TG901 BKK→NRT", "20270312T170500Z", "20270312T230000Z", sign("22:20")), BACK)
        self.assertEqual(t.notes[dt.date(2027, 3, 13)], "TG901 dep 00:05")

    def test_return_not_published_is_said(self):
        (t,) = items(OUT)
        self.assertIn("no return yet", t.notes[dt.date(2027, 3, 13)])

    def test_two_trips_same_day_stay_apart(self):
        a, b = items(OUT, BACK, ("✈ TG905 BKK→SIN", "20270315T233000", "20270316T020000", sign("21:45")))
        self.assertEqual((a.last, b.first), (dt.date(2027, 3, 15),) * 2)

    def test_lost_return_does_not_join_next_month(self):
        self.assertEqual(len(items(OUT, ("✈ TG902 NRT→BKK", "20270330T100000", "20270330T165000", []))), 2)

    def test_duty_and_other(self):
        got = items(("Standby", "20270301T100000", "20270301T180000", []), ("RESERVE", "20270302T060000", "20270302T140000", []),
                    ("ประชุม\\, ใหญ่", "20270303T100000", "20270303T110000", []), ("วันหยุด", "20270304", "20270306", []),
                    ("หมอ", "20270307T100000", "20270307T110000", ["CLASS:PRIVATE"]),
                    ("ยกเลิก", "20270308T100000", "20270308T110000", ["STATUS:CANCELLED"]))
        self.assertEqual([(i.kind, i.label) for i in got], [("standby", "Standby"), ("reserve", "Reserve"),
                                                            ("other", "ประชุม, ใหญ่"), ("other", "วันหยุด"), ("other", "Busy")])
        self.assertEqual((got[3].first, got[3].last), (dt.date(2027, 3, 4), dt.date(2027, 3, 5)))

    def test_ends_at_midnight_leaves_next_day_blank(self):
        (i,) = items(("งาน", "20270301T180000", "20270302T000000", []))
        self.assertEqual(i.last, dt.date(2027, 3, 1))

    def test_repeats_exceptions_and_moves(self):
        text = ics(("เปียโน", "20270302T170000", "20270302T180000",
                    ["RRULE:FREQ=WEEKLY;UNTIL=20270323T100000Z", "EXDATE;TZID=Asia/Bangkok:20270309T170000"]))
        text = text.replace("END:VCALENDAR", "BEGIN:VEVENT\r\nUID:0\r\nRECURRENCE-ID;TZID=Asia/Bangkok:20270316T170000\r\n"
                            "DTSTART;TZID=Asia/Bangkok:20270317T170000\r\nDTEND;TZID=Asia/Bangkok:20270317T180000\r\n"
                            "SUMMARY:เปียโน\r\nEND:VEVENT\r\nEND:VCALENDAR")
        got = roster.load(text, dt.date(2027, 2, 28), dt.date(2027, 4, 3))[0]
        self.assertEqual([i.first.day for i in got], [2, 17, 23])

    def test_all_day_repeat(self):
        got = items(("วันเกิด", "20200310", "20200311", ["RRULE:FREQ=YEARLY"]))
        self.assertEqual([i.first for i in got], [dt.date(2027, 3, 10)])

    def test_alarm_text_does_not_replace_description(self):
        alarm = [*sign("22:20"), "BEGIN:VALARM", "DESCRIPTION:This is a reminder", "END:VALARM"]
        self.assertEqual(items((*OUT[:3], alarm), BACK)[0].notes[dt.date(2027, 3, 12)], "Sign-in 22:20")

    def test_bad_files_raise(self):
        for text in ("<html>Sign in</html>", ics(OUT)[:-20], ics(OUT).replace("20270313T000500", "garbage")):
            with self.assertRaises(ValueError):
                roster.load(text, dt.date(2027, 3, 1), dt.date(2027, 3, 31))


class Draw(unittest.TestCase):
    def test_always_a_week_ahead_and_never_over_six_rows(self):
        day = dt.date(2026, 1, 1)
        while day.year < 2029:
            w, (a, b) = draw.weeks(day), draw.span(day)
            self.assertLessEqual(len(w), 6)
            self.assertTrue(a <= day and b >= day + dt.timedelta(days=7), day)
            day += dt.timedelta(days=1)

    def test_flight_never_hidden_when_day_is_full(self):
        busy = [(f"งาน {h}", f"20270313T{h}0000", f"20270313T{h}3000", []) for h in (10, 11, 12)]
        rows = draw.lanes(items(OUT, BACK, *busy), dt.date(2027, 3, 7))
        self.assertEqual(rows[0][0].kind, "flight")
        self.assertEqual(sum(len(r) for r in rows), 4)

    def test_size_and_emoji(self):
        im = draw.render(items(OUT, BACK, ("🦷", "20270302T100000", "20270302T110000", [])), dt.date(2027, 3, 1), dt.datetime(2027, 3, 1, 5))
        self.assertEqual(im.size, (3840, 2160))
        self.assertEqual(draw.clean("🦷 หมอฟัน ✈"), "หมอฟัน")


# ---------- ทีวีจำลอง ----------
class FakeTV:
    """ตอบแบบ art API รุ่นใหม่ (2022+) หรือ 2.03 (2021): รุ่นใหม่ "เงียบ" เมื่อเจอคำสั่งที่ไม่รู้จัก รุ่นเก่าตอบ error -9."""

    def __init__(self, ip, cert, version="6.0.0.0", ident="tv-1", model="QA55LS03FAKXXT"):
        self.ip, self.version, self.ident, self.model = ip, version, ident, model
        self.pics = {"MY_F0001": self.pic("2024:05:05 10:00:00"), "SAM-S1": self.pic("")}
        self.showing, self.art_mode, self.slideshow, self.favourites = "MY_F0001", "on", ("off", "MY-C0002"), set()
        self.token, self.full, self.lose_reply, self.keep_on_delete, self.files, self.seq = "tok", False, False, False, [], 1
        self.log = []
        fake = self

        class Rest(BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps({"id": fake.ident, "device": {"duid": fake.ident, "modelName": fake.model, "FrameTVSupport": "true",
                                                                "PowerState": "standby"}}).encode()   # รุ่น 2025 บอก standby ตอนโชว์ภาพ
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.rest = ThreadingHTTPServer((ip, 8001), Rest)
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(cert)
        self.sock = socket.create_server((ip, 8002))
        for target in (self.rest.serve_forever, self._accept):
            threading.Thread(target=target, daemon=True).start()

    @staticmethod
    def pic(date):
        return {"image_date": date, "width": 3840, "height": 2160}

    def close(self):
        self.rest.shutdown()
        self.rest.server_close()
        self.sock.shutdown(socket.SHUT_RDWR)
        self.sock.close()

    def _accept(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._client, args=(c,), daemon=True).start()

    def _client(self, raw):
        c = raw
        try:
            c = self.ctx.wrap_socket(raw, server_side=True)
            head = b""
            while b"\r\n\r\n" not in head:
                head += c.recv(4096)
            path = head.split(b" ")[1].decode()
            key = next(ln.split(b": ")[1] for ln in head.split(b"\r\n") if ln.lower().startswith(b"sec-websocket-key"))
            accept = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()).decode()
            c.sendall(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n".encode())
            if "samsung.remote.control" in path:
                return self._send(c, {"event": "ms.channel.connect", "data": {"token": self.token}})
            if f"token={self.token}" not in path:
                return self._send(c, {"event": "ms.channel.unauthorized"})
            self._send(c, {"event": "ms.channel.connect", "data": {}})
            self._send(c, {"event": "ms.channel.ready"})
            while True:
                m = self._recv(c)
                if m is None:
                    return
                self._art(c, json.loads(json.loads(m)["params"]["data"]))
        except (OSError, StopIteration, IndexError):
            pass
        finally:
            c.close()

    @staticmethod
    def _send(c, obj):
        b = json.dumps(obj).encode()
        c.sendall(b"\x81" + (bytes([len(b)]) if len(b) < 126 else b"\x7e" + struct.pack(">H", len(b))) + b)

    @staticmethod
    def _recv(c):
        def need(n):
            b = b""
            while len(b) < n:
                part = c.recv(n - len(b))
                if not part:
                    raise OSError
                b += part
            return b
        a, b = need(2)
        n = b & 127
        n = struct.unpack(">H", need(2))[0] if n == 126 else struct.unpack(">Q", need(8))[0] if n == 127 else n
        mask = need(4)
        data = bytes(x ^ mask[i % 4] for i, x in enumerate(need(n)))
        return None if a & 15 == 8 else data

    def _reply(self, c, req, **data):
        self._send(c, {"event": "d2d_service_message", "data": json.dumps({"request_id": req["id"], **data})})

    def _art(self, c, req):
        name = req["request"]
        self.log.append(name)
        old = self.version.startswith("2.")
        word = "auto_rotation" if old else "slideshow"
        if name == ("get_api_version" if old else "api_version"):
            return self._reply(c, req, event="api_version", version=self.version)
        if name == "get_content_list":
            rows = [{"content_id": i, "category_id": "MY-C0002", **p} for i, p in self.pics.items()]
            return self._reply(c, req, event=name, content_list=json.dumps(rows))
        if name == "get_artmode_status":
            return self._reply(c, req, event=name, value=self.art_mode)
        if name == "get_current_artwork":
            return self._reply(c, req, event=name, content_id=self.showing)
        if name == "select_image":
            assert req["show"] == (self.art_mode == "on"), "ห้ามสลับจอจากรายการที่กำลังดู"
            self.showing = req["content_id"]
            return self._reply(c, req, event="image_selected")
        if name == "change_favorite":
            self.favourites.add(req["content_id"])
            return self._reply(c, req, event="favorite_changed")
        if name == f"get_{word}_status":
            return self._reply(c, req, event=name, value=self.slideshow[0], category_id=self.slideshow[1], type="shuffleslideshow")
        if name == f"set_{word}_status":
            self.slideshow = (req["value"], req["category_id"])
            return self._reply(c, req, event=name)
        if name == "delete_image_list":
            ids = [i["content_id"] for i in req["content_id_list"]]
            if not self.keep_on_delete:
                for i in ids:
                    self.pics.pop(i, None)
            return self._reply(c, req, event=name, content_id_list=json.dumps(req["content_id_list"]))
        if name == "send_image":
            if self.full:
                return self._reply(c, req, event="error", error_code="-11", request_data=json.dumps(req))
            with socket.create_server((self.ip, 0)) as s:
                info = {"ip": self.ip, "port": str(s.getsockname()[1]), "key": "k", "secured": False}
                self._reply(c, req, event="ready_to_use", conn_info=json.dumps(info))
                f, _ = s.accept()
                with f, f.makefile("rb") as r:
                    head = json.loads(r.read(int.from_bytes(r.read(4), "big")))
                    self.files.append(r.read(head["fileLength"]))
            self.seq += 1
            new = f"MY_F{self.seq:04d}"
            self.pics[new] = self.pic(req["image_date"])
            if self.lose_reply:
                return c.close()
            return self._send(c, {"event": "d2d_service_message", "data": json.dumps({"event": "image_added", "content_id": new})})
        if old:
            self._reply(c, req, event="error", error_code="-9", request_data=json.dumps(req))


class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.certs = tempfile.mkdtemp()
        cls.cert = os.path.join(cls.certs, "c.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=tv",
                        "-keyout", cls.cert, "-out", cls.cert + ".crt"], check=True, capture_output=True)
        with open(cls.cert, "a") as f, open(cls.cert + ".crt") as g:
            f.write(g.read())

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.certs)

    def setUp(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        self.sent, self.t, self.cal = [], dt.datetime(2027, 3, 1, 6, 0, tzinfo=TZ), ics(OUT, BACK)
        for p in (mock.patch.object(fc, "STATE_F", d + "/state.json"), mock.patch.object(fc, "TOKEN_F", d + "/token"),
                  mock.patch.object(fc, "now", lambda: self.t), mock.patch.object(fc, "fetch", self.fetch),
                  mock.patch.object(fc.notify, "telegram", self.sent.append), mock.patch.object(tv, "REPLY_SEC", 1),
                  mock.patch.object(tv, "scan", lambda: [t for t in map(tv.info, ("127.0.0.2", "127.0.0.3")) if t]),
                  mock.patch("builtins.print")):
            p.start()
            self.addCleanup(p.stop)
        self.tv = self.start("127.0.0.2")

    def start(self, ip, **k):
        t = FakeTV(ip, self.cert, **k)
        self.addCleanup(lambda: t.sock.fileno() >= 0 and t.close())
        return t

    def fetch(self):
        if isinstance(self.cal, Exception):
            raise self.cal
        return self.cal

    def later(self, **k):
        self.t += dt.timedelta(**k)

    def run_(self, *a):
        return fc.main(list(a))

    def ours(self):
        return [i for i in self.tv.pics if i not in ("MY_F0001", "SAM-S1")]

    def test_not_paired_does_nothing(self):
        self.assertEqual(self.run_("sync"), 0)
        self.assertEqual((self.tv.log, self.sent), ([], []))

    def test_daily_replace_keeps_family_art(self):
        self.assertEqual(self.run_("setup"), 0)
        self.assertEqual(os.stat(fc.TOKEN_F).st_mode & 0o777, 0o600)
        self.assertEqual(self.run_("sync"), 0)
        first = self.ours()
        self.assertEqual(len(first), 1)
        self.assertEqual(Image.open(io.BytesIO(self.tv.files[0])).size, (3840, 2160))
        n = len(self.tv.log)
        self.later(minutes=30)
        self.run_("sync")
        self.assertEqual(len(self.tv.log), n, "ไม่มีอะไรเปลี่ยน ต้องไม่แตะทีวี")
        self.later(days=1)
        self.run_("sync")
        self.assertEqual(len(self.ours()), 1)
        self.assertNotEqual(self.ours(), first)
        self.assertIn("MY_F0001", self.tv.pics)
        self.assertIn("SAM-S1", self.tv.pics)
        self.assertEqual(self.sent, [])

    def test_roster_change_same_day_is_sent(self):
        self.run_("setup"), self.run_("sync")
        self.cal = ics(OUT)
        self.later(minutes=30)
        self.run_("sync")
        self.assertEqual((len(self.tv.files), len(self.ours())), (2, 1))

    def test_reused_id_is_never_deleted(self):
        self.run_("setup"), self.run_("sync")
        (mine,) = self.ours()
        self.tv.pics[mine] = FakeTV.pic("2027:03:01 12:00:00")      # ลบของเราเอง แล้วเพิ่มรูปครอบครัวที่ทีวีให้ id เดิม
        self.later(days=1)
        self.run_("sync")
        self.assertIn(mine, self.tv.pics)

    def test_lost_reply_is_cleaned_up(self):
        self.run_("setup")
        self.tv.lose_reply = True
        self.assertEqual(self.run_("sync"), 1)
        self.assertEqual(len(self.ours()), 1)
        self.tv.lose_reply = False
        self.later(minutes=30)
        self.assertEqual(self.run_("sync"), 0)
        self.assertEqual(len(self.ours()), 1, "รูปที่ส่งค้างต้องถูกเก็บ ไม่งั้นปฏิทินเก่าฉายวนไปเรื่อย ๆ")

    def test_failed_delete_is_retried(self):
        self.run_("setup"), self.run_("sync")
        self.tv.keep_on_delete = True
        self.later(days=1), self.run_("sync")
        self.assertEqual(len(self.ours()), 2)
        self.tv.keep_on_delete = False
        self.later(days=1), self.run_("sync")
        self.assertEqual(len(self.ours()), 1)

    def test_shown_calendar_is_swapped_before_delete(self):
        for mode in ("on", "off"):
            with self.subTest(mode):
                self.run_("setup"), self.run_("sync")
                self.tv.art_mode, (self.tv.showing,) = mode, self.ours()
                self.later(days=1)
                self.assertEqual(self.run_("sync"), 0)
                self.assertEqual([self.tv.showing], self.ours())

    def test_rotation(self):
        self.run_("setup")
        self.assertEqual(self.run_("rotate", "15"), 0)
        self.assertEqual(self.tv.slideshow, ("15", "MY-C0002"))
        self.tv.slideshow = ("60", "MY-C0004")
        self.run_("sync")
        self.assertEqual(self.tv.favourites, set(self.ours()))
        self.assertEqual(self.tv.slideshow, ("60", "MY-C0004"))

    def test_2021_api(self):
        self.tv.version = "2.03"
        self.run_("setup")
        self.assertEqual((self.run_("rotate", "15"), self.run_("sync")), (0, 0))
        self.assertEqual(len(self.ours()), 1)

    def test_tv_moves_and_other_tv_takes_its_address(self):
        self.run_("setup"), self.run_("sync")
        self.tv.close()
        moved = self.start("127.0.0.3")
        stranger = self.start("127.0.0.2", ident="tv-2")
        self.later(days=1)
        self.assertEqual(self.run_("sync"), 0)
        self.assertEqual((len(moved.files), len(stranger.files), stranger.log), (1, 0, []))

    def test_tv_off_alerts_once_after_a_day_then_recovers(self):
        self.run_("setup"), self.run_("sync")
        self.tv.close()
        self.later(days=1)
        self.assertEqual(self.run_("sync"), 1)
        self.assertEqual(self.sent, [], "ทีวีปิดชั่วคราวไม่ต้องแจ้ง")
        for _ in range(60):
            self.later(minutes=30)
            self.run_("sync")
        self.assertEqual(len(self.sent), 1)
        self.tv = self.start("127.0.0.2")
        self.t = self.t.replace(hour=9)
        self.assertEqual(self.run_("sync"), 0)
        self.assertEqual(len(self.sent), 2)

    def test_full_and_repair_alert_at_once(self):
        self.run_("setup")
        self.tv.full = True
        self.run_("sync")
        self.assertIn(fc.ADVICE["full"], self.sent[0])
        self.tv.full, self.tv.token = False, "new"
        os.remove(fc.STATE_F)
        self.run_("setup")
        self.tv.token = "changed"
        self.run_("sync")
        self.assertIn(fc.ADVICE["pair"], self.sent[-1])

    def test_unreadable_calendar_removes_stale_picture(self):
        self.run_("setup"), self.run_("sync")
        self.cal = OSError("https://calendar.example/secret-link")
        self.later(hours=30), self.run_("sync")
        self.assertEqual(len(self.ours()), 1)
        self.later(hours=8), self.run_("sync")
        self.assertEqual(self.ours(), [])
        self.assertIn("MY_F0001", self.tv.pics)
        self.assertFalse(any("secret-link" in str(c) for c in print.mock_calls))
        self.assertNotIn("secret-link", "".join(self.sent))
        self.cal = ics(OUT, BACK)
        self.assertEqual(self.run_("sync"), 0)
        self.assertEqual(len(self.ours()), 1)

    def test_suddenly_empty_calendar_is_a_failure(self):
        self.run_("setup"), self.run_("sync")
        self.cal = ics()
        self.later(days=1)
        self.assertEqual(self.run_("sync"), 1)
        self.assertEqual(len(self.tv.files), 1)

    def test_night_is_quiet(self):
        self.run_("setup")
        self.t = self.t.replace(hour=0, minute=30)
        n = len(self.tv.log)
        self.assertEqual(self.run_("sync"), 0)
        self.assertEqual(len(self.tv.log), n)

    def test_off_and_on(self):
        self.run_("setup"), self.run_("sync")
        self.assertEqual(self.run_("off"), 0)
        self.assertEqual(self.ours(), [])
        self.later(days=1), self.run_("sync")
        self.assertEqual(self.ours(), [])
        self.run_("on"), self.run_("sync")
        self.assertEqual(len(self.ours()), 1)


if __name__ == "__main__":
    unittest.main()
