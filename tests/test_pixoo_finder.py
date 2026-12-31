"""ทดสอบ pixoo/finder.py + การต่อกลับใน pixoo/main.py กับจอจำลอง (HTTP จริงบน 127.0.0.x).
stdlib ล้วน — lib pixoo/requests/PIL ถูกแทนด้วยตัวจำลอง จึงรันใน CI ได้โดยไม่ต้อง pip install.

    python3 -m unittest discover -s tests -v
"""
import importlib, ipaddress, json, os, socket, sys, tempfile, threading, time, types, unittest, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pixoo"))
import finder  # noqa: E402

MAC_A, MAC_B = "02:00:00:00:00:0a", "02:00:00:00:00:0b"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeHost:
    """เครื่องจำลองในวงแลน. kind: pixoo | pixoo-nohello (firmware ที่ /get ไม่ทักทาย) | web (เราเตอร์/กล้อง)."""

    def __init__(self, ip, kind="pixoo"):
        self.ip, self.kind, self.frames, self.posts = ip, kind, 0, []
        host = self

        class H(BaseHTTPRequestHandler):
            def _send(self, code, body):
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if host.kind == "pixoo":
                    self._send(200, b"Hello World divoom!")
                else:
                    self._send(200 if host.kind == "web" else 404, b"<html>hello</html>")

            def do_POST(self):
                cmd = json.loads(self.rfile.read(int(self.headers["Content-Length"]))).get("Command")
                host.posts.append(cmd)
                if host.kind == "web":
                    return self._send(404, b"not found")
                if cmd == "Channel/GetIndex":
                    return self._send(200, b'{"error_code": 0, "SelectIndex":3}')
                host.frames += cmd == "Draw/SendHttpGif"
                self._send(200, b'{"error_code": 0}')

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer((ip, finder.PORT), H)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, args=(0.02,), daemon=True).start()

    def off(self):
        self.srv.shutdown()
        self.srv.server_close()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.macs = {}
        for name, val in {"PORT": free_port(), "CONNECT_SEC": 0.3, "REPLY_SEC": 0.4,
                          "STATE_F": os.path.join(self.tmp.name, "last.json"),
                          "mac_of": lambda ip: self.macs.get(ip),
                          "hosts_to_ask": lambda _i: [f"127.0.0.{n}" for n in range(2, 60)]}.items():
            p = mock.patch.object(finder, name, val)
            p.start()
            self.addCleanup(p.stop)

    def host(self, ip, kind="pixoo"):
        h = FakeHost(ip, kind)
        self.addCleanup(h.off)
        return h


class TestIdentify(Base):
    def test_hello_and_fallback_and_others(self):
        self.host("127.0.0.10")
        self.host("127.0.0.11", "pixoo-nohello")
        self.host("127.0.0.12", "web")
        self.assertTrue(finder.is_pixoo("127.0.0.10"))
        self.assertTrue(finder.is_pixoo("127.0.0.11"))
        self.assertFalse(finder.is_pixoo("127.0.0.12"))
        self.assertFalse(finder.is_pixoo("127.0.0.13"))

    def test_search_never_draws(self):
        a, b = self.host("127.0.0.10"), self.host("127.0.0.11", "pixoo-nohello")
        self.assertEqual([f[0] for f in finder.find_all()], ["127.0.0.10", "127.0.0.11"])
        self.assertEqual((a.posts, b.posts), ([], ["Channel/GetIndex"]))

    def test_slow_drip_host_is_bounded(self):
        # เครื่องที่ส่งทีละ byte ไม่รู้จบ: timeout ต่อ recv ไม่มีวันครบ → ต้องหลุดด้วยเพดานเวลารวม
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.20", finder.PORT))
        s.listen(8)
        self.addCleanup(s.close)

        def drip(c):
            try:
                while True:
                    c.sendall(b"x")
                    time.sleep(0.05)
            except OSError:
                c.close()

        def serve():
            while True:
                try:
                    c, _ = s.accept()
                except OSError:
                    return
                threading.Thread(target=drip, args=(c,), daemon=True).start()

        threading.Thread(target=serve, daemon=True).start()
        t0 = time.monotonic()
        self.assertFalse(finder.is_pixoo("127.0.0.20"))
        self.assertLess(time.monotonic() - t0, 3)

    def test_scan_deadline(self):
        stuck = threading.Event()
        self.addCleanup(stuck.set)
        with mock.patch.object(finder, "SCAN_MAX_SEC", 0.3), \
             mock.patch.object(finder, "is_pixoo", lambda ip: ip == "127.0.0.5" or (stuck.wait(5) and False)):
            t0 = time.monotonic()
            self.assertEqual(finder.find_all(), [("127.0.0.5", None)])
            self.assertLess(time.monotonic() - t0, 2)


class TestNetworks(unittest.TestCase):
    ADDR = [{"ifname": "lo", "addr_info": [{"local": "127.0.0.1", "prefixlen": 8}]},
            {"ifname": "wlan0", "addr_info": [{"local": "10.20.30.5", "prefixlen": 24}]},
            {"ifname": "docker0", "addr_info": [{"local": "172.17.0.1", "prefixlen": 16}]}, {}]

    def nets(self, addr, dev="wlan0"):
        with mock.patch.object(finder, "_ip_json", lambda *a: [{"dev": dev}] if "route" in a else addr):
            return finder.local_interfaces()

    def test_only_default_route_lan_any_range(self):
        got = self.nets(self.ADDR)
        self.assertEqual([str(i) for i in got], ["10.20.30.5/24"])
        hosts = finder.hosts_to_ask(got)
        self.assertEqual(len(hosts), 253)
        self.assertNotIn("10.20.30.5", hosts)

    def test_public_address_is_never_scanned(self):
        self.assertEqual(self.nets([{"ifname": "wlan0", "addr_info": [{"local": "8.8.4.4", "prefixlen": 24}]}]), [])

    def test_huge_network_is_narrowed(self):
        hosts = finder.hosts_to_ask([ipaddress.IPv4Interface("10.1.2.3/8")])
        self.assertEqual((len(hosts), hosts[0]), (253, "10.1.2.1"))

    def test_same_lan_twice_and_no_network(self):
        both = [ipaddress.IPv4Interface("192.168.9.2/24"), ipaddress.IPv4Interface("192.168.9.3/24")]
        self.assertEqual(len(finder.hosts_to_ask(both)), 252)
        self.assertEqual(finder.hosts_to_ask([]), [])

    def test_ip_command_missing_or_garbage(self):
        with mock.patch.object(finder.subprocess, "run", side_effect=FileNotFoundError):
            self.assertEqual(finder.local_interfaces(), [])
        with mock.patch.object(finder.subprocess, "run", return_value=mock.Mock(stdout="oops")):
            self.assertEqual(finder.local_interfaces(), [])


class TestChoose(unittest.TestCase):
    def test_choose(self):
        a, b = ("10.0.0.1", MAC_A), ("10.0.0.2", MAC_B)
        self.assertIsNone(finder.choose([], MAC_A))
        self.assertEqual(finder.choose([a], None), "10.0.0.1")
        self.assertEqual(finder.choose([a], MAC_B), "10.0.0.1")       # เปลี่ยนจอใหม่ = ใช้ได้เลย
        self.assertEqual(finder.choose([a, b], MAC_B), "10.0.0.2")
        self.assertIsNone(finder.choose([a, b], None))
        self.assertIsNone(finder.choose([a, b], "02:00:00:00:00:0c"))


class TestPolicy(Base):
    def make(self, results):
        self.now, self.calls = 1000.0, []

        def search():
            self.calls.append(self.now)
            r = results.pop(0) if results else []
            if isinstance(r, Exception):
                raise r
            return r
        return finder.Finder(search=search, clock=lambda: self.now)

    def step(self, f, sec, ip="10.0.0.1"):
        self.now += sec
        got = f.down(ip)
        if f._thread:
            f._thread.join(2)
        return got

    def test_short_blip_never_searches(self):
        f = self.make([])
        for _ in range(5):
            self.step(f, 15)
            self.step(f, 15)
            f.up("10.0.0.1")
        self.assertEqual(self.calls, [])

    def test_backoff_grows_and_is_capped(self):
        f = self.make([])
        for _ in range(8 * 360):              # 8 ชม. ถามทุก 10 วิ
            self.assertIsNone(self.step(f, 10))
        gaps = [b - a for a, b in zip(self.calls, self.calls[1:], strict=False)]
        self.assertGreaterEqual(self.calls[0] - 1000, finder.SEARCH_AFTER_SEC)
        self.assertEqual(gaps, sorted(gaps))
        self.assertLessEqual(max(gaps), finder.WAIT_MAX + 20)
        self.assertLess(len(self.calls), 55)

    def test_found_elsewhere_and_same_place(self):
        f = self.make([[("10.0.0.1", None)], [("10.0.0.9", None)]])
        got = [self.step(f, 10) for _ in range(40)]
        self.assertEqual([g for g in got if g], ["10.0.0.9"])

    def test_search_crash_does_not_stop_later_searches(self):
        f = self.make([RuntimeError("boom"), [("10.0.0.9", None)]])
        self.assertIn("10.0.0.9", [self.step(f, 10) for _ in range(40)])

    def test_result_dropped_when_display_came_back(self):
        f = self.make([[("10.0.0.9", None)]])
        for _ in range(8):
            self.step(f, 10)
            if self.calls:
                break
        f.up("10.0.0.1")
        self.assertIsNone(self.step(f, 1))
        self.assertEqual(len(self.calls), 1)

    def test_slow_search_does_not_block_or_overlap(self):
        gate, running = threading.Event(), []
        self.addCleanup(gate.set)
        now = [0.0]

        def search():
            running.append(1)
            gate.wait(5)
            return []
        f = finder.Finder(search=search, clock=lambda: now[0])
        t0 = time.monotonic()
        for i in range(500):
            now[0] += 10
            f.down("10.0.0.1")
            if i == 250:
                f.up("10.0.0.1")              # จอกลับมาแล้วหลุดอีก ขณะรอบเก่ายังค้าง
        self.assertLess(time.monotonic() - t0, 2)
        self.assertEqual(len(running), 1)


class TestMemory(Base):
    def test_remembered_across_restart(self):
        self.macs["127.0.0.30"] = MAC_A
        self.host("127.0.0.30")
        finder.Finder().up("127.0.0.30")
        self.assertEqual(finder.load_state(), {"ip": "127.0.0.30", "mac": MAC_A})
        self.assertEqual(finder.Finder().first_ip("127.0.0.29"), "127.0.0.30")

    def test_configured_ip_wins_and_is_the_last_resort(self):
        finder.save_state({"ip": "127.0.0.30", "mac": None})
        self.assertEqual(finder.Finder().first_ip("127.0.0.29"), "127.0.0.29")   # ไม่มีใครตอบ
        self.host("127.0.0.29")
        self.host("127.0.0.30")
        self.assertEqual(finder.Finder().first_ip("127.0.0.29"), "127.0.0.29")

    def test_broken_or_unwritable_state(self):
        for bad in ("", "[]", '{"ip": 5}', '{"ip": "x"}', "\x00"):
            with open(finder.STATE_F, "w") as f:
                f.write(bad)
            self.assertEqual(finder.load_state(), {})
        with mock.patch.object(finder, "STATE_F", "/nonexistent/x.json"):
            finder.Finder().up("127.0.0.30")

    def test_state_written_once_not_per_frame(self):
        f = finder.Finder()
        with mock.patch.object(finder, "save_state") as save:
            for _ in range(100):
                f.up("127.0.0.30")
        self.assertEqual(save.call_count, 1)


class Stop(BaseException):
    pass


class TestMainLoop(Base):
    """loop จริงของ main.py ส่งภาพเข้าจอจำลอง แล้วย้าย IP จอระหว่างทาง."""

    def setUp(self):
        super().setUp()
        strict = self.strict_lib = [True]     # True = lib ที่คุยกับจอตั้งแต่สร้าง object

        def post(ip, body):
            req = urllib.request.Request(f"http://{ip}:{finder.PORT}/post", json.dumps(body).encode())
            with urllib.request.urlopen(req, timeout=1) as r:
                if json.load(r)["error_code"]:
                    raise RuntimeError("error_code")

        class Pixoo:
            def __init__(self, ip):
                self.ip = ip
                if strict[0]:
                    post(ip, {"Command": "Draw/GetHttpGifId"})

            def draw_image(self, img):
                pass

            def push(self):
                post(self.ip, {"Command": "Draw/SendHttpGif"})

        nop = lambda *a, **k: None  # noqa: E731
        fakes = {
            "requests": types.SimpleNamespace(Session=type("S", (), {"request": nop})),
            "pixoo": types.SimpleNamespace(Pixoo=Pixoo),
            "renderer": types.SimpleNamespace(HEALTH={"stale": 0}, new_frame=lambda: (None, None), draw_header=nop,
                                              draw_status_frame=nop, draw_scanner=nop, draw_nap=nop),
            "pages": types.SimpleNamespace(PAGES=[nop], coffee_break=nop, knock_off=nop),
        }
        old_timeout = socket.getdefaulttimeout()
        self.addCleanup(socket.setdefaulttimeout, old_timeout)
        self.status = os.path.join(self.tmp.name, "status.json")
        with mock.patch.dict(sys.modules, fakes):
            sys.modules.pop("main", None)
            self.main = importlib.import_module("main")
            sys.modules.pop("main", None)
        self.stop = threading.Event()

        def read_status():
            if self.stop.is_set():
                raise Stop
            return {}
        for obj, name, val in [(self.main, "REFRESH", 0.05), (self.main, "ANIM_FPS", 100),
                               (self.main, "PIXOO_STATUS_F", self.status), (self.main, "PIXOO_STATUS_SEC", 0),
                               (self.main, "read_status", read_status), (self.main, "coffee_enabled", lambda: False),
                               (self.main, "KNOCKOFF_H", 25),
                               (finder, "SEARCH_AFTER_SEC", 0.2), (finder, "WAIT_MIN", 0.2)]:
            p = mock.patch.object(obj, name, val)
            p.start()
            self.addCleanup(p.stop)

    def run_main(self, configured):
        self.main.PIXOO_IP = configured

        def go():
            try:
                self.main.main()
            except Stop:
                pass
        self.t = threading.Thread(target=go, daemon=True)
        self.t.start()
        self.addCleanup(self.finish)

    def finish(self):
        self.stop.set()
        self.t.join(10)
        self.assertFalse(self.t.is_alive())

    def wait_frames(self, h, n=3, sec=10):
        goal, end = h.frames + n, time.monotonic() + sec
        while h.frames < goal and time.monotonic() < end:
            time.sleep(0.02)
        self.assertGreaterEqual(h.frames, goal, f"จอ {h.ip} ไม่ได้รับภาพ")

    def ip_in_status(self):
        with open(self.status) as f:
            return json.load(f)["ip"]

    def test_moves_to_new_ip_twice(self):
        for strict in (True, False):
            with self.subTest(strict_lib=strict):
                self.strict_lib[0] = strict
                self.stop.clear()
                a = FakeHost("127.0.0.40")
                self.run_main("127.0.0.40")
                self.wait_frames(a)
                a.off()
                b = FakeHost("127.0.0.41")
                self.wait_frames(b)
                time.sleep(0.05)
                self.assertEqual(self.ip_in_status(), "127.0.0.41")
                b.off()
                c = FakeHost("127.0.0.42")
                self.wait_frames(c)
                self.finish()
                c.off()

    def test_old_ip_taken_by_another_device(self):
        a = FakeHost("127.0.0.40")
        self.run_main("127.0.0.40")
        self.wait_frames(a)
        a.off()
        self.host("127.0.0.40", "web")
        self.wait_frames(self.host("127.0.0.41"))

    def test_display_absent_at_start_then_appears(self):
        self.run_main("127.0.0.40")
        time.sleep(0.8)
        self.assertTrue(self.t.is_alive())
        self.wait_frames(self.host("127.0.0.44"))

    def test_two_displays_uses_the_remembered_one(self):
        self.macs.update({"127.0.0.40": MAC_A, "127.0.0.45": MAC_B, "127.0.0.46": MAC_A})
        a = FakeHost("127.0.0.40")
        self.run_main("127.0.0.40")
        self.wait_frames(a)
        a.off()
        other, mine = self.host("127.0.0.45"), self.host("127.0.0.46")
        self.wait_frames(mine)
        self.assertEqual(other.frames, 0)

    def test_two_unknown_displays_draws_on_neither(self):
        self.run_main("127.0.0.40")
        x, y = self.host("127.0.0.45"), self.host("127.0.0.46")
        time.sleep(1.5)
        self.assertEqual((x.frames, y.frames), (0, 0))

    def test_buzzer_follows_the_new_ip(self):
        a = FakeHost("127.0.0.40")
        self.run_main("127.0.0.40")
        self.wait_frames(a)
        a.off()
        b = self.host("127.0.0.41")
        self.wait_frames(b)
        # EVERY_MIN 0.5 → เลข slot เป็นทศนิยม ("0.0" ≠ "0") = ถือว่าขึ้น slot ใหม่ทันทีไม่ว่ารันกี่โมง
        with mock.patch.object(self.main, "buzz") as buzz, mock.patch.object(self.main, "COFFEE_EVERY_MIN", 0.5), \
             mock.patch.object(self.main, "COFFEE_START_H", 0), mock.patch.object(self.main, "COFFEE_END_H", 24), \
             mock.patch.object(self.main, "coffee_enabled", lambda: True):
            self.wait_frames(b, 40)
        buzz.assert_called_with("127.0.0.41")


if __name__ == "__main__":
    unittest.main()
