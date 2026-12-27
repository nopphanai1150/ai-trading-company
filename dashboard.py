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
THAI_TZ = timezone(timedelta(hours=7))


def _get_database_url() -> str:
    env_url = os.getenv("DATABASE_URL", "").strip()
    if env_url:
        return env_url
    try:
        return str(st.secrets.get("DATABASE_URL", "")).strip()
    except Exception:
        return ""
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
    if val is None or (isinstance(val, float) and pd.isna(val)) or str(val).strip() == "":
        return "-"
    try:
        dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt_th = dt.astimezone(THAI_TZ)
        return f"{dt_th.day} {THAI_MONTHS[dt_th.month]} {dt_th.strftime('%H:%M')} น."
    except Exception:
        return str(val)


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
        return {"agents": agents, "strategies": strategies, "trades": trades, "lessons": lessons, "journal": journal}

    with _connect_readonly(db_path) as conn:
        agents = pd.read_sql_query("SELECT * FROM agents ORDER BY id ASC", conn)
        strategies = pd.read_sql_query("SELECT * FROM strategies ORDER BY id DESC", conn)
        trades = pd.read_sql_query("SELECT * FROM trades ORDER BY id DESC", conn)
        lessons = pd.read_sql_query("SELECT * FROM failure_lessons ORDER BY id DESC", conn)
        try:
            journal = pd.read_sql_query("SELECT * FROM decision_logs ORDER BY id DESC LIMIT 30", conn)
        except Exception:
            journal = pd.DataFrame()
    return {"agents": agents, "strategies": strategies, "trades": trades, "lessons": lessons, "journal": journal}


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
        ordered = closed_df.sort_values(by="closed_at", ascending=True)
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


def _badge_class(status: str) -> str:
    return {
        "VERIFIED_SKILL": "badge-verified",
        "TESTING": "badge-testing",
        "SUSPENDED": "badge-suspended",
        "ARCHIVED": "badge-archived",
    }.get(status, "badge-testing")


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
    month_prefix = f"{now_utc.year:04d}-{now_utc.month:02d}-"
    closed_df = trades_df[trades_df["status"] == "CLOSED"] if not trades_df.empty else pd.DataFrame()
    open_df = trades_df[trades_df["status"] == "OPEN"] if not trades_df.empty else pd.DataFrame()

    if not closed_df.empty and "closed_at" in closed_df.columns:
        monthly_closed = closed_df[closed_df["closed_at"].fillna("").astype(str).str.startswith(month_prefix)]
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
            mood = html.escape(str(entry.get("market_mood") or "-"))
            tech = html.escape(str(entry.get("technique_used") or "-"))
            reason = html.escape(str(entry.get("reasoning_human") or "-"))
            pnl_val = entry.get("pnl_thb")
            pnl_html = ""
            if pd.notna(pnl_val):
                pnl_num = float(pnl_val)
                pnl_color = "accent-green" if pnl_num >= 0 else "accent-red"
                pnl_html = f' · <span class="{pnl_color}"><b>{pnl_num:+,.2f} บาท</b></span>'

            st.markdown(
                f"""
                <div class="journal-card {cls_name}">
                    <div class="journal-header">
                        <div class="journal-action">{html.escape(action_str)}{pnl_html}</div>
                        <div class="journal-time">🕒 {when_th}</div>
                    </div>
                    <div class="journal-meta">🎭 <b>อารมณ์ตลาด:</b> {mood} &nbsp;|&nbsp; 🛠️ <b>เทคนิคที่ใช้:</b> {tech}</div>
                    <div class="journal-reason">💬 {reason}</div>
                </div>
                """,
                unsafe_allow_html=True,
            )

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
