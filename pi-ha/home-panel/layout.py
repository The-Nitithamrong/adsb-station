"""layout.py — วางทริปลงปฏิทิน (เดือน / 7 วัน) เป็นตัวเลขที่หน้าเว็บวาดตามได้เลย. ไม่มี I/O.

หน้าตาเดือนตามแบบที่เลือกไว้สำหรับ The Frame: ทริป = แถบเดียวยาวตลอดช่วงที่ไม่อยู่บ้าน, ชื่อเมืองเริ่มที่
ค่ำที่ Sign-in, ขากลับบอกแค่เวลาถึง, วันว่างเว้นว่าง, เริ่มสัปดาห์วันอาทิตย์.
"""
import datetime as dt

DAY = dt.timedelta(days=1)
DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December"]
LATE_H, EARLY_H = 20, 8          # Sign-in ตั้งแต่ 20:00 = ค่ำ (แถบเริ่มกลางช่อง) · ถึงก่อน 08:00 = แถบจบกลางช่อง
MAX_LANES = 3


def hm(t):
    return t.strftime("%H:%M")


def dow(d):
    return (d.weekday() + 1) % 7                    # อาทิตย์ = 0


def day_name(d):
    return DAYS[dow(d)]


def short(d):
    return f"{day_name(d)[:3]} {d.day} {MONTHS[d.month - 1][:3]}"


def midnight(d, tz):
    return dt.datetime.combine(d, dt.time(), tz)


def last_day(i):
    """วันสุดท้ายที่กินจริง (จบเที่ยงคืนพอดี = จบวันก่อน)."""
    return max(i["start"], i["end"] - dt.timedelta(minutes=1)).date()


def details(i):
    """บรรทัดในหน้าต่างรายละเอียด. ไม่บอกเวลาออกของขากลับ (ตามแบบที่เลือก: คนที่บ้านดูเวลาถึงพอ)."""
    if i["kind"] != "trip":
        a, b = i["start"].date(), last_day(i)
        when = "All day" if i["all_day"] else f"{hm(i['start'])}–{hm(i['end'])}"
        return [["Date", short(a) if a == b else f"{short(a)} – {short(b)}"], ["Time", when]]
    g, z = i["legs"][0], i["legs"][-1]
    out = []
    if g["sign"]:
        out.append(["Sign-in", f"{short(g['sign'].date())}, {hm(g['sign'])}"])
    out.append([f"{g['no']} departs", f"{short(g['dep'].date())}, {hm(g['dep'])}"])
    if z is not g or not i["home"]:
        out.append([f"Lands in {g['to_city']}",
                    f"{g['arr_local']} local time" if g["arr_local"] else f"{hm(g['arr'])} Bangkok time"])
    if i["home"]:
        out.append(["Back in Bangkok", f"{short(z['arr'].date())}, {hm(z['arr'])}"])
    else:
        out.append(["Return flight", "Not in the calendar yet"])
    return out


def _lanes(spans):
    """[(start, end)] เรียงแล้ว -> เลขแถวของแต่ละอัน ไม่ให้ทับกัน."""
    ends, out = [], []
    for a, b in spans:
        for n, e in enumerate(ends):
            if a >= e:
                ends[n] = b
                out.append(n)
                break
        else:
            out.append(len(ends))
            ends.append(b)
    return out


def _notes(i):
    """{วัน: (ข้อความ, เป็น Sign-in ค่ำก่อนบินไหม)} ใต้แถบ."""
    if i["kind"] != "trip":
        return {} if i["all_day"] else {i["start"].date(): (f"{hm(i['start'])}–{hm(i['end'])}", False)}
    g, z, out = i["legs"][0], i["legs"][-1], {}
    if g["sign"] and g["sign"].date() != g["dep"].date():
        out[g["sign"].date()] = (f"Sign-in {hm(g['sign'])}", True)
    if i["home"] and g["dep"].date() == z["arr"].date():
        out[g["dep"].date()] = (f"dep {hm(g['dep'])} · arr {hm(z['arr'])}", False)
        return out
    out[g["dep"].date()] = (f"{g['no']} dep {hm(g['dep'])}", False)
    if i["home"]:
        out[z["arr"].date()] = (f"{z['no']} arr {hm(z['arr'])}", False)
    return out


def month_range(year, month):
    a = dt.date(year, month, 1)
    b = dt.date(year + month // 12, month % 12 + 1, 1)
    return a, b


def month(items, year, mon, today):
    a, b = month_range(year, mon)
    first = a - DAY * dow(a)
    weeks, w = [], first
    while w < b:
        lo, hi = max(w, a), min(w + DAY * 7, b)              # ไม่วาดเลยขอบเดือน
        hit = [(n, i) for n, i in enumerate(items) if i["start"].date() < hi and last_day(i) >= lo]
        spans = [(max(i["start"].date(), lo), min(last_day(i), hi - DAY) + DAY) for _, i in hit]
        lanes = _lanes(spans)
        bars, notes, more = [], [], {}
        for (n, i), (s, e), lane in zip(hit, spans, lanes, strict=True):
            if lane >= MAX_LANES:
                for k in range((e - s).days):
                    more[(s - w).days + k] = more.get((s - w).days + k, 0) + 1
                continue
            real_s, real_e = i["start"].date(), last_day(i)
            x0, x1 = float((s - w).days), float((e - w).days)
            late = i["kind"] == "trip" and s == real_s and real_s != real_e and i["start"].hour >= LATE_H
            early = i["kind"] == "trip" and e - DAY == real_e and real_s != real_e and i["end"].hour < EARLY_H
            text = _notes(i)
            bars.append({"id": n, "kind": i["kind"], "label": i["title"], "lane": lane,
                         "x0": x0 + (.36 if late else 0), "x1": x1 - (.5 if early else 0),
                         "left": s == real_s, "right": e - DAY == real_e,
                         "time": " · ".join(text[d][0] for d in sorted(text) if s <= d < e)})
            for d, (t, sign) in text.items():
                if lo <= d < hi:
                    notes.append({"x": (d - w).days + (.36 if late and d == real_s else 0), "text": t, "sign": sign})
        weeks.append({"days": [{"n": (w + DAY * k).day, "date": (w + DAY * k).isoformat(), "in": lo <= w + DAY * k < hi,
                                "today": w + DAY * k == today, "past": w + DAY * k < today, "more": more.get(k, 0)}
                               for k in range(7)],
                      "bars": bars, "notes": notes, "lanes": min(MAX_LANES, max(lanes, default=0) + 1)})
        w += DAY * 7
    return {"title": MONTHS[mon - 1], "year": year, "days": DAYS, "weeks": weeks}


def _pieces(i):
    """แตกทริปเป็นช่วงสำหรับมุมมองรายชั่วโมง: sign-in / บินขาไป / ไม่อยู่บ้าน (รวมขากลับ บอกแค่เวลาถึง)."""
    if i["kind"] != "trip":
        return [(i["kind"], i["start"], i["end"])]
    g, out = i["legs"][0], []
    if g["sign"]:
        out.append(("sign", g["sign"], g["dep"]))
    out.append(("fly", g["dep"], g["arr"]))
    if i["end"] > g["arr"]:
        out.append(("away", g["arr"], i["end"]))
    return out


def week(items, start, today, tz):
    rows = []
    for k in range(7):
        d = start + DAY * k
        a, z = midnight(d, tz), midnight(d + DAY, tz)
        hit = [(n, i) for n, i in enumerate(items) if i["start"] < z and (i["end"] > a or i["start"] >= a)]
        lanes = _lanes([(max(i["start"], a), min(i["end"], z)) for _, i in hit])
        blocks, tag = [], None
        for (n, i), lane in zip(hit, lanes, strict=True):
            for kind, s, e in _pieces(i):
                if s >= z or e < a or (e == a and s < a):
                    continue
                x0, x1 = (max(s, a) - a) / DAY * 100, (min(e, z) - a) / DAY * 100
                t1, t2, right = i["title"], "", ""
                if kind == "sign":
                    if s.date() == d and e > z - dt.timedelta(hours=1):       # ค่ำก่อนบิน: เขียนไว้หน้าแถบ
                        tag = {"x": x0, "t1": i["title"], "t2": f"Sign-in {hm(s)}", "id": n, "lane": lane}
                        t1 = ""
                    else:
                        t1, t2 = ("Sign-in", hm(s)) if s.date() == d else ("", "")
                elif kind == "fly":
                    g = i["legs"][0]
                    t2 = f"arr {hm(e)}" if s.date() != d else (f"{g['no']} " if x1 - x0 > 14 else "") + f"dep {hm(s)}"
                elif kind == "away":
                    t1 = f"In {i['title'].split(' · ')[-1]}"
                    if e <= z and i["home"]:
                        right = f"Home {hm(e)}"
                else:
                    t2 = "All day" if i["all_day"] else f"{hm(i['start'])}–{hm(i['end'])}"
                blocks.append({"id": n, "kind": kind, "x0": round(x0, 3), "x1": round(x1, 3), "lane": lane,
                               "t1": t1, "t2": t2, "right": right, "left": s >= a, "stop": e <= z})
        rows.append({"n": d.day, "name": "Today" if d == today else day_name(d), "date": d.isoformat(),
                     "today": d == today, "past": d < today, "blocks": blocks, "tag": tag,
                     "lanes": max(lanes, default=0) + 1})
    end = start + DAY * 6
    a, b = MONTHS[start.month - 1], MONTHS[end.month - 1]
    title = f"{start.day}–{end.day} {a} {end.year}" if start.month == end.month else \
        f"{start.day} {a[:3]} – {end.day} {b[:3]} {end.year}"
    return {"title": title, "rows": rows}


def _day_word(d, now, evening):
    n = (d - now.date()).days
    return ("Tonight" if evening else "Today") if n == 0 else "Tomorrow" if n == 1 else short(d)


def upcoming(items, now):
    """การ์ดบนหน้าแรก: ทริปที่อยู่ระหว่างทาง หรือทริป/งานถัดไป. None = ไม่มีใน 14 วัน."""
    for i in items:
        if i["kind"] == "event" or i["end"] <= now or i["start"] > now + DAY * 14:
            continue
        if i["kind"] != "trip":
            on = i["start"] <= now
            return {"kind": i["kind"], "tag": "On duty" if on else "Next duty", "code": "",
                    "head": f"{'Now' if on else _day_word(i['start'].date(), now, i['start'].hour >= 18)} · {i['title']}",
                    "legs": [[hm(i["start"]), "Start"], [hm(i["end"]), "End"]]}
        g, z = i["legs"][0], i["legs"][-1]
        if i["start"] <= now:
            home = f"{_day_word(z['arr'].date(), now, z['arr'].hour >= 18)} {hm(z['arr'])}" if i["home"] else "date not set yet"
            return {"kind": "trip", "tag": "Away", "code": i["title"], "head": "Home " + home.replace("To", "to", 1), "legs": []}
        first = g["sign"] or g["dep"]
        word = _day_word(first.date(), now, first.hour >= 18)
        return {"kind": "trip", "tag": "Next flight", "code": g["no"],
                "head": f"{word} · {'Sign-in' if g['sign'] else 'Departs'} {hm(first)}",
                "legs": [[f"{g['from_city']} {hm(g['dep'])}", short(g["dep"].date())],
                         [f"{g['to_city']} {g['arr_local'] or hm(g['arr'])}",
                          "local time" if g["arr_local"] else "Bangkok time"]]}
    return None
