# Self-Improving Multi-Agent Trading System (Demo / Paper Trading)

ระบบ AI เทรดอัตโนมัติแบบ Paper Trading รันฟรีบนเครื่องตัวเอง โดยแยก **Agent Brain (Gemini Flash/Flash-Lite)** ออกจาก **Risk Engine (โค้ด Python ล้วน)** อย่างชัดเจน

## โครงสร้างโปรเจกต์

- [.env.example](file:///C:/ai-trading-company/.env.example) / [.env](file:///C:/ai-trading-company/.env) — เก็บ API Keys และค่าตั้งต้น (`INITIAL_CAPITAL_THB=1000`)
- [docker-compose.yml](file:///C:/ai-trading-company/docker-compose.yml) — รัน PostgreSQL + Qdrant Vector DB
- [init.sql](file:///C:/ai-trading-company/init.sql) — Schema 4 ตารางหลัก (`agents`, `strategies`, `trades`, `failure_lessons`) พร้อมข้อมูลเริ่มต้น Gen-0 ทุน `1000.00` บาท
- [src/market_fetcher.py](file:///C:/ai-trading-company/src/market_fetcher.py) — ดึงราคา `BTCUSDT` จาก Binance Testnet Public API + ข่าวจาก CoinDesk / Google News RSS
- [src/agent_brain.py](file:///C:/ai-trading-company/src/agent_brain.py) — เรียก Gemini Flash-Lite พร้อม Persona "ทุน 1,000 บาท อยากสร้างตัว ไม่อยากกลับไปจน" และบังคับตอบเป็น JSON
- [src/risk_engine.py](file:///C:/ai-trading-company/src/risk_engine.py) — กฎเหล็ก 100% ไม่พึ่ง AI: ค่าธรรมเนียม 0.1%, เช็ก TP/SL, แพ้ติดกัน 2 ครั้ง -> `SUSPENDED` + Cooldown + จด `failure_lessons`, ชนะ > 3 และ `net_pnl > 0` -> `VERIFIED_SKILL` ลง Qdrant, Monthly Max Drawdown -10% -> หยุดเทรดทั้งเดือน
- [src/notifier.py](file:///C:/ai-trading-company/src/notifier.py) — ส่งสรุปรายวัน 21:00 น. เข้า LINE Messaging API
- [src/scheduler.py](file:///C:/ai-trading-company/src/scheduler.py) — ตั้งเวลา Cron 4 งาน (1m TP/SL, 4h AI Analysis, 21:00 LINE Summary, อาทิตย์ 23:00 Weekly Skill Consolidation)
- [main.py](file:///C:/ai-trading-company/main.py) — CLI สำหรับรันระบบและโหมด Dry-Run/Mock

---

## วิธีติดตั้งและรันทีละขั้น

### ขั้นที่ 1: เตรียม Python Environment
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### ขั้นที่ 2: ทดสอบทันทีแบบ Mock / Dry-Run (ไม่ต้องใช้ Docker และไม่ต้องใส่ API Key)
ระบบมีโหมด `--mock --sqlite` สำหรับทดสอบลูปฐานข้อมูล, Risk Engine, Scheduler และ Logic ทั้งหมดได้ทันที:
```powershell
python main.py once --mock --sqlite
```
หรือรัน Unit Tests เพื่อตรวจกฎ Risk Engine ทั้งหมด:
```powershell
pytest -v
```

### ขั้นที่ 3: รันฐานข้อมูลจริงด้วย Docker (PostgreSQL + Qdrant)
1. เปิด Docker Desktop แล้วรัน:
```powershell
docker compose up -d
```
2. ตรวจสอบว่า PostgreSQL สร้างตารางจาก `init.sql` และ Qdrant พร้อมใช้งานที่พอร์ต `5432` และ `6333`

### ขั้นที่ 4: ตั้งค่า API Keys ใน `.env` (เมื่อพร้อมเชื่อมของจริง)
เปิดไฟล์ `.env` แล้วใส่ค่า:
- `GEMINI_API_KEY=...` (ขอฟรีจาก Google AI Studio)
- `LINE_CHANNEL_ACCESS_TOKEN=...` และ `LINE_USER_ID=...` (ถ้าต้องการรับแจ้งเตือนทาง LINE)
- `DRY_RUN=false` (เมื่อต้องการเรียก Binance Testnet + Gemini + LINE จริง)
- หมายเหตุ: ราคาจาก Binance Testnet Public API ดึงได้ทันทีโดยไม่ต้องใส่ `BINANCE_API_KEY`

### ขั้นที่ 5: รัน Scheduler แบบต่อเนื่อง
```powershell
python main.py run
```

คำสั่งย่อยอื่นๆ ที่มีให้ใช้งาน:
- `python main.py once` — รันวิเคราะห์ + เช็ก TP/SL + สรุปรายงาน 1 รอบ
- `python main.py check-tpsl` — เช็ก TP/SL ของออเดอร์ที่เปิดอยู่ทันที
- `python main.py daily-report` — ส่ง/แสดงรายงานสรุปประจำวัน
- `python main.py consolidate` — ทดสอบรวม Skill ประจำสัปดาห์ (Weekly Skill Consolidation)
