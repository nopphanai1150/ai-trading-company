from __future__ import annotations

import html
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
import streamlit.components.v1 as components
from dotenv import load_dotenv

load_dotenv()

DB_PATH = os.getenv("SQLITE_PATH", "dry_run_trading.db").strip()
INITIAL_CAPITAL_THB = float(os.getenv("INITIAL_CAPITAL_THB", "1000"))
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
THAI_TZ = timezone(timedelta(hours=7))


def _get_secret_or_env(name: str, default: str = "") -> str:
    env_val = os.getenv(name, "").strip()
    if env_val:
        return env_val
    try:
        return str(st.secrets.get(name, default)).strip()
    except Exception:
        return default


def _get_database_url() -> str:
    return _get_secret_or_env("DATABASE_URL", "")
THAI_MONTHS = (
    "",
    "ม.ค.",
    "ก.พ.",
    "มี.ค.",
    "เม.ย.",
    "พ.ค.",
    "มิ.ย.",
    "ก.ค.",
    "ส.ค.",
    "ก.ย.",
    "ต.ค.",
    "พ.ย.",
    "ธ.ค.",
)

STATUS_TH = {
    "TESTING": "กำลังทดลอง",
    "VERIFIED_SKILL": "ท่าไม้ตาย (ผ่านการพิสูจน์)",
    "SUSPENDED": "พักการใช้งาน",
    "ARCHIVED": "เลิกใช้แล้ว",
    "ACTIVE": "ทำงานปกติ",
}

REGIME_TH = {
    "SIDEWAYS": "ตลาดนิ่ง / แกว่งออกข้าง",
    "UPTREND": "ขาขึ้น",
    "DOWNTREND": "ขาลง",
    "HIGH_VOLATILITY": "ผันผวนสูง",
}

SIDE_TH = {
    "BUY": "ซื้อ",
    "SELL": "ขาย",
}

st.set_page_config(
    page_title="พอร์ต AI เทรดอัตโนมัติ (จำลอง)",
    page_icon="📈",
    layout="wide",
)

CUSTOM_CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Noto+Sans+Thai:wght@400;500;600;700&display=swap');

html, body, [class*="css"] {
    font-family: 'Noto Sans Thai', -apple-system, BlinkMacSystemFont, sans-serif;
}

.stApp {
    background: radial-gradient(circle at top right, #132038 0%, #0B1120 45%, #070B14 100%);
    color: #E2E8F0;
}

section[data-testid="stSidebar"] {
    background-color: #0E1629;
    border-right: 1px solid rgba(148, 163, 184, 0.14);
}

.hero-header {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
    margin-bottom: 14px;
}

.hero-title {
    font-size: 1.9rem;
    font-weight: 700;
    color: #F8FAFC;
    margin: 0;
    letter-spacing: -0.01em;
}

.hero-subtitle {
    font-size: 0.92rem;
    color: #94A3B8;
    margin-top: 2px;
}

.status-banner {
    background: linear-gradient(90deg, rgba(56, 189, 248, 0.14), rgba(16, 185, 129, 0.08));
    border: 1px solid rgba(56, 189, 248, 0.28);
    border-radius: 14px;
    padding: 12px 18px;
    margin-bottom: 20px;
    font-size: 0.98rem;
    font-weight: 500;
    color: #E0F2FE;
}

.status-banner.halted {
    background: linear-gradient(90deg, rgba(239, 68, 68, 0.16), rgba(239, 68, 68, 0.05));
    border-color: rgba(239, 68, 68, 0.35);
    color: #FECACA;
}

.kpi-grid {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 16px;
    margin-bottom: 24px;
}

@media (max-width: 960px) {
    .kpi-grid {
        grid-template-columns: repeat(2, minmax(0, 1fr));
    }
}

.kpi-card {
    background: rgba(17, 24, 39, 0.82);
    border: 1px solid rgba(148, 163, 184, 0.16);
    border-radius: 16px;
    padding: 18px 20px;
    box-shadow: 0 8px 24px rgba(0, 0, 0, 0.22);
}

.kpi-label {
    font-size: 0.88rem;
    color: #94A3B8;
    margin-bottom: 8px;
    font-weight: 500;
}

.kpi-value {
    font-size: 1.65rem;
    font-weight: 700;
    color: #F8FAFC;
    line-height: 1.2;
}

.kpi-sub {
    margin-top: 6px;
    font-size: 0.85rem;
    font-weight: 600;
}

.accent-green { color: #34D399; }
.accent-red { color: #F87171; }
.accent-blue { color: #38BDF8; }
.accent-muted { color: #94A3B8; }

.section-title {
    font-size: 1.2rem;
    font-weight: 700;
    color: #F1F5F9;
    margin: 12px 0 12px 0;
}

.strategy-card {
    background: rgba(17, 24, 39, 0.86);
    border: 1px solid rgba(148, 163, 184, 0.16);
    border-radius: 16px;
    padding: 18px 20px;
    margin-bottom: 12px;
}

.strategy-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 8px;
    margin-bottom: 10px;
}

.strategy-name {
    font-size: 1.05rem;
    font-weight: 700;
    color: #F8FAFC;
}

.badge {
    display: inline-block;
    padding: 3px 10px;
    border-radius: 999px;
    font-size: 0.78rem;
    font-weight: 600;
}

.badge-verified { background: rgba(16, 185, 129, 0.18); color: #34D399; border: 1px solid rgba(16, 185, 129, 0.35); }
.badge-testing { background: rgba(56, 189, 248, 0.16); color: #38BDF8; border: 1px solid rgba(56, 189, 248, 0.35); }
.badge-suspended { background: rgba(239, 68, 68, 0.16); color: #F87171; border: 1px solid rgba(239, 68, 68, 0.35); }
.badge-archived { background: rgba(148, 163, 184, 0.16); color: #94A3B8; border: 1px solid rgba(148, 163, 184, 0.3); }

.strategy-line {
    font-size: 0.92rem;
    color: #CBD5E1;
    margin: 5px 0;
}

.lesson-box-ok {
    background: rgba(16, 185, 129, 0.10);
    border: 1px solid rgba(16, 185, 129, 0.28);
    border-radius: 14px;
    padding: 16px 20px;
    color: #A7F3D0;
    font-size: 0.96rem;
}

.lesson-item {
    background: rgba(239, 68, 68, 0.08);
    border: 1px solid rgba(239, 68, 68, 0.25);
    border-radius: 12px;
    padding: 12px 16px;
    margin-bottom: 10px;
    color: #FECACA;
    font-size: 0.92rem;
}

.journal-card {
    background: rgba(17, 24, 39, 0.88);
    border: 1px solid rgba(148, 163, 184, 0.16);
    border-left: 5px solid #38BDF8;
    border-radius: 14px;
    padding: 16px 20px;
    margin-bottom: 12px;
}

.journal-buy { border-left-color: #10B981; }
.journal-sell { border-left-color: #F97316; }
.journal-hold { border-left-color: #38BDF8; }
.journal-tp { border-left-color: #059669; background: rgba(5, 150, 105, 0.08); }
.journal-sl { border-left-color: #DC2626; background: rgba(220, 38, 38, 0.08); }

.journal-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 8px;
    margin-bottom: 8px;
}

.journal-action { font-size: 1.02rem; font-weight: 700; color: #F8FAFC; }
.journal-time { font-size: 0.84rem; color: #94A3B8; }
.journal-meta { font-size: 0.88rem; color: #CBD5E1; margin-bottom: 6px; }
.journal-reason { font-size: 0.95rem; color: #E2E8F0; line-height: 1.55; }
</style>
"""
st.markdown(CUSTOM_CSS, unsafe_allow_html=True)


def _to_bkk_series(series: pd.Series) -> pd.Series:
    """Safely converts string or datetime64[us, UTC] series to Asia/Bangkok timezone."""
    dt = pd.to_datetime(series, errors="coerce", utc=True)
    return dt.dt.tz_convert(THAI_TZ)


def _filter_and_sort_by_bkk_date(
    df: pd.DataFrame,
    time_col: str,
    selected_date: Any,
    show_all: bool,
) -> pd.DataFrame:
    if df.empty or time_col not in df.columns:
        return df
    bkk_dt = _to_bkk_series(df[time_col])
    work = df.assign(_bkk_sort_dt=bkk_dt)
    if not show_all and selected_date is not None:
        work = work[work["_bkk_sort_dt"].dt.date == selected_date]
    work = work.sort_values(by="_bkk_sort_dt", ascending=False, na_position="last")
    return work.drop(columns=["_bkk_sort_dt"])


def _to_thai_time(val: Any) -> str:
    if val is None or str(val).strip() in ("", "NaT", "None", "nan"):
        return "-"
    try:
        if pd.isna(val):
            return "-"
    except Exception:
        pass
    try:
        if isinstance(val, pd.Timestamp):
            dt = val.to_pydatetime()
        elif isinstance(val, datetime):
            dt = val
        else:
            dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt_th = dt.astimezone(THAI_TZ)
        return f"{dt_th.day} {THAI_MONTHS[dt_th.month]} {dt_th.strftime('%H:%M')} น."
    except Exception:
        return str(val)


def _get_storage(db_path: str, database_url: str = "") -> Any:
    if database_url:
        from src.storage import PostgresStorage

        return PostgresStorage(database_url, initial_capital_thb=INITIAL_CAPITAL_THB)
    from src.storage import SQLiteStorage

    return SQLiteStorage(db_path=db_path, initial_capital_thb=INITIAL_CAPITAL_THB)


def _connect_readonly(db_path: str) -> sqlite3.Connection:
    abs_path = Path(db_path).resolve()
    if not abs_path.exists():
        raise FileNotFoundError(f"ไม่พบไฟล์ฐานข้อมูล: {abs_path}")
    uri = f"file:{abs_path.as_posix()}?mode=ro"
    return sqlite3.connect(uri, uri=True, check_same_thread=False)


def _load_data(db_path: str, database_url: str = "") -> dict[str, pd.DataFrame]:
    if database_url:
        from src.storage import PostgresStorage

        store = PostgresStorage(database_url, initial_capital_thb=INITIAL_CAPITAL_THB)
        with store._conn() as conn:
            raw_conn = getattr(conn, "_conn", conn)
            agents = pd.read_sql_query("SELECT * FROM agents ORDER BY id ASC", raw_conn)
            strategies = pd.read_sql_query("SELECT * FROM strategies ORDER BY id DESC", raw_conn)
            trades = pd.read_sql_query("SELECT * FROM trades ORDER BY id DESC", raw_conn)
            lessons = pd.read_sql_query("SELECT * FROM failure_lessons ORDER BY id DESC", raw_conn)
            try:
                journal = pd.read_sql_query("SELECT * FROM decision_logs ORDER BY id DESC LIMIT 30", raw_conn)
            except Exception:
                journal = pd.DataFrame()
            try:
                manual_logs = pd.read_sql_query("SELECT * FROM manual_action_logs ORDER BY id DESC LIMIT 30", raw_conn)
            except Exception:
                manual_logs = pd.DataFrame()
            try:
                weekly_reviews = pd.read_sql_query("SELECT * FROM weekly_reviews ORDER BY id DESC LIMIT 5", raw_conn)
            except Exception:
                weekly_reviews = pd.DataFrame()
            try:
                scheduler_logs = pd.read_sql_query("SELECT * FROM scheduler_logs ORDER BY id DESC LIMIT 20", raw_conn)
            except Exception:
                scheduler_logs = pd.DataFrame()
        return {
            "agents": agents,
            "strategies": strategies,
            "trades": trades,
            "lessons": lessons,
            "journal": journal,
            "manual_logs": manual_logs,
            "weekly_reviews": weekly_reviews,
            "scheduler_logs": scheduler_logs,
        }

    with _connect_readonly(db_path) as conn:
        agents = pd.read_sql_query("SELECT * FROM agents ORDER BY id ASC", conn)
        strategies = pd.read_sql_query("SELECT * FROM strategies ORDER BY id DESC", conn)
        trades = pd.read_sql_query("SELECT * FROM trades ORDER BY id DESC", conn)
        lessons = pd.read_sql_query("SELECT * FROM failure_lessons ORDER BY id DESC", conn)
        try:
            journal = pd.read_sql_query("SELECT * FROM decision_logs ORDER BY id DESC LIMIT 30", conn)
        except Exception:
            journal = pd.DataFrame()
        try:
            manual_logs = pd.read_sql_query("SELECT * FROM manual_action_logs ORDER BY id DESC LIMIT 30", conn)
        except Exception:
            manual_logs = pd.DataFrame()
        try:
            weekly_reviews = pd.read_sql_query("SELECT * FROM weekly_reviews ORDER BY id DESC LIMIT 5", conn)
        except Exception:
            weekly_reviews = pd.DataFrame()
        try:
            scheduler_logs = pd.read_sql_query("SELECT * FROM scheduler_logs ORDER BY id DESC LIMIT 20", conn)
        except Exception:
            scheduler_logs = pd.DataFrame()
    return {
        "agents": agents,
        "strategies": strategies,
        "trades": trades,
        "lessons": lessons,
        "journal": journal,
        "manual_logs": manual_logs,
        "weekly_reviews": weekly_reviews,
        "scheduler_logs": scheduler_logs,
    }


def _get_runner_status(db_path: str, database_url: str = "") -> tuple[str, str]:
    try:
        if database_url:
            from src.storage import PostgresStorage

            store = PostgresStorage(database_url, initial_capital_thb=INITIAL_CAPITAL_THB)
            mode, updated = store.get_active_runner_info()
            return mode, _to_thai_time(updated)

        abs_path = Path(db_path).resolve()
        if not abs_path.exists():
            return "server", "-"
        with _connect_readonly(db_path) as conn:
            row = conn.execute("SELECT value, updated_at FROM bot_settings WHERE key = 'active_runner'").fetchone()
            if row:
                return str(row[0]).strip().lower(), _to_thai_time(row[1])
    except Exception:
        pass
    return "server", "-"


def _set_runner_status(mode: str, db_path: str, database_url: str = "") -> None:
    if database_url:
        from src.storage import PostgresStorage

        PostgresStorage(database_url, initial_capital_thb=INITIAL_CAPITAL_THB).set_active_runner(mode)
        return

    from src.storage import SQLiteStorage

    SQLiteStorage(db_path=db_path, initial_capital_thb=INITIAL_CAPITAL_THB).set_active_runner(mode)


def _format_trades_table(df: pd.DataFrame, is_closed: bool) -> pd.DataFrame:
    if df.empty:
        return df

    time_col = "closed_at" if is_closed else "opened_at"
    out = pd.DataFrame()
    out["เหรียญ"] = df["symbol"]
    out["ฝั่ง (ซื้อ/ขาย)"] = df["side"].map(lambda s: SIDE_TH.get(str(s), str(s)))
    out["เงินที่ใช้ (บาท)"] = df["amount_thb"].map(lambda x: f"{float(x):,.2f}")
    out["ราคาเข้า"] = df["entry_price"].map(lambda x: f"{float(x):,.2f}")
    out["ราคาออก"] = df["exit_price"].map(lambda x: f"{float(x):,.2f}" if pd.notna(x) else "-")
    out["กำไร/ขาดทุน (บาท)"] = df["pnl_thb"].map(
        lambda x: f"{float(x):+,.2f}" if pd.notna(x) else "รอปิดออเดอร์"
    )
    out["เวลา"] = df[time_col].map(_to_thai_time)
    return out


def _render_tradingview_widget() -> None:
    st.markdown('<div class="section-title">📊 กราฟราคา BTC/USDT แบบเรียลไทม์</div>', unsafe_allow_html=True)
    tv_html = """
    <div class="tradingview-widget-container" style="height:500px;width:100%;border-radius:16px;overflow:hidden;border:1px solid rgba(148,163,184,0.16);">
      <div id="tradingview_btcusdt" style="height:100%;width:100%;"></div>
      <script type="text/javascript" src="https://s3.tradingview.com/tv.js"></script>
      <script type="text/javascript">
      new TradingView.widget({
        "autosize": true,
        "symbol": "BINANCE:BTCUSDT",
        "interval": "15",
        "timezone": "Asia/Bangkok",
        "theme": "dark",
        "style": "1",
        "locale": "th",
        "enable_publishing": false,
        "allow_symbol_change": true,
        "hide_top_toolbar": false,
        "hide_side_toolbar": false,
        "withdateranges": true,
        "save_image": false,
        "container_id": "tradingview_btcusdt"
      });
      </script>
    </div>
    """
    components.html(tv_html, height=510)


def _render_equity_curve(closed_df: pd.DataFrame) -> None:
    st.markdown('<div class="section-title">📈 กราฟการเติบโตของพอร์ต (Equity Curve)</div>', unsafe_allow_html=True)

    labels: list[str] = ["เริ่มต้นทุน"]
    balances: list[float] = [INITIAL_CAPITAL_THB]
    trade_notes: list[str] = ["ทุนตั้งต้น 1,000.00 บาท"]

    if not closed_df.empty:
        sort_dt = pd.to_datetime(closed_df["closed_at"], errors="coerce", utc=True)
        ordered = closed_df.assign(_sort_dt=sort_dt).sort_values(by="_sort_dt", ascending=True, na_position="last")
        running = INITIAL_CAPITAL_THB
        for _, row in ordered.iterrows():
            pnl = float(row["pnl_thb"]) if pd.notna(row["pnl_thb"]) else 0.0
            running = round(running + pnl, 2)
            time_label = _to_thai_time(row["closed_at"])
            side_label = SIDE_TH.get(str(row["side"]), str(row["side"]))
            labels.append(time_label)
            balances.append(running)
            trade_notes.append(f"ไม้{side_label} {row['symbol']} ({pnl:+,.2f} บาท)")

    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=labels,
            y=balances,
            mode="lines+markers",
            name="ยอดเงินในพอร์ต",
            line=dict(color="#34D399", width=3),
            marker=dict(size=8, color="#38BDF8", line=dict(width=1.5, color="#0B1120")),
            fill="tozeroy",
            fillcolor="rgba(52, 211, 153, 0.12)",
            customdata=trade_notes,
            hovertemplate=(
                "<b>เวลา:</b> %{x}<br>"
                "<b>ยอดเงินในพอร์ต:</b> %{y:,.2f} บาท<br>"
                "<b>รายการ:</b> %{customdata}<extra></extra>"
            ),
        )
    )
    fig.add_hline(
        y=INITIAL_CAPITAL_THB,
        line_dash="dot",
        line_color="rgba(148, 163, 184, 0.55)",
        annotation_text=f"ทุนตั้งต้น {INITIAL_CAPITAL_THB:,.0f} บาท",
        annotation_font_color="#94A3B8",
    )
    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="rgba(17, 24, 39, 0.82)",
        plot_bgcolor="rgba(15, 23, 42, 0.65)",
        height=340,
        margin=dict(l=20, r=20, t=24, b=20),
        xaxis_title="ช่วงเวลา (เวลาไทย)",
        yaxis_title="ยอดเงินในพอร์ต (บาท)",
        font=dict(family="Noto Sans Thai, sans-serif", color="#E2E8F0"),
        hovermode="x unified",
    )
    st.plotly_chart(fig, width="stretch")


@st.cache_data(ttl=60)
def _fetch_btc_klines(limit: int = 48) -> pd.DataFrame:
    """Fetches recent 1h BTCUSDT candles from Binance Testnet, with synthetic fallback."""
    base_url = os.getenv("BINANCE_BASE_URL", "https://testnet.binance.vision/api").rstrip("/")
    try:
        import requests

        resp = requests.get(
            f"{base_url}/v3/klines",
            params={"symbol": "BTCUSDT", "interval": "1h", "limit": limit},
            timeout=5,
        )
        resp.raise_for_status()
        rows = resp.json()
        data = [
            {
                "time": datetime.fromtimestamp(r[0] / 1000, tz=timezone.utc).astimezone(THAI_TZ),
                "open": float(r[1]),
                "high": float(r[2]),
                "low": float(r[3]),
                "close": float(r[4]),
            }
            for r in rows
        ]
        if data:
            return pd.DataFrame(data)
    except Exception:
        pass

    now_th = datetime.now(THAI_TZ)
    base_price = 95000.0
    fallback = []
    for i in range(limit):
        t = now_th - timedelta(hours=limit - i)
        c = base_price + ((i % 7) - 3) * 180.0
        fallback.append({"time": t, "open": c - 80, "high": c + 140, "low": c - 140, "close": c})
    return pd.DataFrame(fallback)


def _render_custom_schedule_panel(db_path: str, database_url: str) -> None:
    st.markdown('<div class="section-title">⏰ ตั้งเวลาเทรดรอบถัดไป (Custom Schedule)</div>', unsafe_allow_html=True)
    try:
        storage = _get_storage(db_path, database_url)
        old_interval, old_next_at = storage.get_schedule_settings()
    except Exception as exc:
        st.warning(f"ไม่สามารถอ่านการตั้งค่าเวลาได้: {exc}")
        return

    next_label = _to_thai_time(old_next_at) if old_next_at else "ตามรอบอัตโนมัติถัดไป"
    st.caption(f"รอบปัจจุบัน: ทุก **{old_interval:g} ชั่วโมง** · รอบถัดไปที่ตั้งไว้: **{next_label}**")

    with st.form("custom_schedule_form", clear_on_submit=False):
        c1, c2, c3 = st.columns([1, 1, 1])
        with c1:
            mode_choice = st.radio(
                "รูปแบบการตั้งเวลา",
                options=["อีกกี่ชั่วโมง/นาที", "กำหนดวันเวลาเอง (เวลาไทย)"],
                horizontal=True,
            )
        with c2:
            new_interval_hours = st.number_input(
                "ความถี่รอบถัดไป (ชั่วโมง)",
                min_value=0.25,
                max_value=72.0,
                value=float(old_interval or 4.0),
                step=0.25,
                help="เช่น 0.5 = 30 นาที, 1 = 1 ชม., 4 = 4 ชม.",
            )
        with c3:
            now_bkk = datetime.now(THAI_TZ)
            custom_date = st.date_input("วันที่รอบถัดไป", value=now_bkk.date())
            custom_time = st.time_input("เวลารอบถัดไป (น.)", value=(now_bkk + timedelta(hours=float(old_interval or 4.0))).time().replace(second=0, microsecond=0))

        schedule_reason = st.text_input(
            "เหตุผลในการเปลี่ยนเวลาเทรด (จำเป็นต้องกรอกก่อนบันทึก)*",
            placeholder="เช่น ตลาดผันผวนแรงช่วงข่าว CPI อยากให้บอทเช็กถี่ขึ้นทุก 1 ชม.",
        )
        submitted = st.form_submit_button("💾 บันทึกเวลาเทรดใหม่", use_container_width=True)

        if submitted:
            if not schedule_reason or not schedule_reason.strip():
                st.warning("⚠️ กรุณากรอกเหตุผลก่อนบันทึกการเปลี่ยนเวลาเทรด (ห้ามเว้นว่าง)")
            else:
                if mode_choice == "อีกกี่ชั่วโมง/นาที":
                    target_utc = datetime.now(timezone.utc) + timedelta(hours=float(new_interval_hours))
                else:
                    target_bkk = datetime.combine(custom_date, custom_time).replace(tzinfo=THAI_TZ)
                    target_utc = target_bkk.astimezone(timezone.utc)

                storage.set_schedule_settings(interval_hours=float(new_interval_hours), next_run_at=target_utc)
                storage.add_manual_action_log(
                    action_type="CHANGE_SCHEDULE",
                    old_interval_hours=float(old_interval),
                    new_interval_hours=float(new_interval_hours),
                    reason=schedule_reason.strip(),
                    reason_status="COMPLETED",
                )
                st.success(f"✅ อัปเดตเวลาเทรดเป็นทุก {new_interval_hours:g} ชม. (รอบถัดไป: {_to_thai_time(target_utc)}) และบันทึกเหตุผลแล้ว!")
                st.rerun()


def _render_manual_trade_and_sl_panel(
    db_path: str,
    database_url: str,
    balance_thb: float,
    open_df: pd.DataFrame,
) -> None:
    st.markdown('<div class="section-title">🕹️ แผงเทรดเอง & เลือกจุด Stop Loss บนกราฟ (ทันจังหวะตลาด)</div>', unsafe_allow_html=True)
    candles = _fetch_btc_klines(limit=48)
    current_price = float(candles["close"].iloc[-1])
    min_price = float(candles["low"].min()) * 0.985
    max_price = float(candles["high"].max()) * 1.015

    if "manual_sl_price" not in st.session_state:
        st.session_state["manual_sl_price"] = round(current_price * 0.98, 2)

    sl_price = float(st.session_state["manual_sl_price"])
    sl_price = max(min_price, min(max_price, sl_price))

    fig = go.Figure()
    fig.add_trace(
        go.Candlestick(
            x=candles["time"],
            open=candles["open"],
            high=candles["high"],
            low=candles["low"],
            close=candles["close"],
            name="BTCUSDT (1H)",
        )
    )
    fig.add_hline(
        y=sl_price,
        line_dash="dash",
        line_color="#EF4444",
        line_width=2,
        annotation_text=f"Stop Loss: {sl_price:,.2f} USDT",
        annotation_position="top left",
        annotation_font_color="#FCA5A5",
    )
    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="rgba(17, 24, 39, 0.82)",
        plot_bgcolor="rgba(15, 23, 42, 0.65)",
        height=360,
        margin=dict(l=20, r=20, t=24, b=20),
        xaxis_rangeslider_visible=False,
        font=dict(family="Noto Sans Thai, sans-serif", color="#E2E8F0"),
        clickmode="event+select",
    )

    chart_event = st.plotly_chart(fig, width="stretch", on_select="rerun", key="manual_sl_chart")
    if chart_event and isinstance(chart_event, dict):
        points = chart_event.get("selection", {}).get("points", [])
        if points:
            pt = points[0]
            picked_y = pt.get("y") or pt.get("low") or pt.get("close")
            if picked_y is not None:
                picked_val = round(float(picked_y), 2)
                if picked_val != st.session_state["manual_sl_price"]:
                    st.session_state["manual_sl_price"] = picked_val
                    st.rerun()

    col_sl1, col_sl2, col_amt = st.columns([1.2, 1.0, 1.0])
    with col_sl1:
        slider_sl = st.slider(
            "เลื่อนปรับเส้น Stop Loss บนกราฟ (USDT) — หรือคลิกเลือกจุดบนกราฟ",
            min_value=round(min_price, 2),
            max_value=round(max_price, 2),
            value=round(float(st.session_state["manual_sl_price"]), 2),
            step=10.0,
        )
        if slider_sl != st.session_state["manual_sl_price"]:
            st.session_state["manual_sl_price"] = slider_sl
            st.rerun()
    with col_sl2:
        num_sl = st.number_input(
            "ราคา Stop Loss (USDT)",
            min_value=1.0,
            value=round(float(st.session_state["manual_sl_price"]), 2),
            step=50.0,
        )
        if num_sl != st.session_state["manual_sl_price"]:
            st.session_state["manual_sl_price"] = num_sl
            st.rerun()
    with col_amt:
        max_amt = max(10.0, float(balance_thb))
        trade_amount_thb = st.number_input(
            "จำนวนเงินต่อไม้ (บาท)",
            min_value=10.0,
            max_value=max_amt,
            value=min(100.0, max_amt),
            step=10.0,
        )

    sl_pct_calc = max(0.2, min(25.0, abs(current_price - st.session_state["manual_sl_price"]) / current_price * 100.0))
    st.caption(f"ราคาปัจจุบัน: **{current_price:,.2f} USDT** · Stop Loss ที่เลือก: **{st.session_state['manual_sl_price']:,.2f} USDT** ({sl_pct_calc:.2f}%)")

    b1, b2, b3, b4 = st.columns(4)
    storage = _get_storage(db_path, database_url)

    def _execute_manual_order(side: str) -> None:
        agent = storage.get_active_agent()
        fee = round(float(trade_amount_thb) * 0.001, 4)
        if agent.balance_thb < float(trade_amount_thb) + fee:
            st.error("ยอดเงินสดไม่เพียงพอสำหรับคำสั่งนี้ + ค่าธรรมเนียม 0.1%")
            return
        storage.update_agent_balance(agent.id, agent.balance_thb - float(trade_amount_thb) - fee)
        trade = storage.create_trade(
            agent_id=agent.id,
            strategy_id=None,
            symbol="BTCUSDT",
            side=side,
            entry_price=current_price,
            amount_thb=float(trade_amount_thb),
            fee_thb=fee,
            stop_loss_pct=sl_pct_calc,
            take_profit_pct=max(2.0, sl_pct_calc * 2.0),
        )
        storage.add_manual_action_log(
            action_type="MANUAL_BUY" if side == "BUY" else "MANUAL_SELL",
            symbol="BTCUSDT",
            price=current_price,
            amount_thb=float(trade_amount_thb),
            stop_loss_price=float(st.session_state["manual_sl_price"]),
            reason=None,
            reason_status="PENDING",
        )
        st.success(f"⚡ เปิดออเดอร์ Manual {side} #{trade.id} ทันทีแล้ว! กรุณากรอกเหตุผลย้อนหลังด้านล่าง")
        st.rerun()

    with b1:
        if st.button("🟢 BUY (ซื้อทันที)", use_container_width=True):
            _execute_manual_order("BUY")
    with b2:
        if st.button("🟠 SELL (ขายทันที)", use_container_width=True):
            _execute_manual_order("SELL")
    with b3:
        if st.button("🛑 STOP LOSS (ตั้งจุด SL)", use_container_width=True):
            if not open_df.empty:
                for _, row in open_df.iterrows():
                    storage.update_trade_stop_loss(int(row["id"]), sl_pct_calc)
            storage.add_manual_action_log(
                action_type="SET_STOP_LOSS",
                symbol="BTCUSDT",
                price=current_price,
                stop_loss_price=float(st.session_state["manual_sl_price"]),
                reason=None,
                reason_status="PENDING",
            )
            st.success(f"⚡ บันทึกจุด Stop Loss @ {st.session_state['manual_sl_price']:,.2f} USDT ทันทีแล้ว! กรุณากรอกเหตุผลย้อนหลังด้านล่าง")
            st.rerun()
    with b4:
        if st.button("🚨 ปิดออเดอร์ด้วย SL ทันที", use_container_width=True, disabled=open_df.empty):
            agent = storage.get_active_agent()
            bal = agent.balance_thb
            for _, row in open_df.iterrows():
                entry_p = float(row["entry_price"])
                amt = float(row["amount_thb"])
                entry_fee = float(row["fee_thb"])
                side = str(row["side"])
                raw_move = ((current_price - entry_p) / entry_p) * 100.0 if entry_p > 0 else 0.0
                signed_move = raw_move if side == "BUY" else -raw_move
                gross = amt * (1.0 + signed_move / 100.0)
                exit_fee = round(max(0.0, gross) * 0.001, 4)
                net_pnl = round(gross - amt - entry_fee - exit_fee, 2)
                storage.close_trade(int(row["id"]), exit_price=current_price, fee_thb=exit_fee, pnl_thb=net_pnl)
                bal += max(0.0, gross - exit_fee)
            storage.update_agent_balance(agent.id, bal)
            storage.add_manual_action_log(
                action_type="CLOSE_STOP_LOSS",
                symbol="BTCUSDT",
                price=current_price,
                stop_loss_price=float(st.session_state["manual_sl_price"]),
                reason=None,
                reason_status="PENDING",
            )
            st.success("⚡ ปิดออเดอร์ด้วย Stop Loss ทันทีแล้ว! กรุณากรอกเหตุผลย้อนหลังด้านล่าง")
            st.rerun()

    # Post-Action Reason Prompt for any PENDING manual_action_logs (reason IS NULL)
    try:
        pending_list = storage.get_pending_manual_actions()
    except Exception:
        pending_list = []

    if pending_list:
        st.warning(f"📝 ระบุเหตุผลย้อนหลัง (จำเป็นต้องกรอก) — มี {len(pending_list)} รายการที่รอกรอกเหตุผล")
        for item in pending_list:
            item_id = int(item["id"])
            act_type = str(item.get("action_type", ""))
            when_str = _to_thai_time(item.get("created_at"))
            price_str = f"{float(item['price']):,.2f}" if item.get("price") is not None else "-"
            sl_str = f"{float(item['stop_loss_price']):,.2f}" if item.get("stop_loss_price") is not None else "-"
            amt_str = f"{float(item['amount_thb']):,.2f} บาท" if item.get("amount_thb") is not None else "-"

            with st.form(key=f"pending_reason_form_{item_id}"):
                st.markdown(
                    f"**#{item_id} · {act_type}** ({when_str}) | ราคา: {price_str} | จำนวน: {amt_str} | SL: {sl_str}"
                )
                reason_input = st.text_input(
                    "เหตุผลที่ตัดสินใจกดคำสั่งนี้*",
                    key=f"reason_input_{item_id}",
                    placeholder="เช่น แนวรับหลุด/ข่าวแรง/ล็อกกำไร (หากเป็นการทดสอบให้พิมพ์คำว่า test หรือ ทดสอบ)",
                )
                save_btn = st.form_submit_button("✅ บันทึกเหตุผล", use_container_width=True)
                if save_btn:
                    if not reason_input or not reason_input.strip():
                        st.error("กรุณากรอกเหตุผลก่อนบันทึก")
                    else:
                        storage.update_manual_action_reason(item_id, reason_input.strip())
                        st.success(f"บันทึกเหตุผลรายการ #{item_id} เรียบร้อยแล้ว!")
                        st.rerun()


def _render_weekly_review_panel(
    db_path: str,
    database_url: str,
    weekly_reviews_df: pd.DataFrame,
) -> None:
    st.markdown('<div class="section-title">🧠 สรุปเหตุผลการเทรดเองประจำสัปดาห์ (Weekly Self-Improvement Review)</div>', unsafe_allow_html=True)
    if st.button("✨ สั่งวิเคราะห์สรุปรายสัปดาห์ (7 วันล่าสุด)", use_container_width=True):
        try:
            from weekly_review import run_weekly_review

            storage = _get_storage(db_path, database_url)
            api_key = _get_secret_or_env("GEMINI_API_KEY", GEMINI_API_KEY)
            model = _get_secret_or_env("GEMINI_MODEL", GEMINI_MODEL) or "gemini-2.5-flash"
            res = run_weekly_review(
                storage=storage,
                api_key=api_key,
                model=model,
                dry_run=not bool(api_key),
            )
            st.success(
                f"✅ วิเคราะห์รายสัปดาห์เสร็จสิ้น (บันทึก #{res['id']} · ตัดรายการ test/ทดสอบ ออก {res['excluded_test_count']} รายการ)"
            )
            st.rerun()
        except Exception as exc:
            st.error(f"ไม่สามารถสรุปรายสัปดาห์ได้: {exc}")

    if weekly_reviews_df.empty:
        st.info("ยังไม่มีรายงานสรุปรายสัปดาห์ — กดปุ่มด้านบนเพื่อเริ่มวิเคราะห์ได้เลยครับ")
        return

    latest = weekly_reviews_df.iloc[0]
    w_start = _to_thai_time(latest.get("week_start"))
    w_end = _to_thai_time(latest.get("week_end"))
    total_act = int(latest.get("total_manual_actions") or 0)
    excluded_cnt = int(latest.get("excluded_test_count") or 0)
    summary_text = html.escape(str(latest.get("summary_text") or "-"))
    balance_findings = html.escape(str(latest.get("balance_findings") or "-"))

    st.markdown(
        f"""
        <div class="strategy-card">
            <div class="strategy-header">
                <div class="strategy-name">📊 รายงานรอบ {w_start} — {w_end}</div>
                <span class="badge badge-verified">Manual จริง {total_act} · ตัด Test ออก {excluded_cnt}</span>
            </div>
            <div class="strategy-line"><b>📝 สรุปพฤติกรรมและความแม่นยำ:</b> {summary_text}</div>
            <div class="strategy-line"><b>⚖️ ข้อเสนอแนะจุดสมดุล (บอท vs คน):</b> {balance_findings}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _badge_class(status: str) -> str:
    return {
        "VERIFIED_SKILL": "badge-verified",
        "TESTING": "badge-testing",
        "SUSPENDED": "badge-suspended",
        "ARCHIVED": "badge-archived",
    }.get(status, "badge-testing")


def _render_scheduler_logs_panel(scheduler_logs_df: pd.DataFrame) -> None:
    st.markdown('<div class="section-title">🕒 ประวัติการทำงานของ Scheduler (scheduler_logs)</div>', unsafe_allow_html=True)
    if scheduler_logs_df.empty:
        st.info("ยังไม่มีประวัติการทำงานของ Scheduler (จะเริ่มบันทึกเมื่อมีการเรียก /api/cron/run_bot)")
        return

    status_badge_map = {
        "RUNNING": "⏳ RUNNING",
        "SUCCESS": "✅ SUCCESS",
        "SKIPPED": "⏭️ SKIPPED",
        "ERROR": "❌ ERROR",
    }
    rows: list[dict[str, str]] = []
    for _, row in scheduler_logs_df.head(15).iterrows():
        raw_status = str(row.get("status") or "-").upper()
        msg = str(row.get("message") or "-")
        err = row.get("error_detail")
        if err is not None and pd.notna(err) and str(err).strip():
            first_line = str(err).strip().splitlines()[-1][:120]
            msg = f"{msg} ({first_line})"
        rows.append(
            {
                "งาน": str(row.get("job_name") or "run_bot"),
                "สถานะ": status_badge_map.get(raw_status, raw_status),
                "เริ่ม": _to_thai_time(row.get("started_at")),
                "จบ": _to_thai_time(row.get("finished_at")) if pd.notna(row.get("finished_at")) else "-",
                "ผลลัพธ์": msg[:180],
            }
        )
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)


def _render_dashboard(
    db_path: str,
    database_url: str = "",
    selected_date: Any = None,
    show_all_dates: bool = False,
) -> None:
    try:
        data = _load_data(db_path, database_url=database_url)
    except FileNotFoundError as exc:
        st.error(str(exc))
        st.info("กรุณารัน `python main.py once --sqlite` หรือ `python main.py run --sqlite` เพื่อสร้างฐานข้อมูลก่อนครับ")
        return
    except Exception as exc:
        st.error(f"ไม่สามารถอ่านข้อมูลได้: {exc}")
        return

    agents_df = data["agents"]
    strategies_df = data["strategies"]
    trades_df = data["trades"]
    lessons_df = data["lessons"]
    journal_df = data["journal"]
    weekly_reviews_df = data.get("weekly_reviews", pd.DataFrame())
    scheduler_logs_df = data.get("scheduler_logs", pd.DataFrame())

    # Agent stats
    if not agents_df.empty:
        agent = agents_df.iloc[0]
        balance_thb = float(agent["balance_thb"])
        agent_name = str(agent["name"])
        agent_gen = int(agent["generation"])
        agent_status_raw = str(agent["status"])
    else:
        balance_thb = INITIAL_CAPITAL_THB
        agent_name = "Gen-0"
        agent_gen = 0
        agent_status_raw = "ACTIVE"

    agent_status_th = STATUS_TH.get(agent_status_raw, agent_status_raw)
    balance_diff = balance_thb - INITIAL_CAPITAL_THB

    # Monthly PnL %
    now_utc = datetime.now(timezone.utc)
    closed_df = trades_df[trades_df["status"] == "CLOSED"] if not trades_df.empty else pd.DataFrame()
    open_df = trades_df[trades_df["status"] == "OPEN"] if not trades_df.empty else pd.DataFrame()

    if not closed_df.empty and "closed_at" in closed_df.columns:
        closed_dt = pd.to_datetime(closed_df["closed_at"], errors="coerce", utc=True)
        monthly_closed = closed_df[(closed_dt.dt.year == now_utc.year) & (closed_dt.dt.month == now_utc.month)]
        monthly_pnl = float(monthly_closed["pnl_thb"].fillna(0).sum())
    else:
        monthly_pnl = 0.0

    monthly_pnl_pct = (monthly_pnl / INITIAL_CAPITAL_THB) * 100.0 if INITIAL_CAPITAL_THB > 0 else 0.0
    total_wins = int(strategies_df["wins"].sum()) if not strategies_df.empty else 0
    total_losses = int(strategies_df["losses"].sum()) if not strategies_df.empty else 0

    # Header & Friendly Status Banner
    now_th_str = _to_thai_time(now_utc.isoformat())
    st.markdown(
        f"""
        <div class="hero-header">
            <div>
                <h1 class="hero-title">📈 พอร์ต AI เทรดอัตโนมัติ (จำลอง)</h1>
                <div class="hero-subtitle">ทุนเริ่มต้น {INITIAL_CAPITAL_THB:,.0f} บาท · อัปเดตล่าสุด {now_th_str}</div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    is_halted = monthly_pnl_pct <= -10.0
    if is_halted:
        banner_text = "🛑 สถานะตอนนี้: บอทหยุดเทรดชั่วคราวทั้งเดือน เพื่อปกป้องเงินต้น (ขาดทุนแตะ -10%)"
        banner_cls = "status-banner halted"
    elif not open_df.empty:
        banner_text = f"⚡ สถานะตอนนี้: บอทกำลังถือออเดอร์อยู่ {len(open_df)} รายการ และเฝ้าเช็กราคา TP/SL ทุก 1 นาที"
        banner_cls = "status-banner"
    else:
        banner_text = "🛡️ สถานะตอนนี้: บอทกำลังถือเงินสดรอดูจังหวะ"
        banner_cls = "status-banner"

    st.markdown(f'<div class="{banner_cls}">{banner_text}</div>', unsafe_allow_html=True)

    # 1. KPI Cards
    bal_cls = "accent-green" if balance_diff > 0 else ("accent-red" if balance_diff < 0 else "accent-blue")
    pnl_cls = "accent-green" if monthly_pnl_pct > 0 else ("accent-red" if monthly_pnl_pct < 0 else "accent-muted")
    bot_cls = "accent-red" if is_halted else "accent-green"

    st.markdown(
        f"""
        <div class="kpi-grid">
            <div class="kpi-card">
                <div class="kpi-label">เงินสดในพอร์ต</div>
                <div class="kpi-value">{balance_thb:,.2f} บาท</div>
                <div class="kpi-sub {bal_cls}">{balance_diff:+,.2f} บาท จากทุนตั้งต้น</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">กำไร/ขาดทุนเดือนนี้</div>
                <div class="kpi-value {pnl_cls}">{monthly_pnl_pct:+.2f}%</div>
                <div class="kpi-sub accent-muted">{monthly_pnl:+,.2f} บาท (ลิมิต -10%)</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">สถิติชนะ / แพ้</div>
                <div class="kpi-value">{total_wins} / {total_losses}</div>
                <div class="kpi-sub accent-blue">ชนะ {total_wins} ครั้ง · แพ้ {total_losses} ครั้ง</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">สถานะบอท</div>
                <div class="kpi-value {bot_cls}">{'หยุดพัก' if is_halted else agent_status_th}</div>
                <div class="kpi-sub accent-muted">{html.escape(agent_name)} (รุ่น Gen-{agent_gen})</div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    # 2. Equity Curve (always uses full closed history)
    _render_equity_curve(closed_df)

    # 2.5 Custom Schedule + Manual Trade & Stop Loss Chart
    _render_custom_schedule_panel(db_path, database_url)
    _render_manual_trade_and_sl_panel(db_path, database_url, balance_thb=balance_thb, open_df=open_df)

    # Filter & sort display tables/cards (newest first, Bangkok TZ)
    display_open_df = _filter_and_sort_by_bkk_date(open_df, "opened_at", selected_date, show_all_dates)
    display_closed_df = _filter_and_sort_by_bkk_date(closed_df, "closed_at", selected_date, show_all_dates)
    journal_time_col = "created_at" if (not journal_df.empty and "created_at" in journal_df.columns) else "timestamp"
    display_journal_df = _filter_and_sort_by_bkk_date(journal_df, journal_time_col, selected_date, show_all_dates)
    display_lessons_df = _filter_and_sort_by_bkk_date(lessons_df, "created_at", selected_date, show_all_dates)
    filter_note = "แสดงทั้งหมด (ทุกวัน)" if show_all_dates else f"แสดงเฉพาะวันที่ {selected_date.strftime('%d/%m/%Y')} (เวลาไทย)"

    # 3. Trades (OPEN / CLOSED)
    st.markdown(f'<div class="section-title">📋 รายการเทรด · <span style="font-size:0.85rem;color:#94A3B8;font-weight:400;">{filter_note}</span></div>', unsafe_allow_html=True)
    tab_open, tab_closed = st.tabs([
        f"🟢 ออเดอร์ที่เปิดอยู่ ({len(display_open_df)})",
        f"📜 ประวัติการเทรดที่ปิดแล้ว ({len(display_closed_df)})",
    ])
    with tab_open:
        if display_open_df.empty:
            st.info("ไม่มีออเดอร์ที่เปิดอยู่ในช่วงเวลาที่เลือก — บอทถือเงินสดปลอดภัย")
        else:
            st.dataframe(_format_trades_table(display_open_df, is_closed=False), width="stretch", hide_index=True)

    with tab_closed:
        if display_closed_df.empty:
            st.info("ไม่มีประวัติการเทรดที่ปิดแล้วในช่วงเวลาที่เลือก")
        else:
            st.dataframe(_format_trades_table(display_closed_df, is_closed=True), width="stretch", hide_index=True)

    # 3. Strategy Summary Cards
    st.markdown('<div class="section-title">🧠 การ์ดสรุปกลยุทธ์ของ AI</div>', unsafe_allow_html=True)
    if strategies_df.empty:
        st.info("ยังไม่มีกลยุทธ์ในระบบ")
    else:
        cols = st.columns(2)
        for idx, (_, row) in enumerate(strategies_df.iterrows()):
            raw_status = str(row["status"])
            status_label = STATUS_TH.get(raw_status, raw_status)
            regime_label = REGIME_TH.get(str(row["market_regime"]), str(row["market_regime"]))

            try:
                rules = json.loads(row["json_rules"] or "{}")
            except Exception:
                rules = {}

            max_pos_pct = float(rules.get("max_position_pct", 0.25)) * 100.0
            sl_pct = float(rules.get("default_sl_pct", 1.5))
            tp_pct = float(rules.get("default_tp_pct", 3.0))
            wins = int(row["wins"])
            losses = int(row["losses"])
            net_pnl = float(row["net_pnl"])
            pnl_color = "accent-green" if net_pnl > 0 else ("accent-red" if net_pnl < 0 else "accent-muted")

            card_html = f"""
            <div class="strategy-card">
                <div class="strategy-header">
                    <div class="strategy-name">{html.escape(str(row['name']))}</div>
                    <span class="badge {_badge_class(raw_status)}">{status_label}</span>
                </div>
                <div class="strategy-line">🎯 <b>เหมาะกับตลาด:</b> {regime_label}</div>
                <div class="strategy-line">📏 <b>กติกา:</b> ลงไม้ละไม่เกิน {max_pos_pct:.0f}% | ตัดขาดทุนที่ -{sl_pct:.1f}% | ขายทำกำไรที่ +{tp_pct:.1f}%</div>
                <div class="strategy-line">📊 <b>ผลงาน:</b> ชนะ {wins} / แพ้ {losses} | กำไรสุทธิ <span class="{pnl_color}"><b>{net_pnl:+,.2f} บาท</b></span></div>
            </div>
            """
            with cols[idx % 2]:
                st.markdown(card_html, unsafe_allow_html=True)

    # 5. AI Trade Journal
    st.markdown(f'<div class="section-title">📖 บันทึกความคิด AI (Trade Journal) · <span style="font-size:0.85rem;color:#94A3B8;font-weight:400;">{filter_note}</span></div>', unsafe_allow_html=True)
    if display_journal_df.empty:
        st.info("ไม่มีบันทึกความคิดของ AI ในวันที่เลือก — ลองเปิดดู 'แสดงทั้งหมด' ที่แถบซ้ายได้ครับ")
    else:
        for _, entry in display_journal_df.iterrows():
            action_str = str(entry["action"])
            if "BUY" in action_str:
                cls_name = "journal-buy"
            elif "SELL" in action_str:
                cls_name = "journal-sell"
            elif "TP" in action_str:
                cls_name = "journal-tp"
            elif "SL" in action_str:
                cls_name = "journal-sl"
            else:
                cls_name = "journal-hold"

            when_th = _to_thai_time(entry.get("created_at") or entry.get("timestamp"))
            mood = html.escape(str(entry.get("market_mood") or "-")).replace("\r\n", "<br>").replace("\n", "<br>")
            tech = html.escape(str(entry.get("technique_used") or "-")).replace("\r\n", "<br>").replace("\n", "<br>")
            reason = html.escape(str(entry.get("reasoning_human") or "-")).replace("\r\n", "<br>").replace("\n", "<br>")
            skip_reason_raw = entry.get("skip_reason")
            skip_html = ""
            if skip_reason_raw is not None and pd.notna(skip_reason_raw) and str(skip_reason_raw).strip():
                safe_skip = html.escape(str(skip_reason_raw)).replace("\r\n", "<br>").replace("\n", "<br>")
                skip_html = (
                    f'<div class="journal-meta" style="color:#FBBF24;">'
                    f'⏭️ <b>เหตุผลที่ข้าม/ไม่เทรด:</b> {safe_skip}</div>'
                )
            pnl_val = entry.get("pnl_thb")
            pnl_html = ""
            if pd.notna(pnl_val):
                pnl_num = float(pnl_val)
                pnl_color = "accent-green" if pnl_num >= 0 else "accent-red"
                pnl_html = f' · <span class="{pnl_color}"><b>{pnl_num:+,.2f} บาท</b></span>'

            journal_html = (
                f'<div class="journal-card {cls_name}">'
                f'<div class="journal-header">'
                f'<div class="journal-action">{html.escape(action_str)}{pnl_html}</div>'
                f'<div class="journal-time">🕒 {when_th}</div>'
                f'</div>'
                f'<div class="journal-meta">🎭 <b>อารมณ์ตลาด:</b> {mood} &nbsp;|&nbsp; 🛠️ <b>เทคนิคที่ใช้:</b> {tech}</div>'
                f'{skip_html}'
                f'<div class="journal-reason">💬 {reason}</div>'
                f'</div>'
            )
            st.markdown(journal_html, unsafe_allow_html=True)

    # 5.5 Weekly Self-Improvement Review
    _render_weekly_review_panel(db_path, database_url, weekly_reviews_df)

    # 5.6 Scheduler Logs
    _render_scheduler_logs_panel(scheduler_logs_df)

    # 6. Failure Lessons
    st.markdown('<div class="section-title">📕 บทเรียนที่ AI จำไว้</div>', unsafe_allow_html=True)
    if display_lessons_df.empty:
        st.markdown(
            '<div class="lesson-box-ok">✅ ยังไม่มีประวัติแพ้ติดกันในช่วงเวลาที่เลือก — AI กำลังเล่นอย่างระมัดระวัง</div>',
            unsafe_allow_html=True,
        )
    else:
        for _, lesson in display_lessons_df.iterrows():
            when_th = _to_thai_time(lesson["created_at"])
            reason = html.escape(str(lesson["reason_failed"]))
            st.markdown(
                f'<div class="lesson-item">⚠️ <b>{when_th}</b> — พลาดเพราะ: {reason}</div>',
                unsafe_allow_html=True,
            )


DATABASE_URL = _get_database_url()

with st.sidebar:
    st.header("🎛️ สวิตช์ควบคุมบอท")
    current_mode, last_updated_th = _get_runner_status(DB_PATH, DATABASE_URL)
    runner_options = {
        "local": "🖥️ รันบนเครื่อง (Local)",
        "server": "☁️ รันบน Server (GitHub Actions)",
    }
    selected_label = st.radio(
        "เลือกเครื่องที่อนุญาตให้เทรด (กันชนกัน):",
        options=list(runner_options.values()),
        index=0 if current_mode == "local" else 1,
    )
    selected_mode = "local" if selected_label == runner_options["local"] else "server"
    if selected_mode != current_mode:
        try:
            _set_runner_status(selected_mode, DB_PATH, DATABASE_URL)
            st.success(f"สลับเป็น {selected_label} แล้ว!")
            st.rerun()
        except Exception as exc:
            st.error(f"อัปเดตสถานะไม่สำเร็จ: {exc}")

    st.caption(f"สถานะปัจจุบัน: **{runner_options.get(current_mode, current_mode)}**")
    st.caption(f"อัปเดตล่าสุด: {last_updated_th}")
    st.divider()

    st.subheader("📅 ตัวกรองประวัติ (เวลาไทย)")
    show_all_dates = st.checkbox("ดูข้อมูลทั้งหมด (ทุกวัน)", value=False)
    selected_date = st.date_input(
        "เลือกวันที่",
        value=datetime.now(THAI_TZ).date(),
        disabled=show_all_dates,
    )
    st.divider()

    auto_refresh = st.toggle("🔄 รีเฟรชอัตโนมัติทุก 30 วินาที", value=True)
    if st.button("🔃 รีเฟรชข้อมูลตอนนี้", width="stretch"):
        st.rerun()

    with st.expander("⚙️ ตั้งค่าการเชื่อมต่อ (ขั้นสูง)", expanded=False):
        db_input = st.text_input("ที่อยู่ไฟล์ SQLite (กรณีไม่ใช้ Supabase)", value=DB_PATH)
        st.caption("โหมด Supabase" if DATABASE_URL else "โหมด SQLite Read-Only")

_render_tradingview_widget()

if auto_refresh:
    @st.fragment(run_every=30)
    def _live_panel() -> None:
        _render_dashboard(db_input, DATABASE_URL, selected_date=selected_date, show_all_dates=show_all_dates)

    _live_panel()
else:
    _render_dashboard(db_input, DATABASE_URL, selected_date=selected_date, show_all_dates=show_all_dates)
