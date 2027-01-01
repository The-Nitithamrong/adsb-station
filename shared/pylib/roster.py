"""roster.py — อ่านปฏิทิน Google (iCal) แล้วแปลงเป็น "ทริป" ที่คนในบ้านอ่านรู้เรื่อง. stdlib ล้วน.

ใช้ร่วมกันโดย pi-ha/home-panel (จอทัช) และตัววาดปฏิทินอื่นๆ. ไม่มี I/O ในไฟล์นี้: รับข้อความ ICS เข้ามา.

    events = parse_ics(text)                      # VEVENT ดิบ (เวลาเป็น aware datetime)
    items  = build_items(events, start, end)      # ทริป / Standby / Reserve / กิจกรรม ในช่วงวันที่

กติกาที่ต้องระวัง (มาจากปฏิทินจริง):
  - 1 event = 1 leg, ชื่อ "✈ TG999 BKK→XXX", เวลา Sign-in อยู่ใน description เป็นเวลาท้องถิ่น
  - ออกหลังเที่ยงคืน → Sign-in เป็น "ค่ำวันก่อน" (นาฬิกา Sign-in มากกว่านาฬิกาออก)
  - legs ต่อกันจนกลับฐาน = ทริปเดียว (วันพักต่างเมืองไม่มี event แต่คนไม่อยู่บ้าน)
"""
import datetime as dt
import re
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Bangkok")
BASES = {"BKK", "DMK"}
MAX_GAP = dt.timedelta(days=10)          # leg ถัดไปห่างเกินนี้ = ไม่ใช่ทริปเดียวกัน (ข้อมูลขาด)
MAX_SIGNIN = dt.timedelta(hours=6)       # Sign-in ก่อนออกเกินนี้ = อ่านผิด ไม่ใช้

CITY = {
    "BKK": "Bangkok", "DMK": "Bangkok", "HKT": "Phuket", "CNX": "Chiang Mai", "CEI": "Chiang Rai",
    "KBV": "Krabi", "HDY": "Hat Yai", "USM": "Ko Samui", "UTH": "Udon Thani", "KKC": "Khon Kaen",
    "UBP": "Ubon Ratchathani", "URT": "Surat Thani", "NRT": "Tokyo", "HND": "Tokyo", "KIX": "Osaka",
    "NGO": "Nagoya", "FUK": "Fukuoka", "CTS": "Sapporo", "SDJ": "Sendai", "OKA": "Okinawa",
    "ICN": "Seoul", "PUS": "Busan", "TPE": "Taipei", "KHH": "Kaohsiung", "HKG": "Hong Kong",
    "PVG": "Shanghai", "PEK": "Beijing", "PKX": "Beijing", "CAN": "Guangzhou", "KMG": "Kunming",
    "CTU": "Chengdu", "TFU": "Chengdu", "XMN": "Xiamen", "CSX": "Changsha", "CKG": "Chongqing",
    "SZX": "Shenzhen", "MFM": "Macau", "SIN": "Singapore", "KUL": "Kuala Lumpur", "PEN": "Penang",
    "CGK": "Jakarta", "DPS": "Bali", "MNL": "Manila", "SGN": "Ho Chi Minh City", "HAN": "Hanoi",
    "DAD": "Da Nang", "RGN": "Yangon", "MDL": "Mandalay", "PNH": "Phnom Penh", "SAI": "Siem Reap",
    "VTE": "Vientiane", "LPQ": "Luang Prabang", "DEL": "Delhi", "BOM": "Mumbai", "MAA": "Chennai",
    "BLR": "Bengaluru", "CCU": "Kolkata", "HYD": "Hyderabad", "GAY": "Gaya", "VNS": "Varanasi",
    "AMD": "Ahmedabad", "COK": "Kochi", "KTM": "Kathmandu", "DAC": "Dhaka", "CMB": "Colombo",
    "MLE": "Male", "LHE": "Lahore", "KHI": "Karachi", "ISB": "Islamabad", "DXB": "Dubai",
    "AUH": "Abu Dhabi", "DOH": "Doha", "BAH": "Bahrain", "KWI": "Kuwait", "MCT": "Muscat",
    "JED": "Jeddah", "RUH": "Riyadh", "IST": "Istanbul", "TLV": "Tel Aviv", "LHR": "London",
    "LGW": "London", "CDG": "Paris", "FRA": "Frankfurt", "MUC": "Munich", "ZRH": "Zurich",
    "VIE": "Vienna", "BRU": "Brussels", "MXP": "Milan", "FCO": "Rome", "CPH": "Copenhagen",
    "ARN": "Stockholm", "OSL": "Oslo", "HEL": "Helsinki", "AMS": "Amsterdam", "MAD": "Madrid",
    "BCN": "Barcelona", "ATH": "Athens", "SVO": "Moscow", "SYD": "Sydney", "MEL": "Melbourne",
    "BNE": "Brisbane", "PER": "Perth", "AKL": "Auckland", "JNB": "Johannesburg", "NBO": "Nairobi",
    "LAX": "Los Angeles", "SFO": "San Francisco", "SEA": "Seattle", "JFK": "New York",
    "YVR": "Vancouver", "YYZ": "Toronto",
}

_LEG = re.compile(r"\b([A-Z][A-Z0-9]\d{1,4}[A-Z]?)\s+([A-Z]{3})\s*(?:→|->|–|-)\s*([A-Z]{3})\b")
_CLOCK = r":\s*(\d{1,2}):(\d{2})L"
_WD = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}


def city(code):
    return CITY.get(code, code)


# ---------------- ICS ----------------
def _unfold(text):
    out = []
    for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if ln[:1] in (" ", "\t") and out:
            out[-1] += ln[1:]
        else:
            out.append(ln)
    return out


def _unescape(v):
    return re.sub(r"\\([nN,;\\])", lambda m: "\n" if m[1] in "nN" else m[1], v)


def _when(val, params):
    """(aware datetime เวลาไทย, all_day). date-only = เที่ยงคืนเวลาไทย."""
    if params.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", val):
        return dt.datetime.strptime(val[:8], "%Y%m%d").replace(tzinfo=TZ), True
    d = dt.datetime.strptime(val.rstrip("Z")[:15], "%Y%m%dT%H%M%S")
    if val.endswith("Z"):
        d = d.replace(tzinfo=dt.timezone.utc)
    else:
        try:
            d = d.replace(tzinfo=ZoneInfo(params["TZID"]))
        except (KeyError, ValueError, OSError):
            d = d.replace(tzinfo=TZ)
    return d.astimezone(TZ), False


def parse_ics(text):
    """list ของ dict: uid summary desc start end all_day rrule exdates recur_id. ข้าม event ที่อ่านไม่ได้."""
    if "BEGIN:VCALENDAR" not in text:
        raise ValueError("not an iCalendar file")
    events, cur, depth = [], None, 0
    for ln in _unfold(text):
        if ln == "BEGIN:VEVENT":
            cur, depth = {"uid": "", "summary": "", "desc": "", "exdates": set(), "rrule": None,
                          "recur_id": None, "status": ""}, 0
            continue
        if cur is None or ":" not in ln:
            continue
        if ln == "END:VEVENT":
            if cur.get("start") and cur["status"] != "CANCELLED":
                if cur.get("end") is None:
                    cur["end"] = cur["start"] + (dt.timedelta(days=1) if cur["all_day"] else dt.timedelta())
                events.append(cur)
            elif cur.get("recur_id"):            # ครั้งที่ถูกยกเลิกของ event ซ้ำ
                cur["cancelled"] = True
                events.append(cur)
            cur = None
            continue
        depth += ln.startswith("BEGIN:")         # VALARM ฯลฯ ข้างในมี DESCRIPTION ของตัวเอง
        depth -= ln.startswith("END:")
        if depth or ln.startswith("END:"):
            continue
        head, _, val = _split(ln)
        name, *plist = head.split(";")
        params = {k.upper(): v.strip('"') for k, v in (p.split("=", 1) for p in plist if "=" in p)}
        name = name.upper()
        try:
            if name in ("SUMMARY", "DESCRIPTION"):
                cur["desc" if name == "DESCRIPTION" else "summary"] = _unescape(val)
            elif name == "UID":
                cur["uid"] = val
            elif name == "STATUS":
                cur["status"] = val.upper()
            elif name == "DTSTART":
                cur["start"], cur["all_day"] = _when(val, params)
            elif name == "DTEND":
                cur["end"] = _when(val, params)[0]
            elif name == "RRULE":
                cur["rrule"] = dict(kv.split("=", 1) for kv in val.upper().split(";") if "=" in kv)
            elif name == "EXDATE":
                cur["exdates"] |= {_when(v, params)[0] for v in val.split(",")}
            elif name == "RECURRENCE-ID":
                cur["recur_id"] = _when(val, params)[0]
        except ValueError:
            continue
    return events


def _split(ln):
    """แยก NAME;PARAM="a:b":VALUE โดยไม่หลงเครื่องหมาย : ในเครื่องหมายคำพูด."""
    quoted = False
    for i, ch in enumerate(ln):
        if ch == '"':
            quoted = not quoted
        elif ch == ":" and not quoted:
            return ln[:i], ":", ln[i + 1:]
    return ln, "", ""


def _repeat(e, start, end):
    """ขยาย RRULE (DAILY/WEEKLY/MONTHLY/YEARLY) เป็นครั้งๆ ที่ตกในช่วง [start, end)."""
    r = e["rrule"]
    freq, step = r.get("FREQ"), max(1, int(r.get("INTERVAL", "1") or 1))
    count = int(r["COUNT"]) if r.get("COUNT", "").isdigit() else None
    until = None
    if r.get("UNTIL"):
        until, whole = _when(r["UNTIL"], {})
        until += dt.timedelta(days=1) if whole else dt.timedelta(seconds=1)
    s0, days = e["start"], {_WD[x] for x in r.get("BYDAY", "").split(",") if x in _WD}
    n, d = 0, s0.date()
    if freq not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
        yield s0
        return
    monday = d - dt.timedelta(days=d.weekday())
    while True:
        s = dt.datetime.combine(d, s0.timetz())
        if s >= end or (until and s >= until) or (count is not None and n >= count):
            return
        if freq == "DAILY":
            hit = (d - s0.date()).days % step == 0 and (not days or d.weekday() in days)
        elif freq == "WEEKLY":
            hit = d.weekday() in (days or {s0.weekday()}) and ((d - monday).days // 7) % step == 0
        elif freq == "MONTHLY":
            hit = d.day == s0.day and ((d.year - s0.year) * 12 + d.month - s0.month) % step == 0
        else:
            hit = (d.month, d.day) == (s0.month, s0.day) and (d.year - s0.year) % step == 0
        if hit:
            n += 1
            if s + (e["end"] - e["start"]) >= start:
                yield s
        d += dt.timedelta(days=1)


# ---------------- event -> leg / trip ----------------
def _clock(label, desc):
    m = re.search(label + _CLOCK + r"(?:\s+([A-Z]{3}))?", desc, re.I)
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        return None
    return int(m[1]) * 60 + int(m[2]), m[3]


def _leg(e):
    m = _LEG.search(e["summary"])
    if not m:
        return None
    leg = {"no": m[1], "from": m[2], "to": m[3], "dep": e["start"], "arr": e["end"], "sign": None, "arr_local": None,
           "from_city": city(m[2]), "to_city": city(m[3])}
    sign, dep, arr = (_clock(x, e["desc"]) for x in ("Sign-?in", "Departure", "Arrival"))
    if sign:
        # นาฬิกาออก ณ สถานีต้นทาง: จาก description ถ้ามี ไม่งั้นใช้เวลาไทย (ถูกเมื่อออกจากฐาน)
        d = dep[0] if dep else (leg["dep"].hour * 60 + leg["dep"].minute if m[2] in BASES else None)
        if d is not None:
            before = dt.timedelta(minutes=(d - sign[0]) % 1440)     # ข้ามเที่ยงคืนถูกเสมอ
            if before <= MAX_SIGNIN:
                leg["sign"] = leg["dep"] - before
    if arr:
        leg["arr_local"] = f"{arr[0] // 60:02d}:{arr[0] % 60:02d}"
    return leg


def _trips(legs):
    legs.sort(key=lambda x: x["dep"])
    out, cur = [], []
    for g in legs:
        if cur and (cur[-1]["to"] != g["from"] or cur[-1]["to"] in BASES or g["dep"] - cur[-1]["arr"] > MAX_GAP):
            out.append(cur)
            cur = []
        cur.append(g)
    if cur:
        out.append(cur)
    res = []
    for t in out:
        names = []
        for g in t:
            if g["to"] not in BASES and city(g["to"]) not in names:
                names.append(city(g["to"]))
        # มีแต่ขากลับ (ปฏิทินเริ่มกลางทริป): ใช้เมืองที่ออกมา
        res.append({"kind": "trip", "title": " · ".join(names) or city(t[0]["from"]), "legs": t, "all_day": False,
                    "start": t[0]["sign"] or t[0]["dep"], "end": t[-1]["arr"], "home": t[-1]["to"] in BASES})
    return res


def build_items(events, start, end):
    """รายการเรียงตามเวลา ที่ทับช่วง [start, end) — kind: trip | standby | reserve | event."""
    moved = {(e["uid"], e["recur_id"]) for e in events if e["recur_id"]}
    margin = dt.timedelta(days=15)               # ดึง leg รอบๆ มาด้วย ทริปที่คาบขอบเดือนจะได้ครบ
    legs, items = [], []
    for e in events:
        if e.get("cancelled"):
            continue
        g = _leg(e)
        if g:
            if e["end"] >= start - margin and e["start"] < end + margin:
                legs.append(g)
            continue
        dur = e["end"] - e["start"]
        for s in (_repeat(e, start, end) if e["rrule"] else [e["start"]]):
            if s in e["exdates"] or (e["rrule"] and (e["uid"], s) in moved):
                continue
            low = e["summary"].strip().lower()
            kind = "standby" if low.startswith("standby") else "reserve" if low.startswith("reserve") else "event"
            title = {"standby": "Standby", "reserve": "Reserve"}.get(kind) or e["summary"].strip() or "Busy"
            items.append({"kind": kind, "title": title, "start": s, "end": s + dur, "all_day": e["all_day"]})
    items += _trips(legs)
    items = [i for i in items if i["start"] < end and (i["end"] > start or i["start"] >= start)]
    return sorted(items, key=lambda i: (i["start"], i["kind"] != "trip", i["end"]))
