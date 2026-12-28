from __future__ import annotations

from datetime import datetime, timedelta, timezone

from src.agent_brain import AgentBrain, APIRateLimitGuard, BANGKOK_TZ, StrategyReview
from src.market_fetcher import MarketAndNewsFetcher, compute_atr, compute_ema, compute_rsi
from src.models import MarketSnapshot, NewsItem, TradeDecision
from src.notifier import LineNotifier, send_alert
from src.risk_engine import RiskEngine
from src.risk_manager import calculate_stop_loss, check_risk_limits
from src.scheduler import TradingOrchestrator
from src.storage import QdrantSkillStore, SQLiteStorage


def _make_snapshot(price: float = 95000.0, change_pct: float = 2.0, vol_pct: float = 2.5) -> MarketSnapshot:
    return MarketSnapshot(
        symbol="BTCUSDT",
        price_usdt=price,
        price_change_24h_pct=change_pct,
        high_24h=price * 1.02,
        low_24h=price * 0.98,
        volume_24h=2000.0,
        volatility_pct=vol_pct,
        fetched_at=datetime.now(timezone.utc),
        is_mock=True,
        news=[NewsItem(title="BTC holds steady", source="MockRSS", published="now")],
    )


def test_fee_and_tp_sl_and_verified_skill_promotion(tmp_path):
    db_file = str(tmp_path / "test.db")
    storage = SQLiteStorage(db_path=db_file, initial_capital_thb=1000.0)
    skill_store = QdrantSkillStore(host="localhost", port=6333, collection="test", dry_run=True)
    brain = AgentBrain(api_key="", dry_run=True)
    engine = RiskEngine(storage=storage, skill_store=skill_store, initial_capital_thb=1000.0, brain=brain)

    strategy = storage.get_strategy(1)
    assert strategy is not None

    for _ in range(4):
        snap = _make_snapshot(price=100000.0)
        decision = TradeDecision(
            action="BUY",
            amount_thb=200.0,
            stop_loss_pct=1.5,
            take_profit_pct=3.0,
            market_regime="UPTREND",
            reason="Test win",
            is_mock=True,
        )
        res = engine.execute_decision(decision, snap, strategy)
        assert res.executed is True
        assert res.trade is not None
        assert res.trade.fee_thb == round(res.trade.amount_thb * 0.001, 4)

        closed = engine.check_open_trades_tp_sl(current_price=103500.0)
        assert len(closed) == 1
        assert closed[0].pnl_thb is not None and closed[0].pnl_thb > 0
        strategy = storage.get_strategy(1)

    assert strategy is not None
    assert strategy.wins == 4
    assert strategy.status == "VERIFIED_SKILL"
    assert len(skill_store.search_skills("UPTREND")) == 1


def test_two_consecutive_losses_trigger_ai_strategy_review_adjust_and_suspend(tmp_path):
    db_file = str(tmp_path / "test_review.db")
    storage = SQLiteStorage(db_path=db_file, initial_capital_thb=1000.0)
    skill_store = QdrantSkillStore(host="localhost", port=6333, collection="test", dry_run=True)
    brain = AgentBrain(api_key="", dry_run=True)

    # Case 1: AI decides ADJUST
    brain.review_strategy_health = lambda s, reasons: StrategyReview(  # type: ignore[method-assign]
        decision="ADJUST",
        new_rules={"max_position_pct": 0.12, "default_sl_pct": 1.0, "default_tp_pct": 2.5},
        reason="ลดขนาดไม้และกระชับ SL",
    )
    engine = RiskEngine(storage=storage, skill_store=skill_store, initial_capital_thb=1000.0, brain=brain)

    for _ in range(2):
        strategy = storage.get_strategy(1)
        res = engine.execute_decision(
            TradeDecision("BUY", 100.0, 2.0, 4.0, "SIDEWAYS", "Test loss", True),
            _make_snapshot(100000.0),
            strategy,
        )
        assert res.executed is True
        engine.check_open_trades_tp_sl(current_price=97500.0, news_snapshot="Bearish headline")

    strategy = storage.get_strategy(1)
    assert strategy is not None
    assert strategy.status == "TESTING"  # Not hardcoded SUSPENDED!
    assert strategy.consecutive_losses == 0
    assert strategy.json_rules["max_position_pct"] == 0.12
    assert len(storage.get_recent_failure_reasons()) == 1

    # Case 2: AI decides SUSPEND
    brain.review_strategy_health = lambda s, reasons: StrategyReview(  # type: ignore[method-assign]
        decision="SUSPEND",
        cooldown_hours=3,
        reason="พักกลยุทธ์ 3 ชม.",
    )
    for _ in range(2):
        strategy = storage.get_strategy(1)
        engine.execute_decision(
            TradeDecision("BUY", 100.0, 2.0, 4.0, "SIDEWAYS", "Test loss 2", True),
            _make_snapshot(100000.0),
            strategy,
        )
        engine.check_open_trades_tp_sl(current_price=97500.0)

    strategy = storage.get_strategy(1)
    assert strategy is not None
    assert strategy.status == "SUSPENDED"
    assert strategy.cooldown_until is not None

    blocked = engine.execute_decision(
        TradeDecision("BUY", 100.0, 1.5, 3.0, "SIDEWAYS", "Retry", True),
        _make_snapshot(100000.0),
        strategy,
    )
    assert blocked.executed is False
    assert "Cooldown active" in blocked.message


def test_monthly_max_drawdown_halts_trading(tmp_path):
    db_file = str(tmp_path / "test_dd.db")
    storage = SQLiteStorage(db_path=db_file, initial_capital_thb=1000.0)
    skill_store = QdrantSkillStore(host="localhost", port=6333, collection="test", dry_run=True)
    engine = RiskEngine(storage=storage, skill_store=skill_store, initial_capital_thb=1000.0)

    t = storage.create_trade(1, 1, "BTCUSDT", "BUY", 100000.0, 200.0, 0.2, 2.0, 4.0)
    storage.close_trade(t.id, exit_price=45000.0, fee_thb=0.1, pnl_thb=-110.0)

    breached, dd_pct = engine.is_monthly_drawdown_breached()
    assert breached is True
    assert dd_pct <= -10.0

    res = engine.execute_decision(
        TradeDecision("BUY", 100.0, 1.5, 3.0, "UPTREND", "Should halt", True),
        _make_snapshot(100000.0),
        storage.get_strategy(1),
    )
    assert res.executed is False
    assert "HALTED" in res.message


def test_api_rate_limit_guard_and_news_compression():
    fake_now = [datetime(2026, 12, 27, 23, 0, tzinfo=BANGKOK_TZ)]
    guard = APIRateLimitGuard(
        max_calls_per_day=2,
        min_interval_seconds=300,
        strategy_review_cooldown_seconds=4 * 3600,
        now_fn=lambda: fake_now[0],
    )

    ok, _ = guard.can_call()
    assert ok is True
    guard.record_call(strategy_review_id=1)
    assert guard.quota_label() == "AI Calls Today: 1/2"

    # Within 5-minute cooldown
    ok2, msg2 = guard.can_call()
    assert ok2 is False
    assert "5-min" in msg2

    # Advance 6 minutes: normal call allowed, but strategy #1 review still in 4h cooldown
    fake_now[0] += timedelta(minutes=6)
    ok_strat, msg_strat = guard.can_call(strategy_review_id=1)
    assert ok_strat is False
    assert "reviewed recently" in msg_strat

    ok3, _ = guard.can_call()
    assert ok3 is True
    guard.record_call()
    assert guard.quota_label() == "AI Calls Today: 2/2"

    # Daily quota reached
    fake_now[0] += timedelta(minutes=10)
    ok4, msg4 = guard.can_call()
    assert ok4 is False
    assert "Daily AI quota reached" in msg4

    # Midnight Bangkok reset
    fake_now[0] = datetime(2026, 12, 28, 0, 5, tzinfo=BANGKOK_TZ)
    ok5, _ = guard.can_call()
    assert ok5 is True
    assert guard.quota_label() == "AI Calls Today: 0/2"

    # 429 exponential backoff
    until = guard.record_rate_limit_error()
    assert until > fake_now[0]
    ok6, msg6 = guard.can_call()
    assert ok6 is False
    assert "backoff" in msg6

    # News compression deduplicates and caps items
    snap = MarketSnapshot(
        symbol="BTCUSDT",
        price_usdt=95000.0,
        price_change_24h_pct=1.0,
        high_24h=96000.0,
        low_24h=94000.0,
        volume_24h=1000.0,
        volatility_pct=2.0,
        fetched_at=datetime.now(timezone.utc),
        news=[
            NewsItem("Same headline", "A", "1"),
            NewsItem("Same headline", "B", "2"),
            NewsItem("Second headline", "A", "3"),
        ],
    )
    compressed = AgentBrain.compress_news(snap, max_items=6)
    assert len(compressed) == 2


def test_skip_ai_when_price_move_small_and_no_new_news(tmp_path):
    db_file = str(tmp_path / "test_skip.db")
    storage = SQLiteStorage(db_path=db_file, initial_capital_thb=1000.0)
    skill_store = QdrantSkillStore(host="localhost", port=6333, collection="test", dry_run=True)
    fetcher = MarketAndNewsFetcher("https://testnet.binance.vision/api", "BTCUSDT", dry_run=True)
    fixed_snap = _make_snapshot(price=95000.0)
    fetcher.fetch_snapshot = lambda: fixed_snap  # type: ignore[method-assign]

    brain = AgentBrain(api_key="", dry_run=True)
    engine = RiskEngine(storage=storage, skill_store=skill_store, initial_capital_thb=1000.0, brain=brain)
    notifier = LineNotifier("", "", dry_run=True)

    orch = TradingOrchestrator(
        fetcher, brain, engine, storage, skill_store, notifier, min_price_change_pct_to_call_ai=0.5
    )
    first_msg = orch.analyze_and_trade_job()
    assert "Skipped AI call" not in first_msg

    # Second run with <0.5% move and identical news
    fetcher.fetch_snapshot = lambda: _make_snapshot(price=95100.0)  # type: ignore[method-assign]
    second_msg = orch.analyze_and_trade_job()
    assert "Skipped AI call" in second_msg


def test_full_mock_orchestrator_and_weekly_consolidation(tmp_path):
    db_file = str(tmp_path / "test_orch.db")
    storage = SQLiteStorage(db_path=db_file, initial_capital_thb=1000.0)
    skill_store = QdrantSkillStore(host="localhost", port=6333, collection="test", dry_run=True)
    fetcher = MarketAndNewsFetcher("https://testnet.binance.vision/api", "BTCUSDT", dry_run=True)
    brain = AgentBrain(api_key="", dry_run=True)
    engine = RiskEngine(storage=storage, skill_store=skill_store, initial_capital_thb=1000.0, brain=brain)
    notifier = LineNotifier("", "", dry_run=True)

    orch = TradingOrchestrator(fetcher, brain, engine, storage, skill_store, notifier)
    orch.analyze_and_trade_job()
    orch.check_tp_sl_job()
    report = orch.daily_line_summary_job()
    assert "AI Trading Daily Report" in report

    consolidation_msg = orch.weekly_skill_consolidation_job()
    assert "Weekly Consolidation complete" in consolidation_msg
    old = storage.get_strategy(1)
    assert old is not None and old.status == "ARCHIVED"


def test_technical_indicators_and_slippage_simulation(tmp_path):
    closes = [100.0 + i for i in range(60)]
    highs = [c + 2.0 for c in closes]
    lows = [c - 2.0 for c in closes]

    ema20 = compute_ema(closes, 20)
    ema50 = compute_ema(closes, 50)
    rsi14 = compute_rsi(closes, 14)
    atr14 = compute_atr(highs, lows, closes, 14)

    assert ema20 > ema50  # Uptrend
    assert rsi14 == 100.0  # Pure monotonic increase
    assert atr14 == 4.0  # Constant high-low range of 4.0

    # Verify 0.05% slippage is applied on BUY entry and exit
    db_file = str(tmp_path / "test_slip.db")
    storage = SQLiteStorage(db_path=db_file, initial_capital_thb=1000.0)
    skill_store = QdrantSkillStore(host="localhost", port=6333, collection="test", dry_run=True)
    engine = RiskEngine(storage=storage, skill_store=skill_store, initial_capital_thb=1000.0, slippage_pct=0.05)

    snap = _make_snapshot(price=100000.0)
    res = engine.execute_decision(
        TradeDecision("BUY", 100.0, 2.0, 3.0, "UPTREND", "Slip test", True),
        snap,
        storage.get_strategy(1),
    )
    assert res.executed is True
    assert res.trade is not None
    assert res.trade.entry_price == 100050.0  # +0.05% slippage

    closed = engine.check_open_trades_tp_sl(current_price=104000.0)
    assert len(closed) == 1
    assert closed[0].exit_price == 103948.0  # -0.05% slippage on BUY exit


def test_active_runner_switch_and_decision_logs(tmp_path):
    db_file = str(tmp_path / "test_runner.db")
    storage = SQLiteStorage(db_path=db_file, initial_capital_thb=1000.0)

    assert storage.get_active_runner() == "server"
    storage.set_active_runner("local")
    mode, updated_at = storage.get_active_runner_info()
    assert mode == "local"
    assert updated_at is not None

    storage.add_decision_log(
        action="รอดูจังหวะ (HOLD)",
        market_mood="ตลาดนิ่ง",
        technique_used="EMA 20/50 + RSI",
        reasoning_human="รอดูความชัดเจนก่อนเข้าไม้ครับ",
    )
    rows = storage._conn.execute("SELECT action, market_mood FROM decision_logs").fetchall()
    assert len(rows) == 1
    assert rows[0]["action"] == "รอดูจังหวะ (HOLD)"


def test_risk_manager_kill_switch_and_cleanup_and_alerts(tmp_path, monkeypatch):
    # 1. Stop loss calculation & risk limits
    assert calculate_stop_loss(100000.0, "BUY", 2.0) == 98000.0
    assert calculate_stop_loss(100000.0, "SELL", 2.0) == 102000.0

    ok, capped, _ = check_risk_limits(balance_thb=1000.0, daily_pnl_thb=0.0, requested_amount_thb=250.0, initial_capital_thb=1000.0)
    assert ok is True
    assert capped == 100.0  # Capped at 10% of portfolio

    halted, amt, reason = check_risk_limits(balance_thb=960.0, daily_pnl_thb=-35.0, requested_amount_thb=100.0, initial_capital_thb=1000.0)
    assert halted is False
    assert amt == 0.0
    assert "KILL SWITCH" in reason

    # 2. DB Auto-cleanup removes only HOLD logs older than 60 days
    db_file = str(tmp_path / "test_cleanup.db")
    storage = SQLiteStorage(db_path=db_file, initial_capital_thb=1000.0)
    old_date = (datetime.now(timezone.utc) - timedelta(days=75)).isoformat()
    recent_date = datetime.now(timezone.utc).isoformat()

    storage._conn.execute(
        "INSERT INTO decision_logs (timestamp, action, market_mood, technique_used, reasoning_human, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        ("old", "รอดูจังหวะ (HOLD)", "นิ่ง", "EMA", "old hold", old_date),
    )
    storage._conn.execute(
        "INSERT INTO decision_logs (timestamp, action, market_mood, technique_used, reasoning_human, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        ("old_buy", "เปิดไม้ซื้อ (BUY)", "ขึ้น", "EMA", "old buy", old_date),
    )
    storage._conn.execute(
        "INSERT INTO decision_logs (timestamp, action, market_mood, technique_used, reasoning_human, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        ("new", "รอดูจังหวะ (HOLD)", "นิ่ง", "EMA", "new hold", recent_date),
    )
    storage._conn.commit()

    deleted = storage.cleanup_old_hold_logs(days=60)
    assert deleted == 1
    remaining = [r["action"] for r in storage._conn.execute("SELECT action FROM decision_logs").fetchall()]
    assert "เปิดไม้ซื้อ (BUY)" in remaining
    assert len(remaining) == 2

    # 3. send_alert in dry_run mode
    monkeypatch.setenv("DRY_RUN", "true")
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    assert send_alert("Test alert", level="INFO") is True


def test_skip_reason_custom_schedule_manual_actions_and_weekly_review(tmp_path):
    from weekly_review import filter_manual_actions, run_weekly_review

    db_file = str(tmp_path / "test_new_features.db")
    storage = SQLiteStorage(db_path=db_file, initial_capital_thb=1000.0)
    skill_store = QdrantSkillStore(host="localhost", port=6333, collection="test", dry_run=True)
    fetcher = MarketAndNewsFetcher("https://testnet.binance.vision/api", "BTCUSDT", dry_run=True)
    fixed_snap = _make_snapshot(price=95000.0)
    fetcher.fetch_snapshot = lambda: fixed_snap  # type: ignore[method-assign]
    brain = AgentBrain(api_key="", dry_run=True)
    engine = RiskEngine(storage=storage, skill_store=skill_store, initial_capital_thb=1000.0, brain=brain)
    notifier = LineNotifier("", "", dry_run=True)
    orch = TradingOrchestrator(fetcher, brain, engine, storage, skill_store, notifier, min_price_change_pct_to_call_ai=0.5)

    # 1. Custom schedule gate skips when next_run_at is in the future and logs skip_reason
    future_dt = datetime.now(timezone.utc) + timedelta(hours=2)
    storage.set_schedule_settings(interval_hours=2.0, next_run_at=future_dt)
    msg_sched = orch.analyze_and_trade_job()
    assert "Skipped AI call" in msg_sched
    logs = storage._conn.execute("SELECT action, skip_reason FROM decision_logs ORDER BY id DESC").fetchall()
    assert logs[0]["skip_reason"] is not None and "ยังไม่ถึงเวลา" in logs[0]["skip_reason"]

    # 2. Allow run now -> then small price move logs skip_reason with %
    storage.set_schedule_settings(interval_hours=4.0, next_run_at=datetime.now(timezone.utc) - timedelta(minutes=1))
    orch.analyze_and_trade_job()
    storage.set_schedule_settings(interval_hours=4.0, next_run_at=datetime.now(timezone.utc) - timedelta(minutes=1))
    fetcher.fetch_snapshot = lambda: _make_snapshot(price=95100.0)  # type: ignore[method-assign]
    orch.analyze_and_trade_job()
    latest_log = storage._conn.execute("SELECT skip_reason FROM decision_logs ORDER BY id DESC LIMIT 1").fetchone()
    assert latest_log["skip_reason"] is not None and "MIN_PRICE_CHANGE_PCT_TO_CALL_AI" in latest_log["skip_reason"]

    # 3. Post-action manual trade / SL reason flow
    pending_id = storage.add_manual_action_log(
        action_type="MANUAL_BUY",
        symbol="BTCUSDT",
        price=95100.0,
        amount_thb=100.0,
        stop_loss_price=93000.0,
        reason=None,
        reason_status="PENDING",
    )
    pending_rows = storage.get_pending_manual_actions()
    assert len(pending_rows) == 1
    assert pending_rows[0]["id"] == pending_id

    storage.update_manual_action_reason(pending_id, "แนวรับแข็งแกร่งและมีแรงซื้อกลับ")
    assert storage.get_pending_manual_actions() == []

    # 4. Weekly review excludes 'test' / 'ทดสอบ' and skips NULL reasons
    storage.add_manual_action_log(action_type="SET_STOP_LOSS", price=95000.0, stop_loss_price=94000.0, reason="Test SL button", reason_status="COMPLETED")
    storage.add_manual_action_log(action_type="CHANGE_SCHEDULE", old_interval_hours=4.0, new_interval_hours=1.0, reason="ทดสอบระบบเปลี่ยนเวลา", reason_status="COMPLETED")
    storage.add_manual_action_log(action_type="MANUAL_SELL", price=95500.0, amount_thb=50.0, reason=None, reason_status="PENDING")

    all_actions = storage.get_manual_actions_since(datetime.now(timezone.utc) - timedelta(days=7))
    filtered = filter_manual_actions(all_actions)
    assert filtered["excluded_test_count"] == 2
    assert filtered["pending_reason_count"] == 1
    assert filtered["total_manual_actions"] == 1

    review = run_weekly_review(storage=storage, dry_run=True)
    assert review["excluded_test_count"] == 2
    assert review["total_manual_actions"] == 1
    saved_reviews = storage.get_weekly_reviews(limit=5)
    assert len(saved_reviews) == 1
    assert saved_reviews[0]["excluded_test_count"] == 2


def test_pandas_utc_datetime64_handling():
    import pandas as pd

    df = pd.DataFrame({
        "closed_at": pd.to_datetime(["2026-12-28T08:00:00Z", None], utc=True),
        "pnl_thb": [15.5, 0.0],
    })
    closed_dt = pd.to_datetime(df["closed_at"], errors="coerce", utc=True)
    monthly = df[(closed_dt.dt.year == 2026) & (closed_dt.dt.month == 12)]
    assert len(monthly) == 1
    assert float(monthly["pnl_thb"].sum()) == 15.5


def test_scheduler_logs_and_cron_api(tmp_path, monkeypatch):
    from api.cron.run_bot import execute_cron_request

    db_file = str(tmp_path / "test_cron.db")
    monkeypatch.setenv("USE_SQLITE", "true")
    monkeypatch.setenv("SQLITE_PATH", db_file)
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("DRY_RUN", "true")
    monkeypatch.setenv("CRON_SECRET", "super-secret-test-token")

    # 1. Unauthorized without valid Bearer token
    code, body = execute_cron_request(headers={"Authorization": "Bearer wrong"}, force_mock=True, force_sqlite=True)
    assert code == 401
    assert body["status"] == "ERROR"

    # 2. Skipped when active_runner != 'server'
    storage = SQLiteStorage(db_path=db_file, initial_capital_thb=1000.0)
    storage.set_active_runner("local")
    code, body = execute_cron_request(
        headers={"Authorization": "Bearer super-secret-test-token"},
        force_mock=True,
        force_sqlite=True,
    )
    assert code == 200
    assert body["status"] == "SKIPPED"
    logs = storage.get_scheduler_logs(limit=5)
    assert len(logs) == 1
    assert logs[0]["status"] == "SKIPPED"

    # 3. Skipped when next_run_at is in the future
    storage.set_active_runner("server")
    storage.set_schedule_settings(4.0, datetime.now(timezone.utc) + timedelta(hours=2))
    code, body = execute_cron_request(
        headers={"Authorization": "Bearer super-secret-test-token"},
        force_mock=True,
        force_sqlite=True,
    )
    assert code == 200
    assert body["status"] == "SKIPPED"

    # 4. Success when ready to run
    storage.set_schedule_settings(4.0, datetime.now(timezone.utc) - timedelta(minutes=5))
    code, body = execute_cron_request(
        headers={"Authorization": "Bearer super-secret-test-token"},
        force_mock=True,
        force_sqlite=True,
    )
    assert code == 200
    assert body["status"] in ("SUCCESS", "SKIPPED")
    logs = storage.get_scheduler_logs(limit=5)
    assert len(logs) == 3
    assert logs[0]["finished_at"] is not None
