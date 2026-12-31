#!/usr/bin/env python3
"""frame_roster.py — อ่านไฟล์ iCal ของ Google Calendar → รายการที่พร้อมวาดลงปฏิทิน (ทริปบิน / standby / reserve / กิจกรรมอื่น).

ข้อความบนภาพเป็นภาษาอังกฤษทั้งหมด (ชื่อกิจกรรมที่พิมพ์เป็นไทยในปฏิทินแสดงตามที่พิมพ์).

แยกจาก agenda/agenda_fetch.py เพราะอันนั้นเก็บแค่ "งานถัดไป" 1 รายการและข้ามอีเวนต์ซ้ำ. ที่นี่ต้องครบทุกวัน:
วันที่อ่านตกหล่นจะออกมาเป็นช่องว่าง = ดูเหมือนว่าง ซึ่งอันตรายกว่าไม่มีปฏิทินเลย.

รูปแบบอีเวนต์ที่รองรับ: ชื่อ "✈ TG999 BKK→XXX" 1 อีเวนต์ต่อ 1 ขา, เวลา sign-in อยู่ในรายละเอียด ("Sign-in: 22:20L BKK").
ขาบินที่ออกจากบ้านและกลับถึงบ้านถูกรวมเป็น 1 ทริป → แถบเดียวยาวตลอดวันที่ไม่อยู่ รวมวันพักต่างเมือง.
"""
import dataclasses, datetime as dt, os, re, sys
from zoneinfo import ZoneInfo

from dateutil.rrule import rrulestr

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "agenda"))
from agenda_fetch import _CODE_RE, _ROUTE_RE, unfold  # noqa: E402

TZ = ZoneInfo("Asia/Bangkok")
HOME = {"BKK", "DMK"}
MAX_LAYOVER = dt.timedelta(days=10)      # ห่างกว่านี้ = ขาดข้อมูลขาบินระหว่างกลาง ไม่ใช่การพักจริง → ไม่ลากแถบ
SIGNIN_GUESS = dt.timedelta(minutes=105)  # ไม่มี sign-in ในปฏิทิน: ประมาณไว้ก่อน ดีกว่าปล่อยให้คืนก่อนบินดูว่าง
_SIGNIN_RE = re.compile(r"Sign-?in:\s*(\d{1,2}):(\d{2})", re.I)

# ชื่อเมืองภาษาอังกฤษ — รหัสที่ไม่มีในนี้แสดงเป็นรหัสสนามบินตรง ๆ
CITY = {
    "AKL": "Auckland", "AMD": "Ahmedabad", "ARN": "Stockholm", "ATQ": "Amritsar", "BKI": "Kota Kinabalu",
    "BLR": "Bengaluru", "BNE": "Brisbane", "BOM": "Mumbai", "BRU": "Brussels", "CAN": "Guangzhou",
    "CCU": "Kolkata", "CDG": "Paris", "CEI": "Chiang Rai", "CGK": "Jakarta", "CKG": "Chongqing",
    "CMB": "Colombo", "CNX": "Chiang Mai", "COK": "Kochi", "CPH": "Copenhagen", "CSX": "Changsha",
    "CTS": "Sapporo", "CTU": "Chengdu", "DAC": "Dhaka", "DAD": "Da Nang", "DEL": "Delhi", "DPS": "Denpasar",
    "DXB": "Dubai", "FCO": "Rome", "FRA": "Frankfurt", "FUK": "Fukuoka", "GAY": "Gaya", "HAN": "Hanoi",
    "HDY": "Hat Yai", "HEL": "Helsinki", "HKG": "Hong Kong", "HKT": "Phuket", "HND": "Tokyo Haneda",
    "HYD": "Hyderabad", "ICN": "Seoul", "ISB": "Islamabad", "IST": "Istanbul", "JED": "Jeddah",
    "KBV": "Krabi", "KHH": "Kaohsiung", "KHI": "Karachi", "KIX": "Osaka", "KKC": "Khon Kaen",
    "KMG": "Kunming", "KTM": "Kathmandu", "KUL": "Kuala Lumpur", "LHE": "Lahore", "LHR": "London",
    "MAA": "Chennai", "MEL": "Melbourne", "MNL": "Manila", "MUC": "Munich", "MXP": "Milan", "NGO": "Nagoya",
    "NRT": "Tokyo Narita", "OSL": "Oslo", "PEK": "Beijing", "PEN": "Penang", "PER": "Perth",
    "PKX": "Beijing Daxing", "PNH": "Phnom Penh", "PVG": "Shanghai", "RGN": "Yangon", "RUH": "Riyadh",
    "SGN": "Ho Chi Minh City", "SIN": "Singapore", "SYD": "Sydney", "SZX": "Shenzhen", "TPE": "Taipei",
    "UBP": "Ubon Ratchathani", "URT": "Surat Thani", "USM": "Samui", "UTH": "Udon Thani", "UTP": "U-Tapao",
    "VTE": "Vientiane", "XMN": "Xiamen", "ZRH": "Zurich",
}


@dataclasses.dataclass
class Item:
    kind: str                   # flight | standby | reserve | other
    label: str
    start: dt.datetime          # flight: เวลา sign-in ไม่ใช่เวลาเครื่องออก
    end: dt.datetime
    notes: dict = dataclasses.field(default_factory=dict)   # date → ข้อความใต้แถบ
    signin_day: dt.date | None = None                       # sign-in คืนก่อนวันบิน → ต้องเน้น

    @property
    def first(self):
        return self.start.date()

    @property
    def last(self):             # จบเที่ยงคืนพอดี = ไม่กินวันถัดไป
        return max(self.first, (self.end - dt.timedelta(microseconds=1)).date())


class BadCalendar(ValueError):
    pass


# ---------- iCal → อีเวนต์ ----------
def _text(s):
    return re.sub(r"\\(.)", lambda m: "\n" if m.group(1) in "nN" else m.group(1), s)


def _when(val, params):
    """→ (datetime เวลาไทย, ทั้งวัน?)"""
    val = val.strip()
    if len(val) == 8:
        return dt.datetime.strptime(val, "%Y%m%d").replace(tzinfo=TZ), True
    if val.endswith("Z"):
        return dt.datetime.strptime(val, "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc).astimezone(TZ), False
    zone = next((p[5:].strip('"') for p in params if p.upper().startswith("TZID=")), None)
    try:
        tz = ZoneInfo(zone) if zone else TZ
    except (KeyError, ValueError, OSError):
        raise BadCalendar(f"ไม่รู้จักเขตเวลา {zone}") from None
    return dt.datetime.strptime(val, "%Y%m%dT%H%M%S").replace(tzinfo=tz).astimezone(TZ), False


def _raw_events(text):
    if "BEGIN:VCALENDAR" not in text or "END:VCALENDAR" not in text:
        raise BadCalendar("ไม่ใช่ไฟล์ปฏิทิน หรือโหลดมาไม่ครบ")
    cur, nested = None, 0
    for ln in unfold(text):
        if ln == "BEGIN:VEVENT":
            cur, nested = {"EXDATE": []}, 0
        elif cur is None:
            continue
        elif ln.startswith("BEGIN:"):       # VALARM ข้างในมี DESCRIPTION ของตัวเอง — อย่าให้ทับของอีเวนต์
            nested += 1
        elif ln == "END:VEVENT":
            yield cur
            cur = None
        elif ln.startswith("END:"):
            nested -= 1
        elif not nested and ":" in ln:
            # ค่าพารามิเตอร์ที่อยู่ใน "..." มี : ได้ จึงแยกที่ : ตัวแรกนอกเครื่องหมายคำพูด
            m = re.match(r'((?:[^":]|"[^"]*")*):(.*)', ln, re.S)
            if not m:
                continue
            key, *params = m.group(1).split(";")
            key = key.upper()
            if key == "EXDATE":
                cur[key] += [_when(v, params)[0] for v in m.group(2).split(",")]
            elif key in ("DTSTART", "DTEND", "RECURRENCE-ID"):
                cur[key] = _when(m.group(2), params)
            elif key in ("SUMMARY", "DESCRIPTION", "STATUS", "CLASS", "RRULE", "UID"):
                cur[key] = m.group(2) if key == "RRULE" else _text(m.group(2))


def _repeat(rule, start, all_day, lo, hi):
    """ทุกครั้งของอีเวนต์ซ้ำในช่วง [lo, hi]."""
    if all_day:                              # UNTIL ของอีเวนต์ทั้งวันเป็นวันที่ล้วน → คิดแบบไม่มีเขตเวลา
        r = rrulestr(rule, dtstart=start.replace(tzinfo=None), ignoretz=True)
        return [d.replace(tzinfo=TZ) for d in r.between(lo.replace(tzinfo=None), hi.replace(tzinfo=None), inc=True)]
    return list(rrulestr(rule, dtstart=start).between(lo, hi, inc=True))


def events(text, lo, hi):
    """อีเวนต์ทั้งหมดที่ทับช่วง [lo, hi] → [{summary, description, start, end, all_day, private}], เรียงตามเวลา.
    คืน (รายการ, จำนวนอีเวนต์ในไฟล์ทั้งหมด). อีเวนต์ที่อ่านไม่ออก = raise ไม่ใช่ข้ามเงียบ ๆ."""
    raw = list(_raw_events(text))
    moved = {(e.get("UID"), e["RECURRENCE-ID"][0]) for e in raw if "RECURRENCE-ID" in e}
    out = []
    for e in raw:
        if e.get("STATUS", "").upper() == "CANCELLED" or "DTSTART" not in e:
            continue
        start, all_day = e["DTSTART"]
        end = e["DTEND"][0] if "DTEND" in e else start + dt.timedelta(days=1 if all_day else 0)
        length = end - start
        starts = [start]
        if "RRULE" in e and "RECURRENCE-ID" not in e:
            starts = [s for s in _repeat(e["RRULE"], start, all_day, lo - length, hi)
                      if s not in e["EXDATE"] and (e.get("UID"), s) not in moved]
        for s in starts:
            if s <= hi and s + length >= lo:
                out.append({"summary": e.get("SUMMARY", "").strip(), "description": e.get("DESCRIPTION", ""),
                            "start": s, "end": s + length, "all_day": all_day,
                            "private": e.get("CLASS", "").upper() in ("PRIVATE", "CONFIDENTIAL")})
    return sorted(out, key=lambda e: (e["start"], e["end"])), len(raw)


# ---------- อีเวนต์ → รายการบนปฏิทิน ----------
def _hm(t):
    return t.strftime("%H:%M")


def _leg(e):
    route, code = _ROUTE_RE.search(e["summary"]), _CODE_RE.search(e["summary"].upper())
    if not (route and code) or e["all_day"]:
        return None
    return dict(e, code=code.group(1), org=route.group(1).upper(), dst=route.group(2).upper())


def _signin(leg):
    """→ (เวลา sign-in, เป็นค่าประมาณ?) ของขาที่ออกจากบ้าน (เวลาในรายละเอียดเป็นเวลาไทยอยู่แล้ว)."""
    m = _SIGNIN_RE.search(leg["description"])
    if not m:
        return leg["start"] - SIGNIN_GUESS, True
    t = leg["start"].replace(hour=int(m.group(1)), minute=int(m.group(2)))
    return (t if t <= leg["start"] else t - dt.timedelta(days=1)), False


def _trip(legs):
    first, last = legs[0], legs[-1]
    stops = [s for leg in legs for s in (leg["org"], leg["dst"]) if s not in HOME]
    label = " · ".join(dict.fromkeys(CITY.get(s, s) for s in stops)) or "Bangkok"
    start, guessed = _signin(first) if first["org"] in HOME else (first["start"], False)
    it = Item("flight", label, start, last["end"])
    dep, arr = first["start"].date(), last["end"].date()
    if start.date() != dep:
        it.signin_day = start.date()
        it.notes[start.date()] = f"Sign-in {'~' if guessed else ''}{_hm(start)}"
    home = last["dst"] in HOME
    if home and dep == arr:
        it.notes[dep] = f"dep {_hm(first['start'])} · arr {_hm(last['end'])}"
    else:
        it.notes[dep] = f"{first['code']} dep {_hm(first['start'])}"
        if home:
            it.notes[arr] = f"{last['code']} arr {_hm(last['end'])}"
        else:                                # ขากลับยังไม่อยู่ในปฏิทิน: วันถัดไปจะโล่ง ต้องบอกว่าไม่ได้แปลว่าอยู่บ้าน
            it.notes[arr] = (it.notes[arr] + " · " if arr == dep else "") + "no return yet"
    return it


def items(evs):
    out, cur = [], []
    for e in evs:
        leg = _leg(e)
        if leg:
            if cur and (leg["org"] in HOME or leg["start"] - cur[-1]["end"] > MAX_LAYOVER):
                out.append(_trip(cur))
                cur = []
            cur.append(leg)
            if leg["dst"] in HOME:
                out.append(_trip(cur))
                cur = []
            continue
        name = e["summary"]
        kind = ("standby" if re.match(r"(standby|stby|sby)\b", name, re.I) else
                "reserve" if re.match(r"(reserve|rsv)\b", name, re.I) else "other")
        label = kind.capitalize() if kind != "other" else "Busy" if e["private"] else name or "Untitled"
        it = Item(kind, label, e["start"], e["end"])
        it.notes[it.first] = ("All day" if e["all_day"] else _hm(e["start"]) if e["start"] == e["end"]
                              else f"{_hm(e['start'])}–{_hm(e['end'])}")
        out.append(it)
    if cur:
        out.append(_trip(cur))
    return sorted(out, key=lambda i: i.start)


def load(text, first_day, last_day):
    """ข้อความ iCal → (รายการที่แตะช่วงวันนี้, จำนวนอีเวนต์ในไฟล์). เผื่อก่อน/หลัง เพื่อให้ทริปที่คร่อมขอบมีครบทุกขา."""
    lo = dt.datetime.combine(first_day, dt.time(), TZ) - dt.timedelta(days=30)
    hi = dt.datetime.combine(last_day, dt.time(), TZ) + dt.timedelta(days=30)
    evs, total = events(text, lo, hi)
    return [i for i in items(evs) if i.last >= first_day and i.first <= last_day], total
