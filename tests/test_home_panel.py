"""ทดสอบ pi-ha/home-panel ผ่าน HTTP จริงบน 127.0.0.1 กับบ้านสมมติ (demo.py). stdlib ล้วน."""
import contextlib, datetime as dt, http.client, io, json, os, subprocess, sys, tempfile, threading, unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "pi-ha", "home-panel"))
import server, demo, layout, roster  # noqa: E402

TZ = server.TZ
NOW = dt.datetime(2027, 3, 9, 7, 42, tzinfo=TZ)
PRIVATE = ("Tokyo", "London", "Singapore", "TG9001", "Standby", "Family lunch", "Family car", "Sign-in")


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        self.p = demo.make_panel(lambda: NOW)
        self.clock = self.p.guard.clock = Clock()
        self.srv = server.make_server(self.p, "127.0.0.1", 0)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, args=(.02,), daemon=True).start()
        self.cookie = ""
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def req(self, path, body=None, **head):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = {"Cookie": self.cookie, "Host": f"127.0.0.1:{self.port}"}
        if body is not None:
            h |= {"Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/json"}
        h |= {k.replace("_", "-"): v for k, v in head.items()}
        c.request("GET" if body is None else "POST", path, None if body is None else body if isinstance(body, str) else json.dumps(body),
                  {k: v for k, v in h.items() if v is not None})
        r = c.getresponse()
        data = r.read().decode()
        if r.getheader("Set-Cookie") is not None:
            self.set_cookie = r.getheader("Set-Cookie")
            self.cookie = self.set_cookie.split(";")[0]
        c.close()
        return r.status, data

    def unlock(self):
        self.assertEqual(self.req("/api/unlock", {"pin": "1234"})[0], 200)


class Privacy(Base):
    def test_locked_screen_gets_nothing_private(self):
        code, text = self.req("/api/state")
        self.assertEqual(code, 200)
        for word in PRIVATE:
            self.assertNotIn(word, text)
        for path in ("/api/calendar?view=week&start=2027-03-09", "/api/calendar?view=month&start=2027-03-01", "/api/camera"):
            self.assertEqual(self.req(path)[0], 403, path)

    def test_unlock_then_idle_locks_again(self):
        self.unlock()
        self.assertIn("HttpOnly; SameSite=Strict", self.set_cookie)
        self.assertIn("Tokyo", self.req("/api/state")[1])
        self.clock.t += 290
        self.req("/api/touch", {})                      # มีคนแตะ = ต่อเวลา
        self.clock.t += 290
        self.assertIn("Tokyo", self.req("/api/state")[1])   # แค่หน้าจอถามข้อมูลเอง ไม่ต่อเวลา
        self.clock.t += 20
        self.assertNotIn("Tokyo", self.req("/api/state")[1])

    def test_hide_button_ends_the_session_on_the_server(self):
        self.unlock()
        old = self.cookie
        self.req("/api/lock", {})
        self.cookie = old
        self.assertEqual(self.req("/api/calendar?view=week&start=2027-03-09")[0], 403)

    def test_entity_names_and_secrets_never_reach_the_screen(self):
        self.unlock()
        text = self.req("/api/state")[1] + self.req("/app.js")[1] + self.req("/")[1]
        for word in ("example_", "pbkdf2", "HA_TOKEN", "aircraft_url"):
            self.assertNotIn(word, text)

    def test_calendar_error_log_hides_the_secret_link(self):
        def boom():
            raise OSError("https://calendar.google.com/secret-link")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.p.fetch_ics = boom
            self.assertFalse(self.p.refresh_calendar())
        self.assertNotIn("secret-link", out.getvalue())
        self.assertIsNotNone(self.p.events)             # ของเดิมยังอยู่


class Controls(Base):
    def test_switch_without_pin(self):
        self.assertEqual(self.req("/api/switch", {"id": "1-0", "on": True})[0], 200)
        self.assertEqual(self.p.ha.calls, [("homeassistant", "turn_on", "light.example_dining_room_ceiling")])

    def test_only_listed_things_can_be_switched(self):
        for bad in ("9-9", "cover.example_gate", "light.example_dining_room_ceiling", ""):
            self.assertEqual(self.req("/api/switch", {"id": bad, "on": True})[0], 404, bad)
        for bad in ({"id": ["0-0"], "on": True}, {"id": "0-0", "on": "yes"}, {}):
            self.assertEqual(self.req("/api/switch", bad)[0], 400)
        self.assertEqual(self.p.ha.calls, [])

    def test_all_off_leaves_plugs_alone(self):
        self.p.ha.s["switch.example_study_pixoo"]["state"] = "on"
        self.p.refresh_states()
        self.req("/api/all-off", {})
        self.assertEqual(sorted(e for _, _, e in self.p.ha.calls),
                         ["light.example_living_room_ceiling", "light.example_study_ceiling"])

    def test_gate_needs_unlocked_screen_and_pin_every_time(self):
        gate = {"do": "open", "pin": "1234"}
        self.assertEqual(self.req("/api/gate", gate)[0], 403)
        self.unlock()
        self.assertEqual(self.req("/api/gate", {"do": "open"})[0], 401)
        self.assertEqual(self.req("/api/gate", {"do": "open", "pin": "0000"})[0], 401)
        self.assertEqual(self.p.ha.calls, [])
        self.assertEqual(self.req("/api/gate", gate)[0], 200)
        self.assertEqual(self.p.ha.calls, [("cover", "open_cover", "cover.example_gate")])
        self.assertEqual(self.req("/api/gate", {"do": "stop", "pin": "1234"})[0], 404)

    def test_guessing_the_pin_is_slowed_down(self):
        codes = [self.req("/api/unlock", {"pin": f"{n:04d}"})[0] for n in range(6)]
        self.assertEqual(codes, [401, 401, 401, 401, 429, 429])
        self.assertEqual(self.req("/api/unlock", {"pin": "1234"})[0], 429)      # ถูกก็ต้องรอ
        self.clock.t += 61
        self.unlock()

    def test_lockout_grows(self):
        g, waits = self.p.guard, []
        for _ in range(3):
            for _ in range(5):
                wait = g.check("0000")[1]
            waits.append(wait)
            self.clock.t += wait
        self.assertEqual(waits, [60, 120, 240])

    def test_odd_pins(self):
        for bad in (None, 1234, "", "12", "1234 ", "๑๒๓๔", "1" * 50, ["1234"]):
            self.clock.t += 1000
            self.assertNotEqual(self.req("/api/unlock", {"pin": bad})[0], 200, bad)

    def test_no_pin_set_means_never_open(self):
        self.p.guard.pin_hash = ""
        self.assertEqual(self.req("/api/unlock", {"pin": "1234"})[0], 401)

    def test_other_websites_cannot_send_commands(self):
        body = {"id": "0-0", "on": False}
        for head in ({"Origin": "http://evil.example"}, {"Origin": None}, {"Content_Type": "text/plain"}, {"Host": "evil.example"}):
            self.assertEqual(self.req("/api/switch", body, **head)[0], 403, head)
        self.assertEqual(self.req("/api/state", Host="evil.example")[0], 421)
        self.assertEqual(self.p.ha.calls, [])

    def test_bad_requests(self):
        self.assertEqual(self.req("/api/switch", "{nope")[0], 400)
        self.assertEqual(self.req("/api/switch", "[]")[0], 400)
        self.assertEqual(self.req("/api/switch", "x" * 3000)[0], 400)
        for path in ("/../server.py", "/static/../server.py", "/config.example.json", "/api/nope"):
            self.assertEqual(self.req(path)[0], 404, path)
        self.unlock()
        for q in ("", "view=week", "view=year&start=2027-03-09", "view=week&start=x", "view=month&start=1900-01-01"):
            self.assertEqual(self.req("/api/calendar?" + q)[0], 400, q)

    def test_home_assistant_down(self):
        def boom(*_):
            raise OSError
        self.p.ha.service = self.p.ha.states = boom
        self.assertEqual(self.req("/api/switch", {"id": "0-0", "on": False})[0], 502)
        self.assertFalse(self.p.refresh_states())
        self.p.states_at = 0.0
        d = json.loads(self.req("/api/state")[1])
        self.assertFalse(d["ha_ok"])
        self.assertFalse(d["rooms"][0]["items"][0]["ok"])


class Config(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(server.HERE, "config.example.json"), encoding="utf-8") as f:
            self.c = json.load(f)

    def test_gate_or_lock_cannot_hide_among_the_lights(self):
        for e in ("cover.gate", "lock.front", "alarm_control_panel.home", "script.open_gate", ""):
            self.c["rooms"][0]["items"][0]["entity"] = e
            with self.assertRaises(ValueError):
                server.check_config(self.c)

    def test_empty_config_still_shows_a_page(self):
        p = server.Panel({}, demo.FakeHome(self.c), server.Guard(""), lambda: "", now=lambda: NOW)
        self.assertEqual(p.view(True)["rooms"], [])
        json.dumps(p.view(True))

    def test_calendar_survives_restart_without_internet(self):
        def boom():
            raise OSError
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
            a = server.Panel(self.c, demo.FakeHome(self.c), server.Guard(""), lambda: demo.ics(NOW.date()), d, lambda: NOW)
            self.assertTrue(a.refresh_calendar())
            self.assertEqual(os.stat(a.cache).st_mode & 0o777, 0o600)
            b = server.Panel(self.c, demo.FakeHome(self.c), server.Guard(""), boom, d, lambda: NOW)
            b.refresh_calendar()
            self.assertEqual(b.view(True)["next"]["code"], "TG9001")

    def test_login_page_instead_of_calendar_keeps_the_old_one(self):
        p = demo.make_panel(lambda: NOW)
        p.fetch_ics = lambda: "<html>Sign in</html>"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(p.refresh_calendar())
        self.assertTrue(p.events)

    def test_runs_as_a_program(self):
        r = subprocess.run([sys.executable, os.path.join(server.HERE, "server.py")], capture_output=True, text=True, timeout=20,
                           env={"PATH": os.environ["PATH"]})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("PANEL_PIN_HASH", r.stderr)


class Layout(unittest.TestCase):
    def items(self, a, b):
        return demo.make_panel(lambda: NOW).span(a, b)

    def month(self, y, m):
        a, b = layout.month_range(y, m)
        return layout.month(self.items(a, b), y, m, NOW.date())

    def test_month_matches_the_frame_design(self):
        w = self.month(2027, 3)["weeks"][1]
        bar = w["bars"][0]
        self.assertEqual((bar["label"], bar["x0"], bar["x1"]), ("Tokyo", 2.36, 5.0))       # เริ่มค่ำอังคาร จบพฤหัส
        self.assertEqual([n["text"] for n in w["notes"]][:3], ["Sign-in 22:30", "TG9001 dep 00:30", "TG9002 arr 21:40"])
        london = self.month(2027, 3)["weeks"][3]["bars"][0]
        self.assertEqual((london["label"], london["left"], london["x0"], london["x1"]), ("London", False, 0.0, .5))

    def test_every_month_is_a_proper_grid(self):
        for y in range(2026, 2032):
            for m in range(1, 13):
                days = [d["n"] for w in layout.month([], y, m, NOW.date())["weeks"] for d in w["days"] if d["in"]]
                self.assertEqual(days, list(range(1, len(days) + 1)))
                self.assertEqual(len(days), (layout.month_range(y, m)[1] - layout.month_range(y, m)[0]).days)

    def test_return_departure_time_is_never_shown(self):
        p = demo.make_panel(lambda: NOW)
        text = json.dumps([p.calendar("week", NOW.date()), p.calendar("month", NOW.date()), p.view(True)])
        self.assertNotIn("15:00", text)
        self.assertIn("21:40", text)

    def test_clashing_plans_get_their_own_lane_and_overflow_is_counted(self):
        a = dt.datetime(2027, 3, 10, tzinfo=TZ)
        its = [{"kind": "event", "title": f"E{n}", "start": a + dt.timedelta(hours=9), "end": a + dt.timedelta(hours=10),
                "all_day": False} for n in range(5)]
        w = layout.month(its, 2027, 3, NOW.date())["weeks"][1]
        self.assertEqual(([b["lane"] for b in w["bars"]], w["days"][3]["more"]), ([0, 1, 2], 2))
        row = layout.week(its, a.date(), NOW.date(), TZ)["rows"][0]
        self.assertEqual((row["lanes"], [b["lane"] for b in row["blocks"]]), (5, [0, 1, 2, 3, 4]))

    def test_home_card_through_a_trip(self):
        its = self.items(NOW.date(), NOW.date() + dt.timedelta(days=15))
        def head(d, h, m=0):
            return layout.upcoming(its, dt.datetime(2027, 3, d, h, m, tzinfo=TZ))["head"]
        self.assertEqual(head(8, 12), "Tomorrow · Sign-in 22:30")
        self.assertEqual(head(9, 7), "Tonight · Sign-in 22:30")
        self.assertEqual(head(9, 23), "Home Thu 11 Mar 21:40")
        self.assertEqual(head(11, 9), "Home tonight 21:40")
        self.assertEqual(head(11, 22), "Sat 13 Mar · Sign-in 06:20")
        self.assertEqual(head(15, 11), "Now · Standby")
        self.assertIsNone(layout.upcoming([], NOW))

    def test_blocks_stay_inside_the_day(self):
        for k in range(-40, 60, 7):
            for r in layout.week(self.items(NOW.date() + dt.timedelta(days=k), NOW.date() + dt.timedelta(days=k + 7)),
                                 NOW.date() + dt.timedelta(days=k), NOW.date(), TZ)["rows"]:
                for b in r["blocks"]:
                    self.assertTrue(0 <= b["x0"] <= b["x1"] <= 100, b)


assert roster.TZ is TZ

if __name__ == "__main__":
    unittest.main()
