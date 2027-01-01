# home-panel — แอปสมาร์ตโฮมบนจอทัชติดผนัง

ข้อความบนจอเป็นภาษาอังกฤษทั้งหมด 6 หน้า: Home, Calendar (7 วัน / เดือน), Rooms, Air, Gate, Aircraft.
stdlib ล้วน ไม่ต้อง `pip install` และหน้าเว็บไม่โหลดอะไรจากอินเทอร์เน็ต.

```
จอทัช ── HDMI + USB ── Pi หลังจอ (เบราว์เซอร์เต็มจอ) ── เครือข่ายบ้าน ── Pi#2: home-panel :8090 ── Home Assistant
                                                                              └── Google Calendar (iCal อ่านอย่างเดียว)
```

## ลองดูก่อน (ไม่ต่อกับอะไร ใช้ข้อมูลสมมติ)
```bash
python3 pi-ha/home-panel/server.py --demo
```
แล้วเปิด `http://127.0.0.1:8090` ในเบราว์เซอร์เครื่องเดียวกัน · PIN คือ `1234`

## ใครเห็นและกดอะไรได้
| | ล็อกอยู่ | ใส่ PIN แล้ว |
|---|---|---|
| นาฬิกา อากาศ ไฟ พัดลม สถานะระบบ | ได้ | ได้ |
| ปฏิทิน เที่ยวบินถัดไป กล้อง บันทึกหน้าประตู | ไม่ส่งไปที่จอเลย | ได้ |
| เปิด/ปิดประตูรั้ว | ไม่ได้ | ถาม PIN ซ้ำทุกครั้ง |

- ไม่มีใครแตะ 5 นาที = ล็อกและเหลือแค่นาฬิกา (`IDLE_S`). ปุ่ม **Hide** ล็อกทันที.
- PIN ตรวจที่ Pi#2 ไม่ใช่ที่จอ. ผิดครบ 5 ครั้งพัก 1 นาที แล้วนานขึ้นจนถึง 15 นาที.
- จอสั่งได้เฉพาะ `light` `switch` `fan` `input_boolean` ที่อยู่ในรายการ. ประตูหรือกลอนใส่ปนในรายการไฟไม่ได้ (โปรแกรมไม่ยอมเปิด).
- **All lights and fans off** ไม่แตะ `switch` เพราะปลั๊กอาจจ่ายไฟให้ตู้เย็นหรือเราเตอร์.
- เปิดในเครือข่ายบ้านเท่านั้น **ห้าม forward พอร์ต 8090 ออกอินเทอร์เน็ต** (เป็น http ธรรมดา คนในวง LAN ดักฟังได้).

## ติดตั้งบน Pi#2
1. ใน Home Assistant สร้าง **Long-lived access token** จากหน้าโปรไฟล์ (ใช้ user แยกที่ไม่ใช่ admin).
2. ตั้งค่า (ไฟล์ทั้งสองอยู่บน Pi เท่านั้น ไม่ขึ้น repo นี้เพราะเป็น public):
```bash
cd /home/arin/adsb-station
sudo cp pi-ha/home-panel/config.example.json /etc/home-panel.json
sudo nano /etc/home-panel.json                 # เปลี่ยน example_* เป็น entity จริง ลบส่วนที่ไม่มีได้
python3 pi-ha/home-panel/server.py --hash-pin  # ได้บรรทัด PANEL_PIN_HASH=...
sudo install -m 600 /dev/null /etc/home-panel.env
sudo nano /etc/home-panel.env
```
```
HA_URL=http://127.0.0.1:8123
HA_TOKEN=...
GCAL_ICS_URL=https://calendar.google.com/calendar/ical/.../basic.ics
PANEL_PIN_HASH=pbkdf2:...
```
3. เปิดใช้:
```bash
sudo cp pi-ha/systemd/adsb-home-panel.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now adsb-home-panel
journalctl -u adsb-home-panel -n 20 --no-pager
```

## Pi หลังจอ
Raspberry Pi OS (64-bit) บน Pi 4 หรือ 5 แล้วใส่ใน `~/.config/labwc/autostart`:
```
chromium --kiosk --noerrdialogs --disable-infobars --disable-session-crashed-bubble --check-for-update-interval=31536000 http://<ชื่อเครื่อง Pi#2>.local:8090 &
```
- ใช้ชื่อ `.local` ไม่ใช่เลข IP: ย้ายบ้านเปลี่ยนเราเตอร์แล้วไม่ต้องแก้.
- เปิด **Screen Blanking** ใน `sudo raspi-config` (Display Options) ให้จอดับเองตอนไม่มีคนใช้ แตะแล้วติด.
- หน้าจอขยายตามความละเอียดเอง (ทดสอบสัดส่วน 16:9, 21:9 และ 5:4).

## ไฟล์ตั้งค่า
- `rooms` สูงสุด 6 ห้อง ห้องละ 3 อย่าง · `quick` ปุ่มบนหน้าแรก สูงสุด 4 (ต้องอยู่ใน `rooms` ด้วย)
- `air` ห้องไหนยังไม่มีเซนเซอร์ ตัดออกหรือเว้นบางค่าได้ · เตือนเมื่อ CO₂ ตั้งแต่ 1000 ppm หรือ PM2.5 เกิน 37.5 µg/m³ (ค่าเริ่มต้นใน `server.py` ปรับได้)
- `system[].ok` คือค่าที่ถือว่าปกติ
- `sky.aircraft_url` (ไม่บังคับ) ที่อยู่ `aircraft.json` แบบ dump1090/readsb ของ Pi#1 กับ `sky.home` `[lat, lon]` → ได้แผนที่วงกลม. เว้นว่าง = ใช้เซนเซอร์ที่ `ha/mqtt_publish.py` ส่งให้ HA อยู่แล้ว. **ยังไม่ได้ตรวจว่า Pi#1 เปิดที่อยู่นี้ไว้ไหม**

## ปฏิทิน
ดึงใหม่ทุก 15 นาที (ไม่ได้ก็ลองใหม่ทุก 1 นาที) และเก็บสำเนาล่าสุดไว้ใน `/var/lib/home-panel` สำหรับตอนเน็ตล่ม.
การอ่านตารางบินอยู่ใน `shared/pylib/roster.py`; การวางลงปฏิทินอยู่ใน `layout.py` ตามแบบเดียวกับภาพบน The Frame.

## ทดสอบ
```bash
python3 -m unittest discover -s tests
```
