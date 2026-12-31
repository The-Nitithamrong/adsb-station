#!/usr/bin/env python3
"""daily_status.py — สรุปสถานะสถานี (Pi + FR24 feeder) → Telegram วันละครั้ง (09:00 BKK).

แทน THA-inbound alert ต่อเที่ยว (noise) ด้วย digest สั้นๆ วันละครั้ง: feeder health/rate/aircraft
(จาก /run/fr24-watchdog/status.json) + Pi uptime/อุณหภูมิ/undervoltage-throttle/load/disk/RAM.
stdlib ล้วน (urllib) — reuse TG_API/TG_CHAT ใน /etc/fr24-watchdog.env. รันโดย systemd timer 09:00.
(watchdog station-down alert ยังทำงานแยกตามเดิม — อันนี้เป็น heartbeat ไม่ใช่ตัวแทน)
"""
import json, os, socket, subprocess, urllib.parse, urllib.request
import time as _time

ENV_FILE = "/etc/fr24-watchdog.env"
STATUS_F = "/run/fr24-watchdog/status.json"
STALE_SEC = 20 * 60          # status.json เก่ากว่านี้ = watchdog ไม่เดิน → stale
PIXOO_F = "/run/pixoo/status.json"   # pixoo/main.py ประทับเวลาทุกครั้งที่ push สำเร็จ
PIXOO_FRESH_SEC = 10 * 60    # จอเขียนทุก ~30 วิ → เกิน 10 นาที = หยุดจริง (เผื่อช่วงกำลังรีสตาร์ต)
FRAME_F = "/home/arin/frame_tv_state.json"   # frame/frame_calendar.py — ok_ts = ครั้งล่าสุดที่รูปบนทีวีตรงกับปฏิทิน
FRAME_FRESH_SEC = 26 * 3600  # รูปต้องเปลี่ยนทุกเช้า (ตี 5) → digest 09:00 ต้องเห็นของวันนี้ เผื่อเริ่มวันช้า
_THR = [(0x1, "undervoltage"), (0x4, "throttled"), (0x2, "freq-capped"), (0x8, "soft-temp")]
FEED_EMOJI = {"ok": "✅", "recovering": "⚠️", "dead": "🔴", "stale": "❓"}


def load_env(path):
    env = {}
    try:
        with open(path) as f:
            for ln in f:
                ln = ln.strip()
                if "=" in ln and not ln.startswith("#"):
                    k, v = ln.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return env


ENV = load_env(ENV_FILE)
TG_API, TG_CHAT = ENV.get("TG_API"), ENV.get("TG_CHAT")


def read_status():
    try:
        with open(STATUS_F) as f:
            d = json.load(f)
        if _time.time() - d.get("ts", 0) > STALE_SEC:
            d["health"] = "stale"
        return d
    except (OSError, ValueError):
        return {"health": "stale", "msg_per_s": 0, "aircraft": 0}


def read_uptime_s():
    try:
        with open("/proc/uptime") as f:
            return int(float(f.read().split()[0]))
    except (OSError, ValueError):
        return 0


def fmt_uptime(s):
    d, r = divmod(int(s), 86400)
    h, r = divmod(r, 3600)
    m = r // 60
    if d:
        return f"{d}วัน {h}ชม"
    if h:
        return f"{h}ชม {m}น"
    return f"{m}น"


def read_temp():
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            return int(f.read().strip()) / 1000.0
    except (OSError, ValueError):
        return None


def read_throttle():
    try:
        out = subprocess.run(["vcgencmd", "get_throttled"],
                             capture_output=True, text=True, timeout=5).stdout.strip()
        raw = int(out.split("=")[1], 16)
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None
    now = [name for bit, name in _THR if raw & bit]
    return ",".join(now) if now else "ok"


def read_load():
    try:
        with open("/proc/loadavg") as f:
            return f.read().split()[0]
    except OSError:
        return "?"


def read_disk_pct():
    try:
        st = os.statvfs("/")
        used = (st.f_blocks - st.f_bfree) / st.f_blocks * 100
        return f"{used:.0f}%"
    except (OSError, ZeroDivisionError):
        return "?"


def read_mem_free():
    try:
        with open("/proc/meminfo") as f:
            for ln in f:
                if ln.startswith("MemAvailable:"):
                    return f"{int(ln.split()[1]) / 1024 / 1024:.1f}G"
    except (OSError, ValueError):
        pass
    return "?"


def build_message():
    st = read_status()
    health = st.get("health", "stale")
    up = read_uptime_s()
    temp = read_temp()
    thr = read_throttle()
    tstr = f"{temp:.0f}°C" if temp is not None else "?"
    thr_str = ("⚡ok" if thr == "ok" else f"⚠️ {thr}") if thr is not None else "⚡?"
    host = socket.gethostname()
    pixoo_line = f"\n{pixoo_status()}"
    frame_line = frame_status()
    fan_line = ""
    try:
        import fan_stats
        fc, fm = fan_stats.last24h_stats()
        h, mm = divmod(fm, 60)
        dur = f"{h}ชม {mm}น" if h else f"{mm}น"
        fan_line = f"\n🌀 พัดลม 24ชม: {fc} ครั้ง · รวม {dur}"
    except Exception:
        pass
    return (
        f"📡 ADS-B {host} — {_time.strftime('%Y-%m-%d')}\n"
        f"{FEED_EMOJI.get(health, '❓')} Feeder: {health} · {st.get('msg_per_s', 0)} msg/s · "
        f"{st.get('aircraft', 0)} ลำ\n"
        f"🖥 Pi: up {fmt_uptime(up)} · {tstr} · {thr_str}\n"
        f"📊 load {read_load()} · disk {read_disk_pct()} · RAM {read_mem_free()} ว่าง"
        f"{pixoo_line}"
        f"{frame_line}"
        f"{fan_line}"
    )


def pixoo_status():
    """บรรทัดสถานะจอใน digest — ตอบคำถาม "จอยังรับภาพอยู่มั้ย" ซึ่งไม่มีอะไรในระบบตอบได้มาก่อน.
    ตอนไฟดับ 6 ต.ค. 2026 จอดับครึ่งวันโดยที่ feeder/Pi เขียว ok ทุกบรรทัด (DHCP ย้าย IP จอ) —
    ข้อมูลที่ Pi ผลิตยังสดตลอด แค่ไม่มีใครส่งขึ้นจอ กว่าจะรู้คือเดินไปเห็นเอง.
    รายงานทุกวันแม้ปกติ (เหมือน feeder/load) — บรรทัดที่โผล่เฉพาะตอนพังจะแยก "ไม่พัง" กับ
    "ตัวเฝ้าเองพัง" ไม่ออก ซึ่งเป็นกับดักเดียวกับที่ทำให้ fr24feed-status เชื่อถือไม่ได้."""
    try:
        with open(PIXOO_F) as f:
            d = json.load(f)
        age = _time.time() - float(d["ts"])
    except (OSError, ValueError, KeyError, TypeError):
        return "🖼 จอ: ไม่มีข้อมูล (pixoo ไม่ได้เขียน status)"
    if age <= PIXOO_FRESH_SEC:
        return f"🖼 จอ: ok ({d.get('ip', '?')})"
    return f"⚠️ 🖼 จอ: เงียบมา {fmt_uptime(age)} — เช็ค pixoo.service / IP จอ"


def frame_status():
    """บรรทัดปฏิทินบน The Frame. ว่างเปล่าถ้ายังไม่เคยจับคู่ทีวี — นอกนั้นรายงานทุกวันเหมือนบรรทัดจอ."""
    try:
        with open(FRAME_F) as f:
            d = json.load(f)
    except FileNotFoundError:
        return ""
    except (OSError, ValueError):
        return "\n⚠️ 🗓 The Frame: อ่านสถานะไม่ได้"
    if d.get("paused"):
        return "\n🗓 The Frame: พักอยู่ (สั่ง on เพื่อส่งต่อ)"
    if not d.get("ok_ts"):
        return "\n⚠️ 🗓 The Frame: ยังไม่เคยส่งปฏิทินสำเร็จ"
    age = _time.time() - d["ok_ts"]
    if age <= FRAME_FRESH_SEC and not d.get("fail"):
        return "\n🗓 The Frame: ok"
    return f"\n⚠️ 🗓 The Frame: ปฏิทินไม่อัปเดตมา {fmt_uptime(age)}"


def send(text):
    data = urllib.parse.urlencode({"chat_id": TG_CHAT, "text": text}).encode()
    urllib.request.urlopen(TG_API, data=data, timeout=15)


def main():
    msg = build_message()
    print(msg)
    if not TG_API:
        print("(TG_API ไม่พบ — ข้ามการส่ง Telegram)")
        return
    try:
        send(msg)
    except Exception as e:
        print("telegram error:", e)


if __name__ == "__main__":
    main()
