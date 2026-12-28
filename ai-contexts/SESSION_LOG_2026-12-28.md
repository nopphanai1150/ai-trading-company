# AI Trading Company — Session Log (2026-12-28)

## สถานะปัจจุบัน
- พักโปรเจกต์ชั่วคราว (หยุดรันฝั่ง local และยังไม่เปิดใช้งาน cron)
- ข้อมูลทั้งหมดบน Supabase PostgreSQL ยังอยู่ครบ (`trades`, `decision_logs`, `bot_settings`, `manual_action_logs`, `weekly_reviews`, `scheduler_logs`)

## สิ่งที่ทำเสร็จแล้ว
- Sync ข้อมูล dry_run จาก local ขึ้น Supabase PostgreSQL เรียบร้อย
- แสดงผลพอร์ต, Equity Curve, สถิติชนะ/แพ้ และกรองวันที่ตามเวลาไทยบน Streamlit Dashboard ได้
- อัปเดต Schema และเพิ่มฟีเจอร์:
  - `skip_reason` ใน `decision_logs` สำหรับบันทึกเหตุผลเมื่อครบรอบแล้วไม่เทรด
  - `next_run_interval_hours` / `next_run_at` ใน `bot_settings` สำหรับตั้งเวลาเทรดเอง (บังคับใส่เหตุผลก่อนบันทึก)
  - ปุ่มเทรดเอง (`BUY` / `SELL` / `STOP LOSS`) และเลือกจุด SL บนกราฟแบบ Post-Action Reason (กดได้ทันทีแล้วค่อยกรอกเหตุผลย้อนหลัง)
  - ระบบสรุปรายสัปดาห์ (`weekly_review.py`) ที่กรองคำว่า `test` / `ทดสอบ` ออกอัตโนมัติ
  - ย้ายแพตเทิร์น Scheduler จาก GitHub Actions cron มาเป็น HTTP API Endpoint (`api/cron/run_bot.py`) + ตาราง `scheduler_logs` ตามแบบ `C:\thai-travel-map`
- ลบส่วน `crons` ออกจาก `vercel.json` แล้ว (commit `f9e3618`) เนื่องจาก Vercel Hobby plan จำกัดวันละ 1 ครั้ง

## ปัญหาที่ค้างอยู่ (ตอนกลับมาทำต่อ)
1. **Vercel Python Build Error:** `PYTHON_ENTRYPOINT_NOT_FOUND` (เจอ `main.py` ไม่มี `app`/`handler`)
   - แก้ได้โดยเพิ่มใน `pyproject.toml`:
     ```toml
     [tool.vercel]
     entrypoint = "api.cron.run_bot:handler"
     ```
2. **Streamlit Dashboard Bug (2 จุด):**
   - `AttributeError: 'PostgresStorage' object has no attribute 'get_schedule_settings'` ในส่วนตั้งเวลาเทรดรอบถัดไป
   - การ์ด Trade Journal แสดงแท็ก HTML ดิบ `<div class="journal-reason">...</div>`
3. **Vercel Team / Project:** โปรเจกต์ `ai-trading-company` ถูกสร้างไว้แล้วในทีม `Thai Travel Map` (ไม่ต้องสร้างซ้ำ)

## ทางเลือกตอนกลับมาทำต่อ
- **ทางที่ 1 (แก้ต่อจากของเดิม):** เพิ่ม `pyproject.toml` + แก้ 2 จุดบน `dashboard.py` + ตั้ง Env Vars (`DATABASE_URL`, `GEMINI_API_KEY`, `BINANCE_API_KEY`, `BINANCE_BASE_URL=https://data-api.binance.vision`, `DISCORD_WEBHOOK_URL`, `CRON_SECRET`) บน Vercel แล้วใช้ `cron-job.org` ยิงเข้า `/api/cron/run_bot`
- **ทางที่ 2 (รีไรต์เป็น Next.js):** เปลี่ยนโครงสร้างเป็น Next.js App Router แบบเดียวกับ `C:\thai-travel-map` เพื่อลดความจุกจิกของ Python + Streamlit Cloud โดยยังใช้ Supabase เดิม
