#!/usr/bin/env python3
"""draw.py — วาดปฏิทินเดือนเป็นภาพ 3840×2160 สำหรับโหมดภาพศิลปะของ The Frame.

ภาพนี้อาจค้างบนทีวีหลายวันถ้าส่งใหม่ไม่ได้ จึงออกแบบให้ดูออกเองว่าเก่า: วงกลมดำอยู่ที่ "วันที่วาด" และมุมขวาล่าง
บอกเวลาที่อ่านปฏิทิน. ห้ามเขียนคำว่า today ลงในภาพ เพราะพรุ่งนี้มันจะผิดทันที.
"""
import datetime as dt, functools, os, unicodedata

from PIL import Image, ImageDraw, ImageFont, features

FONTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
W, H = 3840, 2160
BG, INK, MUTED, LINE, RED = "#F3EEE4", "#2B2A33", "#77717A", "#D8D0C2", "#B4472F"
FLIGHT = "#4B2E83"
STYLE = {"flight": (FLIGHT, "#FFFFFF"), "standby": ("#E3B04B", INK), "reserve": ("#A9BFB2", INK),
         "other": ("#CFC6D8", INK)}
RANK = {"flight": 0, "standby": 1, "reserve": 1, "other": 2}
X0, X1, Y0, Y1 = 170, W - 170, 440, 2050
CW = (X1 - X0) / 7
MAX_ROWS = 6
LOOK_AHEAD = 7              # ปลายเดือนก็ต้องเห็นล่วงหน้าอย่างน้อยเท่านี้
MONTHS = ("January February March April May June July August September October November December").split()
SHORT = [m[:3] for m in MONTHS]
DAYS = "Sunday Monday Tuesday Wednesday Thursday Friday Saturday".split()


def shaping_ok():
    """False = Pillow ตัวนี้จัดสระ/วรรณยุกต์ไทยไม่ได้ (ขาด libraqm/fribidi) → ตัวหนังสือจะซ้อนกัน."""
    return bool(features.check("raqm"))


@functools.lru_cache(None)
def font(weight, size):
    return ImageFont.truetype(os.path.join(FONTS, f"IBMPlexSansThai-{weight}.ttf"), size)


@functools.lru_cache(None)
def _drawable(ch):
    if unicodedata.category(ch)[0] in "ZM" or ch == "\u200b":
        return True
    f = font("Medium", 40)
    return bytes(f.getmask(ch)) != bytes(f.getmask("\U0010fffd")) and unicodedata.category(ch)[0] != "C"


def clean(s):
    """ตัด emoji และอักษรที่ฟอนต์ไม่มี ไม่งั้นขึ้นเป็นกล่องสี่เหลี่ยม."""
    return " ".join("".join(c if _drawable(c) else " " for c in " ".join(s.split())).split())


def fit(s, f, width):
    if f.getlength(s) <= width:
        return s
    while s and f.getlength(s + "…") > width:
        s = s[:-1]
    return s.rstrip() + "…" if s.rstrip() else ""


def weeks(today):
    """วันอาทิตย์แรกของแต่ละแถว: ทั้งเดือนของ today + ต่อท้ายจนเห็นล่วงหน้าครบ LOOK_AHEAD วัน."""
    first = today.replace(day=1)
    sunday = first - dt.timedelta(days=(first.weekday() + 1) % 7)
    end = (first + dt.timedelta(days=32)).replace(day=1) - dt.timedelta(days=1)
    end = max(end, today + dt.timedelta(days=LOOK_AHEAD))
    out = []
    while sunday <= end:
        out.append(sunday)
        sunday += dt.timedelta(days=7)
    return out[-MAX_ROWS:]      # เกิน 6 แถวเกิดได้เฉพาะปลายเดือน → แถวที่ตัดคือสัปดาห์ที่ผ่านไปแล้ว


def span(today):
    w = weeks(today)
    return w[0], w[-1] + dt.timedelta(days=6)


def lanes(items, sunday):
    """จัดรายการของสัปดาห์ลงชั้นที่ไม่ทับกัน — เที่ยวบินได้ชั้นก่อนเสมอ จะได้ไม่มีวันถูกยุบเป็น "+N"."""
    rows, sat = [], sunday + dt.timedelta(days=6)
    here = [i for i in items if i.first <= sat and i.last >= sunday]
    for it in sorted(here, key=lambda i: (RANK[i.kind], i.start)):
        for row in rows:
            if all(it.last < o.first or it.first > o.last for o in row):
                row.append(it)
                break
        else:
            rows.append([it])
    return rows


def render(items, today, read_at):
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    rows = weeks(today)
    rh = (Y1 - Y0) / len(rows)

    d.text((X0, 120), MONTHS[today.month - 1], font=font("SemiBold", 170), fill=INK, anchor="lt")
    d.text((X1, 125), str(today.year), font=font("Light", 150), fill=MUTED, anchor="rt")
    for i, n in enumerate(DAYS):
        d.text((X0 + i * CW + 22, Y0 - 30), n, font=font("Medium", 44), fill=RED if i in (0, 6) else MUTED, anchor="ls")

    for r, sunday in enumerate(rows):
        y = Y0 + r * rh
        d.line((X0, y, X1, y), fill=LINE, width=3)
        for c in range(7):
            day, x = sunday + dt.timedelta(days=c), X0 + c * CW
            if day == today:
                d.ellipse((x + 8, y + 14, x + 92, y + 98), fill=INK)
                d.text((x + 50, y + 56), str(day.day), font=font("SemiBold", 56), fill=BG, anchor="mm")
            elif day.month == today.month:
                d.text((x + 22, y + 56), str(day.day), font=font("Medium", 60), fill=RED if c in (0, 6) else INK, anchor="lm")
            else:                       # เดือนข้างเคียง: จางกว่าและมีชื่อเดือน กันอ่านผิดเดือน
                d.text((x + 22, y + 56), f"{day.day} {SHORT[day.month - 1]}", font=font("Regular", 46), fill=MUTED, anchor="lm")
        all_lanes = lanes(items, sunday)
        shown = [(n, it) for n, row in enumerate(all_lanes[:2]) for it in row]
        for n, it in shown:             # ย่อเฉพาะรายการที่มีวันชนกับรายการอื่น ที่เหลือใช้ขนาดเต็มให้อ่านได้จากไกล
            crowded = any(o is not it and o.first <= it.last and o.last >= it.first for _, o in shown)
            _bar(d, it, sunday, y + 100 + n * 82, crowded)
        for c in range(7):              # ใส่ไม่พอ → บอกจำนวน ไม่ปล่อยให้หายเงียบ
            day = sunday + dt.timedelta(days=c)
            more = sum(i.first <= day <= i.last for row in all_lanes[2:] for i in row)
            if more:
                d.text((X0 + (c + 1) * CW - 18, y + 56), f"+{more} more", font=font("SemiBold", 34), fill=RED, anchor="rm")

    d.text((X0, 2105), "All times Bangkok", font=font("Regular", 38), fill=MUTED, anchor="ls")
    d.text((X1, 2105), f"Calendar data as of {read_at.day} {SHORT[read_at.month - 1]} {read_at.year}, {read_at:%H:%M}",
           font=font("Regular", 38), fill=MUTED, anchor="rs")
    return im


def _bar(d, it, sunday, y, small):
    bh, label_f, note_f, note_b, drop = ((46, font("SemiBold", 34), font("Medium", 30), font("SemiBold", 30), 19) if small else
                                         (84, font("SemiBold", 50), font("Medium", 42), font("SemiBold", 42), 36))
    fill, ink = STYLE[it.kind]
    c0, c1 = max(0, (it.first - sunday).days), min(6, (it.last - sunday).days)
    starts, ends = it.first >= sunday, (it.last - sunday).days <= 6
    evening = it.first != it.last and it.start.hour >= 20         # เริ่มค่ำแล้วข้ามคืน → แถบเริ่มกลางช่อง
    dawn = it.first != it.last and it.end.hour < 8 and it.end.date() == it.last
    a = X0 + c0 * CW + ((CW * .36 if evening else 14) if starts else 0)
    b = X0 + (c1 + 1) * CW - ((CW * .5 if dawn else 14) if ends else 0)
    d.rounded_rectangle((a, y, b, y + bh), radius=min(22, bh // 2), fill=fill, corners=(starts, ends, ends, starts))
    d.text((a + (24 if starts else 22), y + bh / 2 + 3), fit(clean(it.label) or "Untitled", label_f, b - a - 40),
           font=label_f, fill=ink, anchor="lm")
    marks = sorted((day - sunday).days for day in it.notes)
    for day, note in it.notes.items():
        c = (day - sunday).days
        if 0 <= c <= 6:
            hot = day == it.signin_day
            x = X0 + c * CW + (CW * .36 + 10 if evening and day == it.first else 22)
            nxt = min((m for m in marks if m > c), default=max(c, c1) + 1)      # ข้อความยาวล้ำได้ถึงข้อความถัดไปของแถบเดียวกัน
            d.text((x, y + bh + drop), fit(note, note_b if hot else note_f, X0 + min(nxt, 7) * CW - x - 8),
                   font=note_b if hot else note_f, fill=FLIGHT if hot else INK, anchor="lm")
