# AI_CONTEXT_LOG_JOB.md — คู่มือระบบและบันทึกประวัติงาน (AI Trading Company)

เอกสารนี้สรุปสถาปัตยกรรม, ประวัติการพัฒนาทั้งหมด, คำสั่งใช้งานจริง, จุดแก้ไขโค้ด และตัวแปรระบบ เพื่อใช้เป็นบริบทกลางสำหรับนักพัฒนาและ AI ในอนาคต

---

## 1. สถาปัตยกรรมระบบปัจจุบัน (Architecture & Dual-Mode Runner)

ระบบรองรับการทำงาน 2 โหมดหลัก โดยใช้โค้ดชุดเดียวกันและแยกส่วน **AI Brain** ออกจาก **Risk Engine** อย่างเด็ดขาด:

```mermaid
flowchart LR
    U["ผู้ใช้ (สลับโหมดผ่าน Dashboard)"] --> DB[("Supabase PostgreSQL / Local SQLite\nbot_settings: active_runner")]
    GA["GitHub Actions (Cron 1h)\n--mode server"] --> GUARD{"active_runner == 'server'?"}
    LOCAL["เครื่อง Local (APScheduler)\n--mode local"] --> GUARD2{"active_runner == 'local'?"}
    GUARD -- ใช่ --> BOT["MarketFetcher + AgentBrain (Gemini) + RiskEngine"]
    GUARD -- ไม่ใช่ --> SKIP1["Skipped & Exit"]
    GUARD2 -- ใช่ --> BOT
    GUARD2 -- ไม่ใช่ --> SKIP2["Skipped & Exit"]
    BOT --> DB
    BOT --> LINE["LINE Messaging API"]
    ST["Streamlit Dashboard (Local / Community Cloud)"] -->|Read + Switch| DB
```

### โหมดที่ 1: Local Mode (รันบนเครื่องตัวเอง)
- **Database:** SQLite (`dry_run_trading.db`) หรือ Docker PostgreSQL (`docker-compose.yml`) + Qdrant
- **Scheduler:** `APScheduler` (`python main.py run --sqlite --mode local`)
- **Dashboard:** `streamlit run dashboard.py` (`http://localhost:8501`)

### โหมดที่ 2: Cloud Serverless Mode (รันฟรี 24/7)
- **Database:** Supabase PostgreSQL เชื่อมต่อผ่าน `DATABASE_URL` (`psycopg[binary]`) พร้อมสร้างตารางอัตโนมัติ
- **Bot Runner:** GitHub Actions (`.github/workflows/bot.yml`) ตั้งเวลา Cron รัน `python main.py once --mode server` ทุก 1 ชั่วโมง
- **Dashboard:** Streamlit Community Cloud (เชื่อมต่อ `DATABASE_URL` ผ่าน App Secrets)

### ระบบสวิตช์กันชนกัน (`active_runner` Switch)
- ตาราง `bot_settings` เก็บ `key = 'active_runner'` มีค่าเป็น `'local'` หรือ `'server'` (ค่าเริ่มต้น `'server'`)
- ก่อนรันทุกคำสั่งใน `main.py` ระบบจะตรวจสอบค่า `active_runner` จากฐานข้อมูล หากไม่ตรงกับ `--mode` (หรือ `RUNNER_MODE`) ของเครื่องที่รัน จะ log `"Skipped: active_runner is [mode]"` แล้วจบการทำงานทันทีโดยไม่เทรดและไม่ส่ง LINE ซ้ำ
- สามารถกดสลับโหมดได้ทันทีจาก Sidebar บนหน้า `dashboard.py`

---

## 2. บันทึกสิ่งที่ทำเสร็จแล้วทั้งหมด (Changelog / Job Log)

1. **Core Project & Database Schema:**
   - สร้างโครงสร้างโปรเจกต์ Paper Trading ทุนเริ่มต้น `1,000.00` THB (`Gen-0 Survivor`)
   - สร้าง `docker-compose.yml` (PostgreSQL + Qdrant) และ `init.sql`
   - รองรับ Mock / Dry-Run mode (`--mock --sqlite`) สำหรับทดสอบโดยไม่ต้องใช้ API Key หรือ Docker
2. **Market Data & Technical Indicators:**
   - ดึงราคาและแท่งเทียน `1h` ย้อนหลัง 60 แท่งจาก Binance Testnet Public API (`/v3/ticker/24hr`, `/v3/ticker/price`, `/v3/klines`)
   - คำนวณ `EMA 20`, `EMA 50`, `RSI (14)`, `ATR (14)` ด้วย Python ล้วน
   - ดึงข่าวคริปโตฟรีจาก CoinDesk & Google News RSS
3. **Agent Brain, Dynamic Risk & Rate Limit Guard:**
   - เชื่อม Gemini API (`gemini-3.5-flash-lite`) พร้อม Persona สายเอาตัวรอดทุน 1,000 บาท บังคับตอบ JSON
   - **Dynamic Risk:** ให้ AI กำหนด `max_position_pct`, `stop_loss_pct`, `take_profit_pct` เองตามตลาดและข่าว (โดยคำนึงถึงค่าธรรมเนียมไป-กลับ `0.2%` + Slippage `0.1%`)
   - **AI Strategy Review:** เมื่อกลยุทธ์แพ้ติดกัน 2 ครั้ง จะจด `failure_lessons` แล้วให้ `review_strategy_health()` ตัดสินใจ (`KEEP` / `ADJUST` / `SUSPEND` / `ARCHIVE`)
   - **API Rate Limit Guard:** จำกัดโควตารายวัน (`MAX_AI_CALLS_PER_DAY=10` รีเซ็ตเที่ยงคืน `Asia/Bangkok`), หน่วงขั้นต่ำ 5 นาทีระหว่างการเรียก, Cooldown 4 ชม. ต่อกลยุทธ์เดิม, ข้าม AI เมื่อราคาแกว่งน้อยกว่า `0.5%` และไม่มีข่าวใหม่, บีบอัดข่าวเหลือไม่เกิน 6 หัวข้อ, และทำ Exponential Backoff เมื่อเจอ `429`
4. **Risk Engine & Cost Simulation:**
   - จำลองค่าธรรมเนียม `0.1%` ต่อฝั่ง + Slippage (`SLIPPAGE_PCT=0.05%`) ทั้งขาเข้าและขาออก
   - Hard Safety Guardrails: เช็กยอดเงินคงเหลือจริง, จำกัดไม้ละไม่เกิน 30% ของพอร์ต, และหยุดเทรดทั้งเดือนเมื่อ Monthly Max Drawdown แตะ `-10%`
   - ชนะ > 3 ครั้งและ `net_pnl > 0` -> เลื่อนเป็น `VERIFIED_SKILL` และบันทึกเข้า Qdrant
5. **AI Trade Journal & LINE Notification:**
   - เพิ่มตาราง `decision_logs` บันทึกทุกการตัดสินใจ (`BUY` / `SELL` / `HOLD` / `TP` / `SL`) พร้อม `market_mood`, `technique_used`, `reasoning_human` (ภาษาคน) และ `pnl_thb`
   - เชื่อม LINE Messaging API ส่งสรุปประจำวันเวลา 21:00 น. และทดสอบส่งข้อความจริงสำเร็จแล้ว
6. **Modern Dark FinTech Dashboard (`dashboard.py`):**
   - UI ภาษาไทย 100% + เวลาไทย (`UTC+7`)
   - TradingView Real-Time Chart Widget (`BINANCE:BTCUSDT`) + Plotly Equity Curve
   - การ์ดสรุปกลยุทธ์, ตารางออเดอร์ `OPEN`/`CLOSED`, การ์ด `📖 บันทึกความคิด AI (Trade Journal)`, และปุ่มสวิตช์ `Local ↔ Server`
7. **Serverless Deployment:**
   - อัปเกรด `PostgresStorage` ใน `src/storage.py` ให้รองรับ `DATABASE_URL` ของ Supabase พร้อม auto-create schema
   - สร้าง `.github/workflows/bot.yml` รันทุก 1 ชั่วโมง
   - ทดสอบ `pytest -v` ผ่านครบ **8/8 เคส** และ Push ขึ้น GitHub Private Repo (`nopphanai1150/ai-trading-company`, branch `main`)

---

## 3. คู่มือคำสั่งรันจริง (Runbook)

### A. รันบนเครื่อง Local (Windows PowerShell)
```powershell
# เปิดใช้งาน Virtual Environment
.\.venv\Scripts\Activate.ps1

# รันทดสอบ Unit Tests ทั้งหมด
.\.venv\Scripts\python.exe -m pytest -v

# รันแบบ Mock/Dry-run 1 รอบ (ไม่เรียก API จริง)
.\.venv\Scripts\python.exe main.py once --mock --sqlite

# รันจริง 1 รอบ (โหมด local, ใช้ SQLite)
.\.venv\Scripts\python.exe main.py once --sqlite --mode local

# รันบอทต่อเนื่อง (Daemon)
.\.venv\Scripts\python.exe main.py run --sqlite --mode local

# เปิดหน้า Dashboard
.\.venv\Scripts\python.exe -m streamlit run dashboard.py --server.port 8501
```

### B. สั่งรันบน GitHub Actions (Server Mode)
1. รันอัตโนมัติทุกชั่วโมงตาม Cron `0 * * * *` ใน `.github/workflows/bot.yml`
2. กดรันทดสอบด้วยตนเอง: เข้า GitHub Repo -> แท็บ **Actions** -> เลือก **AI Trading Bot (Serverless)** -> กด **Run workflow**

### C. วิธีสลับโหมด `Local ↔ Server`
1. เปิดหน้า **Streamlit Dashboard** (Local หรือ Streamlit Community Cloud)
2. ที่ Sidebar ด้านซ้ายบนสุด เลือกระหว่าง:
   - `🖥️ รันบนเครื่อง (Local)` — อนุญาตเฉพาะเครื่อง Local เท่านั้น (GitHub Actions จะข้ามรอบอัตโนมัติ)
   - `☁️ รันบน Server (GitHub Actions)` — อนุญาตเฉพาะ Server เท่านั้น (เครื่อง Local จะข้ามรอบอัตโนมัติ)

---

## 4. แผนผังไฟล์และจุดแก้ไข (Quick Reference Table)

| ส่วนที่ต้องการแก้ไข | ไฟล์หลัก | รายละเอียด / สัญลักษณ์สำคัญ |
|---|---|---|
| **Logic AI & Prompts** | `src/agent_brain.py` | `SYSTEM_PROMPT`, `AgentBrain.decide()`, `review_strategy_health()`, `APIRateLimitGuard` |
| **Risk Engine & ค่าธรรมเนียม/Slippage** | `src/risk_engine.py` | `RiskEngine.execute_decision()`, `check_open_trades_tp_sl()`, `FEE_RATE`, `MAX_MONTHLY_DRAWDOWN_PCT` |
| **Market Data & Indicators** | `src/market_fetcher.py` | `MarketAndNewsFetcher.fetch_snapshot()`, `fetch_klines_indicators()`, `compute_ema()`, `compute_rsi()`, `compute_atr()` |
| **LINE Notification** | `src/notifier.py` | `LineNotifier.send_message()` |
| **Database / Storage (Supabase & SQLite)** | `src/storage.py`, `init.sql` | `PostgresStorage`, `SQLiteStorage`, `QdrantSkillStore`, `get_active_runner()`, `set_active_runner()`, `add_decision_log()` |
| **Dashboard UI (Streamlit)** | `dashboard.py` | `_render_tradingview_widget()`, `_render_equity_curve()`, `_render_dashboard()`, Sidebar Runner Switch |
| **เวลา Cron บน Local** | `src/scheduler.py` | `start_scheduler()`, `TradingOrchestrator` (1m TP/SL, 4h AI, 21:00 LINE, Sun 23:00 Consolidation) |
| **เวลา Cron บน Server (GitHub Actions)** | `.github/workflows/bot.yml` | `schedule.cron` (ปัจจุบัน `0 * * * *`) |
| **CLI & การเลือก Storage/Mode** | `main.py`, `src/config.py` | `build_orchestrator()`, `Settings`, `load_settings()` |
| **Unit Tests** | `tests/test_trading_system.py` | 8 test cases ครอบคลุม Fee/Slippage, Indicators, AI Review, Rate Guard, Drawdown, Runner Switch |

---

## 5. รายการ Environment Variables และ Secrets (ห้ามใส่ค่าจริงในไฟล์นี้)

| ชื่อตัวแปร | ใช้ที่ไหน | หน้าที่ |
|---|---|---|
| `DATABASE_URL` | `.env` / GitHub Secrets / Streamlit Secrets | Connection String ของ Supabase PostgreSQL |
| `GEMINI_API_KEY` | `.env` / GitHub Secrets | API Key สำหรับเรียก Google Gemini (`gemini-3.5-flash-lite`) |
| `GEMINI_MODEL` | `.env` | ชื่อโมเดล Gemini (ค่าเริ่มต้น `gemini-3.5-flash-lite`) |
| `LINE_CHANNEL_ACCESS_TOKEN` | `.env` / GitHub Secrets | Token สำหรับ LINE Messaging API |
| `LINE_USER_ID` | `.env` / GitHub Secrets | User ID ปลายทางสำหรับรับแจ้งเตือน LINE |
| `BINANCE_API_KEY` | `.env` | (ไม่บังคับ) Binance Testnet API Key |
| `BINANCE_SECRET_KEY` | `.env` | (ไม่บังคับ) Binance Testnet Secret Key |
| `BINANCE_BASE_URL` | `.env` | URL ของ Binance Testnet (`https://testnet.binance.vision/api`) |
| `INITIAL_CAPITAL_THB` | `.env` | เงินทุนตั้งต้นหน่วยบาท (ค่าเริ่มต้น `1000`) |
| `SLIPPAGE_PCT` | `.env` | เปอร์เซ็นต์ Slippage จำลองต่อไม้ (ค่าเริ่มต้น `0.05`) |
| `MAX_AI_CALLS_PER_DAY` | `.env` | โควตาสูงสุดในการเรียก Gemini ต่อวัน (ค่าเริ่มต้น `10`) |
| `MIN_PRICE_CHANGE_PCT_TO_CALL_AI` | `.env` | เกณฑ์ % ราคาเปลี่ยนแปลงขั้นต่ำก่อนเรียก AI (ค่าเริ่มต้น `0.5`) |
| `DRY_RUN` | `.env` / GitHub Workflow | `true` = โหมดจำลอง Mock, `false` = เรียก API จริง |
| `RUNNER_MODE` | `.env` / GitHub Workflow | โหมดของเครื่องที่รัน (`local` หรือ `server`) |
| `SQLITE_PATH` | `.env` | ที่อยู่ไฟล์ SQLite กรณีไม่ใช้ `DATABASE_URL` (ค่าเริ่มต้น `dry_run_trading.db`) |
| `COOLDOWN_HOURS` | `.env` | จำนวนชั่วโมงพักกลยุทธ์พื้นฐาน (1–4 ชม.) |
