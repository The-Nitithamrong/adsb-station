#!/usr/bin/env python3
"""tv.py — คุยกับ Samsung The Frame ผ่าน samsungtvws (ไลบรารีไม่เป็นทางการ, LGPL-3.0).

ทุกอย่างที่ผูกกับไลบรารี/โปรโตคอลอยู่ในไฟล์นี้ไฟล์เดียว: เฟิร์มแวร์ใหม่ทำให้พัง หรืออยากเปลี่ยนไลบรารี = แก้ที่นี่.
"""
import concurrent.futures as cf, json, logging, os, sys, time, urllib.request

from samsungtvws import SamsungTVArt, SamsungTVWS

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pixoo"))
from finder import hosts_to_ask, local_interfaces  # noqa: E402

logging.getLogger("samsungtvws").setLevel(logging.WARNING)   # ระดับ INFO พิมพ์ token ลง journal

APP_NAME = "Home calendar"          # ชื่อที่ขึ้นบนทีวีตอนถามอนุญาต — เปลี่ยน = ต้องจับคู่ใหม่
MY_PHOTOS, FAVOURITES = "MY-C0002", "MY-C0004"
REPLY_SEC = 30
YEARS = {"LS003": 2017, "LS03N": 2018, "LS03R": 2019, "LS03T": 2020, "LS03A": 2021, "LS03B": 2022,
         "LS03C": 2023, "LS03D": 2024, "LS03F": 2025}


class TVError(Exception):
    """kind: off (ติดต่อไม่ได้) | pair (ต้องจับคู่ใหม่) | full (ที่เก็บเต็ม) | send (อย่างอื่น)"""

    def __init__(self, kind, detail):
        super().__init__(detail)
        self.kind = kind


# ---------- หาทีวี (อ่านอย่างเดียว ไม่ต้องจับคู่) ----------
def info(ip, timeout=3):
    """{ip, id, model, year, frame} ของทีวี Samsung ที่ ip หรือ None."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))    # คำขอในวงแลนห้ามวิ่งออก proxy
    try:
        with opener.open(f"http://{ip}:8001/api/v2/", timeout=timeout) as r:
            data = json.loads(r.read(65536))
        dev = data["device"]
        ident = dev.get("duid") or dev.get("id") or data.get("id")
        model = str(dev.get("modelName", "?"))
        year = next((y for k, y in YEARS.items() if k in model), None)
        return {"ip": ip, "id": str(ident), "model": model, "year": year,
                "frame": str(dev.get("FrameTVSupport")).lower() == "true"} if ident else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def scan():
    with cf.ThreadPoolExecutor(32) as pool:
        return [t for t in pool.map(info, hosts_to_ask(local_interfaces())) if t]


def locate(ip, ident):
    """ip ปัจจุบันของทีวีเครื่องที่จับคู่ไว้. เทียบรหัสเครื่องทุกครั้ง: IP เดิมอาจกลายเป็นทีวีเครื่องอื่นหลังย้ายบ้าน
    และตารางบินต้องไม่ไปโผล่บนจอคนอื่น."""
    here = info(ip) if ip else None
    if here and here["id"] == ident:
        return ip
    return next((t["ip"] for t in scan() if t["id"] == ident), None)


# ---------- โหมดภาพศิลปะ ----------
class _Art(SamsungTVArt):
    def _open_d2d_socket(self, conn_info):
        if conn_info.get("secured"):
            time.sleep(1)           # ทีวีตอบว่าพร้อมก่อนเปิดช่องรับไฟล์จริงเล็กน้อย
        return super()._open_d2d_socket(conn_info)


def _explain(e):
    text = f"{type(e).__name__}: {e}"
    if type(e).__name__ == "UnauthorizedError" or "ms.channel.timeOut" in text:
        return TVError("pair", "ทีวีไม่ยอมรับการจับคู่เดิม")
    if text.rstrip().endswith(("-11", "-14")):
        return TVError("full", "ที่เก็บรูปบนทีวีเต็ม")
    if isinstance(e, OSError) and not isinstance(e, ValueError):
        return TVError("off", text)
    return TVError("send", text)


def pair(ip, token_file):
    """เปิดช่องรีโมต ซึ่งทำให้ทีวีถามอนุญาตบนจอ (รุ่น 2024+ ไม่ถามถ้าเข้าช่องภาพศิลปะตรง ๆ). ต้องกด Allow ภายใน 60 วิ."""
    os.close(os.open(token_file, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600))   # ไลบรารีเขียนทับไฟล์เดิม สิทธิ์จึงคงอยู่
    remote = SamsungTVWS(ip, port=8002, token_file=token_file, timeout=60, name=APP_NAME)
    try:
        remote.open()
    except Exception as e:
        raise _explain(e) from e
    finally:
        remote.close()
    if not os.path.getsize(token_file):
        raise TVError("pair", "ทีวีไม่ส่งรหัสจับคู่มา")


class Frame:
    def __init__(self, ip, token_file):
        self._art = _Art(ip, port=8002, token_file=token_file, timeout=REPLY_SEC, key_press_delay=0, name=APP_NAME)
        self._version = None

    def __enter__(self):
        self._do(self._art.open)
        return self

    def __exit__(self, *_):
        try:
            self._art.close()
        except Exception as e:
            print("frame tv: ปิดการเชื่อมต่อไม่เรียบร้อย:", type(e).__name__)

    @staticmethod
    def _do(call, *a, **k):
        try:
            return call(*a, **k)
        except Exception as e:      # ไลบรารีโยนได้หลายชนิด (assert, KeyError, websocket…) — ข้างนอกเห็นแค่ TVError
            raise _explain(e) from e

    def pictures(self):
        """{content_id: ลายเซ็นของรูป} ทุกรูปบนทีวี. ลายเซ็นใช้ยืนยันว่า id เดิมยังเป็นรูปเดิม."""
        out = {}
        for p in self._do(self._art.available):
            if p.get("image_date") or p["content_id"] not in out:
                out[p["content_id"]] = [p.get("image_date"), p.get("width"), p.get("height")]
        return out

    def upload(self, jpeg, image_date):
        return self._do(self._art.upload, jpeg, matte="none", portrait_matte="none", file_type="jpg", date=image_date)

    def delete(self, ids):
        self._do(self._art.delete_list, ids)

    def showing(self):
        return self._do(self._art.get_current).get("content_id")

    def show(self, content_id):
        # show=False = เลือกไว้เฉย ๆ ไม่สลับจากรายการทีวีที่กำลังดูอยู่
        self._do(self._art.select_image, content_id, show=self._do(self._art.get_artmode) == "on")

    def favourite(self, content_id):
        self._do(self._art.set_favourite, content_id, "on")

    def _rotation(self, action):
        # ถึงปี 2021 (art API 2.x) คำสั่งชื่อ auto_rotation รุ่นหลังเปลี่ยนเป็น slideshow — ถามผิดชื่อ รุ่นใหม่จะเงียบ
        if self._version is None:
            self._version = self._do(self._art.get_api_version)
        old = self._version.split(".")[0] in ("0", "1", "2")
        return getattr(self._art, f"{action}_{'auto_rotation' if old else 'slideshow'}_status")

    def rotation(self):
        """(นาที 0 = ปิด, หมวด, สุ่ม?)"""
        r = self._do(self._rotation("get"))
        v = str(r.get("value", "off"))
        return (int(v) if v.isdigit() else 0), r.get("category_id") or MY_PHOTOS, r.get("type") != "slideshow"

    def rotate(self, minutes, category=MY_PHOTOS, shuffle=True):
        self._do(self._rotation("set"), duration=minutes, type=shuffle, category_id=category)
