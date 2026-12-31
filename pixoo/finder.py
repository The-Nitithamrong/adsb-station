#!/usr/bin/env python3
"""finder.py — หาจอ Pixoo ในวงแลนเอง ตอนที่จอได้ IP ใหม่จาก DHCP.

ทำไม: ไฟดับ 6 ต.ค. 2026 จอรีบูตแล้วได้ IP ใหม่ → จอดับครึ่งวันทั้งที่ Pi ปกติดี เพราะ Pi ยังส่งไป IP เก่า.
การจอง IP (DHCP reservation) ที่เราเตอร์ยังเป็นทางแก้หลัก — ไฟล์นี้คือตัวสำรอง เช่น ตอนย้ายบ้าน/เปลี่ยนเราเตอร์.

กติกา:
  - ค้นหาเฉพาะตอน push ล้มเหลวต่อเนื่อง ≥ SEARCH_AFTER_SEC แล้วเว้นห่างขึ้นเรื่อย ๆ (WAIT_MIN → WAIT_MAX)
  - ทำใน thread แยก + มีเพดานเวลาทุกชั้น → loop วาดจอไม่รอและไม่ค้าง
  - ดูเฉพาะวงแลนของ Pi เอง (อ่านจาก interface สด ไม่ตรึงช่วง IP) ไม่ส่งอะไรออกเน็ต ไม่ใช้ cloud ของ Divoom
  - เจอจอเดียว = ใช้เลย · เจอหลายจอ = ใช้ตัวที่ MAC ตรงกับที่จำไว้ ถ้าชี้ตัวไม่ได้ = ไม่เดา แค่ log ให้ตั้ง PIXOO_IP
  - จอที่ใช้ได้ล่าสุดจำไว้ที่ STATE_F (อยู่บน Pi เท่านั้น — repo นี้ public ห้าม commit MAC/IP จริง)

รันตรง ๆ เพื่อดูว่าหาจอเจอมั้ย (อ่านอย่างเดียว ไม่แตะจอ/ไม่แก้ไฟล์):  python3 pixoo/finder.py
stdlib ล้วน.
"""
import concurrent.futures as cf
import ipaddress, json, os, re, socket, subprocess, threading, time

STATE_F = "/home/arin/pixoo_last.json"   # {ip, mac} ของจอที่ push สำเร็จล่าสุด — อยู่รอดข้าม reboot
PORT = 80
SEARCH_AFTER_SEC = 60     # push ล้มเหลวต่อเนื่องนานเท่านี้ก่อนเริ่มหา (WiFi สะดุดสั้น ๆ ไม่ต้องหา)
WAIT_MIN = 60             # หาไม่เจอ → รอเท่านี้ก่อนหาใหม่ แล้วเพิ่มเท่าตัวทุกครั้ง
WAIT_MAX = 600            # …ไม่เกินนี้ (จอถูกถอดปลั๊กทั้งคืน = กวาดวงแลนทุก 10 นาที)
WORKERS = 32              # ถามพร้อมกันกี่เครื่อง
CONNECT_SEC = 1.5
REPLY_SEC = 3.0           # เวลารวมที่รอคำตอบต่อคำขอ (เพดานจริง ไม่ใช่ต่อ recv)
SCAN_MAX_SEC = 90         # เพดานเวลารวมต่อการหา 1 ครั้ง
MIN_PREFIX = 22           # วงใหญ่กว่า /22 (>1,022 เครื่อง) → ดูแค่ /24 รอบตัว Pi

# จอแนะนำตัวได้ 2 แบบ แบบไหนผ่านก็นับ (มาจากเอกสาร/โค้ดสาธารณะ ไม่ใช่เอกสารทางการของ Divoom):
#   GET /get                        → มีข้อความ "Hello World divoom!"          (PixooPS / Find-Pixoo.ps1)
#   POST /post {Channel/GetIndex}   → {"error_code": 0, "SelectIndex": n}      (r12f/divoom) — คำสั่งอ่านอย่างเดียว
_HELLO = re.compile(rb"hello world divoom", re.I)
_INDEX = (re.compile(rb'"error_code"\s*:\s*0\b'), re.compile(rb'"SelectIndex"\s*:\s*\d'))


def log(*a):
    print("pixoo finder:", *a, flush=True)   # flush: stdout ใต้ systemd เป็น block-buffer ไม่งั้น journal ขึ้นช้า


# ---------- ถามทีละเครื่อง ----------
def _ask(ip, request, patterns):
    """ส่ง request แล้วคืน True ถ้าคำตอบมีครบทุก pattern. ใช้ socket ตรง ๆ ไม่ใช้ urllib/requests เพราะ
    ต้องการ (1) เพดานเวลา "รวม" — เครื่องที่หยดข้อมูลทีละ byte ทำให้ timeout ต่อ recv ไม่มีวันครบ
    (2) ไม่ตาม redirect/proxy ออกนอกวงแลน."""
    try:
        with socket.create_connection((ip, PORT), timeout=CONNECT_SEC) as s:
            end = time.monotonic() + REPLY_SEC
            s.sendall(request)
            buf = b""
            while len(buf) < 4096:
                left = end - time.monotonic()
                if left <= 0:
                    return False
                s.settimeout(left)
                chunk = s.recv(1024)
                if not chunk:
                    return False
                buf += chunk
                if all(p.search(buf) for p in patterns):
                    return True
    except (OSError, UnicodeError):
        pass
    return False


def _port_open(ip):
    try:
        socket.create_connection((ip, PORT), timeout=CONNECT_SEC).close()
        return True
    except (OSError, UnicodeError):
        return False


def is_pixoo(ip):
    if not _port_open(ip):          # เครื่องส่วนใหญ่จบตรงนี้ — ไม่ถูกถามซ้ำแบบที่สอง
        return False
    head = f"Host: {ip}\r\nConnection: close\r\n"
    if _ask(ip, f"GET /get HTTP/1.1\r\n{head}\r\n".encode(), (_HELLO,)):
        return True
    body = '{"Command":"Channel/GetIndex"}'
    return _ask(ip, (f"POST /post HTTP/1.1\r\n{head}Content-Type: application/json\r\n"
                     f"Content-Length: {len(body)}\r\n\r\n{body}").encode(), _INDEX)


# ---------- วงแลนของ Pi ----------
def _ip_json(*args):
    try:
        out = subprocess.run(["ip", "-j", *args], capture_output=True, text=True, timeout=5).stdout
        data = json.loads(out or "[]")
        return data if isinstance(data, list) else []
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


def local_interfaces():
    """IPv4 ของ Pi บน interface ที่มี default route เท่านั้น → ตัด docker0/br-*/veth ออกเองโดยไม่ต้องไล่ชื่อ."""
    devs = {r.get("dev") for r in _ip_json("-4", "route", "show", "default")}
    out = []
    for link in _ip_json("-4", "addr", "show"):
        if link.get("ifname") not in devs:
            continue
        for a in link.get("addr_info", []):
            try:
                i = ipaddress.IPv4Interface(f"{a['local']}/{a['prefixlen']}")
            except (KeyError, ValueError):
                continue
            if i.ip.is_private and not i.ip.is_loopback and not i.ip.is_link_local:
                out.append(i)
    return out


def hosts_to_ask(interfaces):
    own = {i.ip for i in interfaces}
    hosts = {}                       # dict = ตัดซ้ำ (LAN+WiFi วงเดียวกัน) แต่คงลำดับ
    for i in interfaces:
        net = i.network
        if net.prefixlen < MIN_PREFIX:
            net = ipaddress.IPv4Network(f"{i.ip}/24", strict=False)
        for h in net.hosts():
            if h not in own:
                hosts[str(h)] = None
    return list(hosts)


def mac_of(ip):
    """MAC จากตาราง neighbour ของ kernel (มีหลังคุยกับเครื่องนั้นแล้ว) หรือ None."""
    for n in _ip_json("-4", "neigh", "show", ip):
        if n.get("dst") == ip and n.get("lladdr"):
            return n["lladdr"].lower()
    return None


def find_all():
    """กวาดวงแลนหนึ่งรอบ → [(ip, mac|None), …] ของจอที่เจอ. ไม่ raise."""
    hosts = hosts_to_ask(local_interfaces())
    found = []
    if not hosts:
        return found
    pool = cf.ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="pixoo-find")
    jobs = {pool.submit(is_pixoo, h): h for h in hosts}
    try:
        for job in cf.as_completed(jobs, timeout=SCAN_MAX_SEC):
            if not job.exception() and job.result():
                found.append((jobs[job], mac_of(jobs[job])))
    except cf.TimeoutError:
        log(f"หาไม่ครบใน {SCAN_MAX_SEC} วิ — ใช้เท่าที่เจอ")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return sorted(found, key=lambda f: ipaddress.IPv4Address(f[0]))


def choose(found, known_mac):
    """เลือกจอจากผลค้นหา หรือ None ถ้าไม่มี/ชี้ตัวไม่ได้ (ไม่เดา — เดาผิด = ภาพไปโผล่จออื่น)."""
    if len(found) == 1:
        return found[0][0]
    same = [ip for ip, mac in found if known_mac and mac == known_mac]
    return same[0] if len(same) == 1 else None


# ---------- จำจอล่าสุด ----------
def load_state():
    try:
        with open(STATE_F) as f:
            d = json.load(f)
        return {"ip": str(ipaddress.IPv4Address(str(d["ip"]))), "mac": d.get("mac")}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def save_state(state):
    tmp = STATE_F + ".tmp"
    try:
        with open(tmp, "w") as f:
            json.dump(state, f)
        os.replace(tmp, STATE_F)     # ไฟดับกลางเขียน = ไฟล์เก่ายังอยู่ครบ
    except OSError as e:
        log("จำ IP จอไม่ได้:", e)      # จำไม่ได้ = รอบหน้าหาใหม่ ไม่ใช่เหตุให้จอดับ


class Finder:
    """main.py เรียก up() ทุกครั้งที่ push สำเร็จ และ down() ทุกครั้งที่ล้มเหลว — ทั้งคู่ไม่บล็อก."""

    def __init__(self, search=find_all, clock=time.monotonic):
        self._search, self._clock = search, clock
        self._state = load_state()
        self._thread = None
        self._mac_tried = False
        self._reset()

    def _reset(self):
        self._box = None             # ทิ้งผลของรอบค้นหาที่ยังวิ่งอยู่ (thread ถือ box เดิมของมันเอง)
        self._down_since = None
        self._next = 0.0
        self._wait = WAIT_MIN

    def first_ip(self, configured):
        """IP ที่ควรลองก่อนตอน start: ค่าใน env → ที่จำไว้ → (ไม่มีใครตอบ) ค่าใน env เหมือนเดิม."""
        saved = self._state.get("ip")
        for ip in dict.fromkeys((configured, saved)):
            if ip and is_pixoo(ip):
                if ip != configured:
                    log(f"{configured} ไม่ตอบ — ใช้ {ip} ที่จำไว้")
                return ip
        return configured

    def up(self, ip):
        if self._down_since is not None:
            self._reset()
        # เขียนเฉพาะตอน IP เปลี่ยน (+ ลองเติม MAC ที่ยังขาดครั้งเดียวต่อการรัน) — push เกิดวินาทีละหลายครั้ง
        if self._state.get("ip") != ip or not (self._state.get("mac") or self._mac_tried):
            self._mac_tried = True
            # MAC หาไม่ได้ก็จำ IP ไว้ก่อน แต่อย่าเอา MAC ของจอเก่ามาแปะ IP ใหม่
            self._state = {"ip": ip, "mac": mac_of(ip)}
            save_state(self._state)

    def down(self, ip):
        """คืน IP ใหม่ถ้าหาเจอ ไม่งั้น None (ลอง IP เดิมต่อ)."""
        now = self._clock()
        if self._down_since is None:
            self._down_since = now
            self._next = now + SEARCH_AFTER_SEC
        if self._box is not None:
            if "found" not in self._box:
                return None          # ยังหาอยู่
            found, self._box = self._box["found"], None
            self._next = now + self._wait
            self._wait = min(self._wait * 2, WAIT_MAX)
            return self._pick(found, ip)
        # thread รอบก่อนที่ถูกทิ้งผล (จอกลับมาเอง) อาจยังไม่จบ — ห้ามมีสองรอบซ้อนกัน
        if now >= self._next and not (self._thread and self._thread.is_alive()):
            self._start()
        return None

    def _start(self):
        box = self._box = {}

        def run():
            found = []
            try:
                found = self._search()
            except Exception as e:    # พังยังไงก็ต้องมีผล ไม่งั้นรอบหน้าไม่เริ่ม
                log("ค้นหาล้มเหลว:", e)
            box["found"] = found

        log("ส่งภาพไม่ได้ต่อเนื่อง — เริ่มหาจอในวงแลน")
        self._thread = threading.Thread(target=run, name="pixoo-finder", daemon=True)
        try:
            self._thread.start()
        except RuntimeError as e:    # สร้าง thread ไม่ได้ (RAM/limit) → ถือว่ารอบนี้หาไม่เจอ
            log("เริ่ม thread ไม่ได้:", e)
            self._thread, box["found"] = None, []

    def _pick(self, found, ip):
        if not found:
            log(f"ไม่เจอจอในวงแลน — หาใหม่ใน {int(self._next - self._clock())} วิ")
            return None
        new = choose(found, self._state.get("mac"))
        if new is None:
            log("เจอหลายจอ ชี้ไม่ได้ว่าตัวไหน:", ", ".join(f[0] for f in found),
                "— ตั้ง PIXOO_IP ใน /etc/fr24-watchdog.env แล้ว restart pixoo")
        elif new != ip:
            log(f"จอย้ายจาก {ip} ไป {new} — ใช้ IP ใหม่")
            return new
        return None


if __name__ == "__main__":
    t0 = time.monotonic()
    nets = local_interfaces()
    print("วงแลน:", ", ".join(str(i.network) for i in nets) or "ไม่พบ (Pi ต่อ network อยู่มั้ย?)")
    res = find_all()
    for _ip, _mac in res:
        print(f"เจอจอ Pixoo: {_ip}  MAC {_mac or '?'}")
    print(f"รวม {len(res)} จอ ใช้เวลา {time.monotonic() - t0:.0f} วิ")
