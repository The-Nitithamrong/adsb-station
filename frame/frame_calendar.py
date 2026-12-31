#!/usr/bin/env python3
"""frame_calendar.py — วาดปฏิทินแล้วส่งขึ้นโหมดภาพศิลปะของ Samsung The Frame. วิธีติดตั้ง/ใช้: frame/README.md

  setup [IP]     จับคู่กับทีวีครั้งแรก (บอกรุ่นทีวีให้ด้วย)      sync        วาด + ส่งถ้ามีอะไรเปลี่ยน (timer เรียก)
  check          ดูสถานะ ไม่แก้อะไร                              preview F   วาดลงไฟล์ ไม่แตะทีวี
  rotate N       ให้ทีวีฉายวนรูปใน My Photos ทุก N นาที (0 = ปิด)
  off / on       เอารูปปฏิทินออกจากทีวีแล้วพัก / กลับมาส่งต่อ

กติกาที่ห้ามพัง:
  - ลบได้เฉพาะรูปที่เราส่งเอง: ต้องมี id อยู่ในสมุดของเรา "และ" ลายเซ็นรูป (วันที่+ขนาด) ยังตรง. ทีวีอาจใช้ id ซ้ำ
    กับรูปครอบครัวที่เพิ่มทีหลังได้ — id อย่างเดียวจึงไม่พอ
  - ส่งรูปใหม่สำเร็จและเห็นในทีวีแล้วเท่านั้น ถึงลบรูปเก่า
  - อ่านปฏิทินไม่ได้นานเกิน DROP_AFTER → เอารูปออก: ไม่มีปฏิทินยังดีกว่าปฏิทินผิด
"""
import contextlib, datetime as dt, fcntl, hashlib, io, json, os, sys, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "shared", "pylib"), os.path.join(HERE, "..", "agenda")]
import draw, frame_roster as roster, notify, tv  # noqa: E402
from agenda_fetch import load_env  # noqa: E402

ENV_FILE = "/etc/fr24-watchdog.env"
HOME = os.environ.get("FRAME_HOME", "/home/arin")       # อยู่บน Pi เท่านั้น ห้ามเข้า repo (public)
STATE_F = os.path.join(HOME, "frame_tv_state.json")
TOKEN_F = os.path.join(HOME, "frame_tv_token.txt")
SEND_FROM_H = 5                 # 00:00–05:00 ไม่ยุ่งกับทีวี — ยังไม่รู้ว่าการต่อเข้าไปปลุกจอไหม
DROP_AFTER = 36 * 3600
# เหตุการณ์เดียวกันแจ้งครั้งเดียว หลังเป็นต่อเนื่องนานเท่านี้ (ทีวีปิดเป็นเรื่องปกติ จึงรอนานกว่า)
ALERT_AFTER = {"pair": 0, "full": 0, "calendar": 6 * 3600, "send": 3 * 3600, "off": 24 * 3600}
ADVICE = {"pair": "ต้องจับคู่ใหม่: เปิดทีวีแล้วรัน frame_calendar.py setup บน Pi",
          "full": "ลบรูปที่ไม่ใช้ใน My Photos บนทีวี",
          "calendar": "อ่าน Google Calendar ไม่ได้ เช็คลิงก์ GCAL_ICS_URL",
          "send": "ทีวีไม่รับรูป อาจเพราะเฟิร์มแวร์ใหม่ ดู journalctl -u adsb-frame-calendar",
          "off": "ติดต่อทีวีไม่ได้ เช็คว่าเสียบปลั๊กและต่อเน็ตวงเดียวกับ Pi"}


def log(*a):
    print("frame:", *a, flush=True)


def now():
    return dt.datetime.now(roster.TZ)


# ---------- สมุดบันทึก ----------
def load_state():
    try:
        with open(STATE_F) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}           # ไฟล์เสีย = ปล่อยให้ raise: เริ่มจากศูนย์แปลว่าลืมรูปที่ค้างบนทีวี


def save(st):
    tmp = STATE_F + ".tmp"
    with open(os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), "w") as f:
        json.dump(st, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, STATE_F)


@contextlib.contextmanager
def lock():
    with open(STATE_F + ".lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


# ---------- ปฏิทิน ----------
def fetch():
    url = os.environ.get("GCAL_ICS_URL") or load_env(ENV_FILE).get("GCAL_ICS_URL")
    if not url:
        raise roster.BadCalendar("ยังไม่ตั้ง GCAL_ICS_URL")
    with urllib.request.urlopen(url, timeout=20) as r:
        return r.read().decode("utf-8", "replace")


def picture(t, st=None):
    """→ (ภาพ, ลายเซ็นเนื้อหา). ลายเซ็นไม่รวมเวลาที่อ่าน ไม่งั้นต้องส่งใหม่ทุกครึ่งชั่วโมง."""
    today = t.date()
    items, total = roster.load(fetch(), *draw.span(today))
    if not total and (st or {}).get("events"):
        raise roster.BadCalendar("ปฏิทินว่างเปล่าทั้งที่เคยมีรายการ")
    if st is not None:
        st["events"] = total
    sig = hashlib.sha256(repr((today, [(i.kind, i.label, i.start, i.end, sorted(i.notes.items())) for i in items]))
                         .encode()).hexdigest()
    return draw.render(items, today, t), sig


def jpeg(im):
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=94, subsampling=0)     # subsampling=0: ตัวหนังสือสีบนพื้นสีไม่เลอะ
    return buf.getvalue()


# ---------- ทีวี ----------
def adopt_lost(st, on_tv):
    """รอบก่อนส่งรูปแล้วไม่ได้คำยืนยัน → หารูปนั้นจากวันที่ที่เราประทับไว้ ถ้าเจอก็รับเข้าสมุด."""
    p = st.get("pending")
    if not p:
        return
    new = {i: s for i, s in on_tv.items() if i not in p["before"]}
    mine = {i: s for i, s in new.items() if s[0] == p["date"]}
    st["ours"].update(mine)
    if mine:
        log(f"เจอรูปที่ส่งค้างไว้ {len(mine)} รูป")
    elif any(s[0] for s in new.values()):
        log("รอบก่อนส่งไม่จบ และมีรูปใหม่บนทีวีที่ยืนยันไม่ได้ว่าเป็นของเรา — ไม่แตะ")
    st["pending"] = None
    save(st)


def drop_old(st, frame, on_tv, keep=None):
    old = []
    for i, sig in list(st["ours"].items()):
        if i == keep:
            continue
        if on_tv.get(i) == sig:
            old.append(i)
        else:                       # ถูกลบไปแล้ว หรือ id นี้กลายเป็นรูปอื่น → เลิกนับเป็นของเรา ห้ามลบ
            del st["ours"][i]
    if old:
        frame.delete(old)
        left = frame.pictures()
        for i in old:
            if i not in left:
                del st["ours"][i]
        if any(i in left for i in old):
            log("ทีวียังไม่ลบรูปเก่า จะลองใหม่รอบหน้า")
    save(st)


def send(st, im, t):
    with tv.Frame(st["ip"], TOKEN_F) as frame:
        on_tv = frame.pictures()
        adopt_lost(st, on_tv)
        stamp = t.strftime("%Y:%m:%d %H:%M:%S")
        st["pending"] = {"date": stamp, "before": sorted(on_tv)}
        save(st)                    # จดก่อนส่ง: ไฟดับกลางทางก็ยังตามเก็บรูปได้
        new = frame.upload(jpeg(im), stamp)
        on_tv = frame.pictures()
        if new not in on_tv:
            raise tv.TVError("send", "ทีวีบอกว่ารับแล้ว แต่ไม่เห็นรูปในรายการ")
        st["ours"][new], st["pending"] = on_tv[new], None
        save(st)

        # ให้ปฏิทินอยู่ในการฉายวนต่อ. ส่วนนี้พลาดได้โดยรูปใหม่ยังอยู่บนทีวีครบ จึงไม่นับเป็นส่งไม่สำเร็จ
        rotation = None
        try:
            rotation = frame.rotation()
            if rotation[0] and rotation[1] == tv.FAVOURITES:
                frame.favourite(new)            # ฉายวนเฉพาะรูปโปรด → ปฏิทินต้องเป็นรูปโปรดด้วย
            if frame.showing() in st["ours"]:
                frame.show(new)                 # กำลังโชว์ปฏิทินเก่า → เปลี่ยนก่อนลบ จอจะได้ไม่ว่าง
        except tv.TVError as e:
            log("จัดการฉายวนไม่ได้:", e)
        drop_old(st, frame, on_tv, keep=new)
        try:
            if rotation and rotation[0] and frame.rotation()[0] != rotation[0]:
                frame.rotate(*rotation)
                log("เปิดฉายวนกลับตามเดิม")
        except tv.TVError as e:
            log("เปิดฉายวนกลับไม่ได้:", e)


def find_tv(st):
    ip = tv.locate(st["ip"], st["id"])
    if not ip:
        raise tv.TVError("off", "ไม่เจอทีวีในวงแลน")
    if ip != st["ip"]:
        log("ทีวีได้ IP ใหม่ — ตามเจอแล้ว")
        st["ip"] = ip
        save(st)


# ---------- แจ้งเตือน ----------
def failed(st, kind, detail, ts):
    log(f"ไม่สำเร็จ ({kind}): {detail}")
    f = st.get("fail") or {"since": ts, "alerted": False}
    f["kind"] = kind
    if not f["alerted"] and ts - f["since"] >= ALERT_AFTER[kind]:
        since = dt.datetime.fromtimestamp(f["since"], roster.TZ)
        notify.telegram(f"🖼 ปฏิทินบน The Frame ไม่อัปเดตตั้งแต่ {since:%d/%m %H:%M}\n{ADVICE[kind]}")
        f["alerted"] = True
    st["fail"] = f
    save(st)


def worked(st, ts):
    if (st.get("fail") or {}).get("alerted"):
        notify.telegram("🖼 ปฏิทินบน The Frame กลับมาอัปเดตแล้ว")
    st["fail"], st["ok_ts"] = None, ts
    save(st)


# ---------- คำสั่ง ----------
def cmd_sync():
    st = load_state()
    if not st.get("id"):
        log("ยังไม่ได้จับคู่กับทีวี (รัน setup) — ข้าม")
        return 0
    if st.get("paused"):
        log("พักอยู่ (สั่ง on เพื่อส่งต่อ) — ข้าม")
        return 0
    t = now()
    ts = t.timestamp()
    try:
        im, sig = picture(t, st)
        st["read_ts"] = ts
    except Exception as e:          # เน็ต, ไฟล์เสีย, อีเวนต์ที่อ่านไม่ออก — ทุกแบบแปลว่า "ไม่มีข้อมูลที่เชื่อได้"
        # ห้ามพิมพ์ e ดิบ: ข้อความจาก urllib อาจมีลิงก์ปฏิทินลับ
        failed(st, "calendar", str(e) if isinstance(e, roster.BadCalendar) else type(e).__name__, ts)
        if st["ours"] and ts - st.get("read_ts", ts) > DROP_AFTER and t.hour >= SEND_FROM_H:
            try:
                find_tv(st)
                with tv.Frame(st["ip"], TOKEN_F) as frame:
                    drop_old(st, frame, frame.pictures())
                st["sent"] = None
                save(st)
                log("ปฏิทินเก่าเกินไป — เอารูปออกจากทีวีแล้ว")
            except tv.TVError as e2:
                log("เอารูปเก่าออกไม่ได้:", e2)
        return 1
    if sig == st.get("sent"):
        worked(st, ts)
        return 0
    if t.hour < SEND_FROM_H:
        save(st)
        return 0
    try:
        find_tv(st)
        send(st, im, t)
    except tv.TVError as e:
        failed(st, e.kind, e, ts)
        return 1
    st["sent"] = sig
    worked(st, ts)
    log("ส่งปฏิทินขึ้นทีวีแล้ว")
    return 0


def cmd_setup(ip=None):
    st = load_state()
    found = [t for t in ([tv.info(ip)] if ip else tv.scan()) if t]
    frames = [t for t in found if t["frame"]] or (found if ip else [])
    if len(frames) != 1:
        print("ไม่เจอ The Frame — เปิดทีวี ให้ต่อเน็ตวงเดียวกับ Pi แล้วลองใหม่" if not frames else
              "เจอหลายเครื่อง ระบุ IP เครื่องที่ต้องการ: setup <IP>")
        for t in frames:
            print(f"  {t['ip']}  {t['model']}")
        return 1
    t = frames[0]
    print(f"เจอทีวีรุ่น {t['model']}" + (f" (ปี {t['year']})" if t["year"] else ""))
    if t["year"] == 2017:
        print("รุ่นปี 2017 รับรูปคนละแบบ ไลบรารีนี้ยังส่งให้ไม่ได้")
        return 1
    print("ดูที่จอทีวีแล้วกด Allow / อนุญาต ภายใน 60 วินาที …")
    try:
        tv.pair(t["ip"], TOKEN_F)
        with tv.Frame(t["ip"], TOKEN_F) as frame:
            n = len(frame.pictures())
    except tv.TVError as e:
        print("จับคู่ไม่สำเร็จ:", e)
        return 1
    if st.get("id") != t["id"]:
        st = {"ours": {}}           # คนละเครื่อง: id รูปในสมุดเดิมไม่มีความหมายกับเครื่องนี้
    st.update(ip=t["ip"], id=t["id"], model=t["model"], fail=None)
    st.setdefault("ours", {})
    save(st)
    print(f"จับคู่แล้ว อ่านรายการรูปบนทีวีได้ {n} รูป")
    return 0


def cmd_check():
    st = load_state()
    if not draw.shaping_ok():
        print("⚠️ Pillow จัดสระ/วรรณยุกต์ไทยไม่ได้ — ติดตั้ง: sudo apt install libfribidi0")
    if not st.get("id"):
        print("ยังไม่ได้จับคู่กับทีวี")
        return 1
    ip = tv.locate(st["ip"], st["id"])
    print("ทีวี:", st["model"], "ที่", ip if ip else "ติดต่อไม่ได้")
    print("อัปเดตล่าสุด:", f"{dt.datetime.fromtimestamp(st['ok_ts'], roster.TZ):%d/%m %H:%M}" if st.get("ok_ts") else "ยังไม่เคย")
    print("สถานะ:", "พักอยู่" if st.get("paused") else f"มีปัญหา — {ADVICE[st['fail']['kind']]}" if st.get("fail") else "ปกติ")
    return 0


def cmd_preview(path):
    picture(now())[0].save(path)
    return 0


def cmd_rotate(minutes):
    st = load_state()
    if not st.get("id"):
        print("ยังไม่ได้จับคู่กับทีวี")
        return 1
    find_tv(st)
    with tv.Frame(st["ip"], TOKEN_F) as frame:
        frame.rotate(int(minutes))
        n = frame.rotation()[0]
    print(f"ทีวีฉายวนทุก {n} นาที" if n else "ทีวีปิดการฉายวนแล้ว")
    return 0 if n == int(minutes) else 1


def cmd_off():
    st = load_state()
    if not st.get("id"):
        print("ยังไม่ได้จับคู่กับทีวี")
        return 1
    st["paused"] = True             # จดก่อน: ถึงทีวีปิดอยู่ timer ก็จะไม่ส่งรูปใหม่ขึ้นไปอีก
    save(st)
    find_tv(st)
    with tv.Frame(st["ip"], TOKEN_F) as frame:
        on_tv = frame.pictures()
        adopt_lost(st, on_tv)
        drop_old(st, frame, on_tv)
    st["sent"] = None
    save(st)
    print("เอารูปปฏิทินออกจากทีวีแล้ว และหยุดส่ง" if not st["ours"] else "หยุดส่งแล้ว แต่ทีวียังไม่ลบรูป ลองอีกครั้ง")
    return 1 if st["ours"] else 0


def cmd_on():
    st = load_state()
    st["paused"] = False
    save(st)
    print("จะส่งรูปในรอบถัดไป (ไม่เกิน 30 นาที)")
    return 0


def main(argv):
    cmds = {"sync": cmd_sync, "setup": cmd_setup, "check": cmd_check, "preview": cmd_preview,
            "rotate": cmd_rotate, "off": cmd_off, "on": cmd_on}
    if not argv or argv[0] not in cmds:
        print(__doc__)
        return 2
    try:
        with lock():
            return cmds[argv[0]](*argv[1:])
    except tv.TVError as e:
        print("ทีวี:", e)
        return 1


if __name__ == "__main__":
    t0 = time.monotonic()
    code = main(sys.argv[1:])
    if time.monotonic() - t0 > 60:
        log(f"รอบนี้ใช้เวลา {time.monotonic() - t0:.0f} วิ")
    sys.exit(code)
