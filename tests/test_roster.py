"""ทดสอบ shared/pylib/roster.py ด้วยตารางสมมติ (เลขเที่ยว TG9xxx ไม่มีจริง). stdlib ล้วน."""
import datetime as dt, os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "shared", "pylib"))
import roster  # noqa: E402

TZ = roster.TZ


def T(d, h=0, m=0, mon=3):
    return dt.datetime(2027, mon, d, h, m, tzinfo=TZ)


def ev(summary, s, e, desc="", extra=""):
    z = lambda x: x.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")  # noqa: E731
    body = desc.replace("\n", "\\n")
    return (f"BEGIN:VEVENT\r\nUID:{summary}{z(s)}\r\nDTSTART:{z(s)}\r\nDTEND:{z(e)}\r\nSUMMARY:{summary}\r\n"
            f"DESCRIPTION:{body}\r\n{extra}END:VEVENT\r\n")


def ics(*evs):
    return "BEGIN:VCALENDAR\r\n" + "".join(evs) + "END:VCALENDAR\r\n"


def items(*evs, a=None, b=None):
    return roster.build_items(roster.parse_ics(ics(*evs)), a or T(1), b or T(1, mon=4))


OUT = ev("✈ TG9001 BKK→NRT", T(10, 0, 30), T(10, 6, 15),
         "Acting: FC\nDeparture: 00:30L BKK+7\nArrival: 08:15L NRT+9\nSign-in: 22:30L BKK")
BACK = ev("✈ TG9002 NRT→BKK", T(11, 15), T(11, 21, 40),
          "Departure: 17:00L NRT+9\nArrival: 21:40L BKK+7\nSign-in: 15:15L NRT")


class Trips(unittest.TestCase):
    def test_after_midnight_departure_signs_in_the_evening_before(self):
        t, = items(OUT, BACK)
        self.assertEqual((t["title"], t["start"], t["end"]), ("Tokyo", T(9, 22, 30), T(11, 21, 40)))
        self.assertTrue(t["home"])

    def test_outstation_sign_in_uses_station_clock(self):
        t, = items(OUT, BACK)
        self.assertEqual(t["legs"][1]["sign"], T(11, 13, 15))      # 15:15 โตเกียว = 13:15 ไทย
        self.assertEqual(t["legs"][0]["arr_local"], "08:15")

    def test_turnaround_is_one_trip(self):
        t, = items(ev("✈ TG9011 BKK→SIN", T(13, 8), T(13, 10, 25), "Departure: 08:00L BKK+7\nSign-in: 06:20L BKK"),
                   ev("✈ TG9012 SIN→BKK", T(13, 11, 40), T(13, 14, 5)))
        self.assertEqual((t["title"], t["start"], t["end"]), ("Singapore", T(13, 6, 20), T(13, 14, 5)))

    def test_two_trips_same_day_stay_apart(self):
        r = items(ev("✈ TG9100 BKK→CNX", T(5, 7), T(5, 8, 15)), ev("✈ TG9101 CNX→BKK", T(5, 9), T(5, 10, 15)),
                  ev("✈ TG9200 BKK→HKT", T(5, 12), T(5, 13, 20)), ev("✈ TG9201 HKT→BKK", T(5, 14), T(5, 15, 20)))
        self.assertEqual([x["title"] for x in r], ["Chiang Mai", "Phuket"])

    def test_two_cities_and_unknown_code(self):
        t, = items(ev("✈ TG9300 BKK→QQQ", T(5, 7), T(5, 9)), ev("✈ TG9301 QQQ→NRT", T(6, 7), T(6, 9)),
                   ev("✈ TG9302 NRT→BKK", T(7, 7), T(7, 13)))
        self.assertEqual(t["title"], "QQQ · Tokyo")

    def test_missing_return_leg(self):
        t, = items(OUT)
        self.assertFalse(t["home"])
        self.assertEqual(t["end"], T(10, 6, 15))

    def test_trip_over_month_edge_is_whole(self):
        a = ev("✈ TG9400 BKK→LHR", T(30, 0, 55), T(30, 13, 40), "Departure: 00:55L BKK+7\nSign-in: 23:05L BKK")
        b = ev("✈ TG9401 LHR→BKK", T(1, 18, mon=4), T(2, 6, 10, mon=4))
        for lo, hi in ((T(1), T(1, mon=4)), (T(1, mon=4), T(1, mon=5))):
            t, = items(a, b, a=lo, b=hi)
            self.assertEqual((t["start"], t["end"]), (T(29, 23, 5), T(2, 6, 10, mon=4)))

    def test_silly_sign_in_is_ignored(self):
        t, = items(ev("✈ TG9001 BKK→NRT", T(10, 0, 30), T(10, 6), "Departure: 00:30L BKK+7\nSign-in: 02:00L BKK"))
        self.assertIsNone(t["legs"][0]["sign"])


class Calendar(unittest.TestCase):
    def test_ground_duty_and_free_days(self):
        r = items(ev("Standby", T(15, 10), T(15, 18)), ev("RESERVE", T(4, 6), T(4, 14)))
        self.assertEqual([(x["kind"], x["title"]) for x in r], [("reserve", "Reserve"), ("standby", "Standby")])

    def test_weekly_repeat_with_exdate_moved_and_until(self):
        base = ("BEGIN:VEVENT\nUID:w\nDTSTART;TZID=Asia/Bangkok:20270302T160000\nDTEND;TZID=Asia/Bangkok:20270302T170000\n"
                "RRULE:FREQ=WEEKLY;BYDAY=TU,TH;UNTIL=20270318T235959Z\nEXDATE;TZID=Asia/Bangkok:20270304T160000\n"
                "SUMMARY:Swimming\nEND:VEVENT\n"
                "BEGIN:VEVENT\nUID:w\nRECURRENCE-ID;TZID=Asia/Bangkok:20270309T160000\n"
                "DTSTART;TZID=Asia/Bangkok:20270310T090000\nDTEND;TZID=Asia/Bangkok:20270310T100000\n"
                "SUMMARY:Swimming\nEND:VEVENT\n")
        self.assertEqual([x["start"] for x in items(base)],
                         [T(2, 16), T(10, 9), T(11, 16), T(16, 16), T(18, 16)])

    def test_cancelled_occurrence_and_cancelled_event(self):
        base = ("BEGIN:VEVENT\nUID:d\nDTSTART:20270301T020000Z\nDTEND:20270301T030000Z\nRRULE:FREQ=DAILY;COUNT=3\n"
                "SUMMARY:A\nEND:VEVENT\nBEGIN:VEVENT\nUID:d\nRECURRENCE-ID:20270302T020000Z\n"
                "DTSTART:20270302T020000Z\nSTATUS:CANCELLED\nSUMMARY:A\nEND:VEVENT\n"
                "BEGIN:VEVENT\nUID:x\nDTSTART:20270305T020000Z\nSTATUS:CANCELLED\nSUMMARY:B\nEND:VEVENT\n")
        self.assertEqual([x["start"] for x in items(base)], [T(1, 9), T(3, 9)])

    def test_all_day_alarm_and_folding(self):
        base = ("BEGIN:VEVENT\nUID:a\nDTSTART;VALUE=DATE:20270320\nDTEND;VALUE=DATE:20270322\nSUMMARY:Family\n  holiday\n"
                "DESCRIPTION:real\\, text\nBEGIN:VALARM\nDESCRIPTION:alarm\nEND:VALARM\nEND:VEVENT\n")
        e, = roster.parse_ics(ics(base))
        self.assertEqual((e["summary"], e["desc"], e["all_day"]), ("Family holiday", "real, text", True))
        self.assertEqual((e["start"], e["end"]), (T(20), T(22)))

    def test_html_login_page_is_not_a_calendar(self):
        with self.assertRaises(ValueError):
            roster.parse_ics("<html>Sign in</html>")


if __name__ == "__main__":
    unittest.main()
