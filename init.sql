-- Self-Improving Multi-Agent Trading System Schema (PostgreSQL)

CREATE TABLE IF NOT EXISTS agents (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    generation INT NOT NULL DEFAULT 0,
    parent_id INT REFERENCES agents(id) ON DELETE SET NULL,
    balance_thb NUMERIC(14, 2) NOT NULL DEFAULT 1000.00,
    status VARCHAR(32) NOT NULL DEFAULT 'ACTIVE',
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS strategies (
    id SERIAL PRIMARY KEY,
    name VARCHAR(150) NOT NULL,
    market_regime VARCHAR(32) NOT NULL CHECK (
        market_regime IN ('UPTREND', 'DOWNTREND', 'SIDEWAYS', 'HIGH_VOLATILITY')
    ),
    json_rules JSONB NOT NULL DEFAULT '{}'::jsonb,
    wins INT NOT NULL DEFAULT 0,
    losses INT NOT NULL DEFAULT 0,
    consecutive_losses INT NOT NULL DEFAULT 0,
    net_pnl NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
    status VARCHAR(32) NOT NULL DEFAULT 'TESTING' CHECK (
        status IN ('TESTING', 'VERIFIED_SKILL', 'SUSPENDED', 'ARCHIVED')
    ),
    cooldown_until TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS trades (
    id SERIAL PRIMARY KEY,
    agent_id INT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    strategy_id INT REFERENCES strategies(id) ON DELETE SET NULL,
    symbol VARCHAR(20) NOT NULL DEFAULT 'BTCUSDT',
    side VARCHAR(10) NOT NULL CHECK (side IN ('BUY', 'SELL')),
    entry_price NUMERIC(18, 8) NOT NULL,
    exit_price NUMERIC(18, 8),
    amount_thb NUMERIC(14, 2) NOT NULL,
    fee_thb NUMERIC(14, 4) NOT NULL DEFAULT 0.0000,
    pnl_thb NUMERIC(14, 2),
    stop_loss_pct NUMERIC(6, 3) NOT NULL DEFAULT 2.000,
    take_profit_pct NUMERIC(6, 3) NOT NULL DEFAULT 4.000,
    status VARCHAR(16) NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'CLOSED')),
    opened_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
    closed_at TIMESTAMP WITH TIME ZONE
);

CREATE TABLE IF NOT EXISTS failure_lessons (
    id SERIAL PRIMARY KEY,
    strategy_id INT REFERENCES strategies(id) ON DELETE CASCADE,
    market_context JSONB NOT NULL DEFAULT '{}'::jsonb,
    news_snapshot TEXT NOT NULL DEFAULT '',
    reason_failed TEXT NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS decision_logs (
    id SERIAL PRIMARY KEY,
    timestamp TEXT NOT NULL,
    action VARCHAR(64) NOT NULL,
    market_mood TEXT NOT NULL DEFAULT '',
    technique_used TEXT NOT NULL DEFAULT '',
    reasoning_human TEXT NOT NULL DEFAULT '',
    pnl_thb NUMERIC(14, 2),
    skip_reason TEXT,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS bot_settings (
    key VARCHAR(64) PRIMARY KEY,
    value TEXT NOT NULL,
    next_run_interval_hours NUMERIC NOT NULL DEFAULT 4,
    next_run_at TIMESTAMP WITH TIME ZONE,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS manual_action_logs (
    id SERIAL PRIMARY KEY,
    action_type TEXT NOT NULL CHECK (
        action_type IN ('CHANGE_SCHEDULE', 'MANUAL_BUY', 'MANUAL_SELL', 'SET_STOP_LOSS', 'CLOSE_STOP_LOSS')
    ),
    symbol TEXT,
    price NUMERIC(18, 8),
    amount_thb NUMERIC(14, 2),
    stop_loss_price NUMERIC(18, 8),
    old_interval_hours NUMERIC(8, 2),
    new_interval_hours NUMERIC(8, 2),
    reason TEXT,
    reason_status TEXT NOT NULL DEFAULT 'PENDING' CHECK (reason_status IN ('PENDING', 'COMPLETED')),
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS weekly_reviews (
    id SERIAL PRIMARY KEY,
    week_start TIMESTAMP WITH TIME ZONE NOT NULL,
    week_end TIMESTAMP WITH TIME ZONE NOT NULL,
    summary_text TEXT NOT NULL,
    balance_findings TEXT NOT NULL DEFAULT '',
    total_manual_actions INT NOT NULL DEFAULT 0,
    excluded_test_count INT NOT NULL DEFAULT 0,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS scheduler_logs (
    id SERIAL PRIMARY KEY,
    job_name TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    finished_at TIMESTAMP WITH TIME ZONE,
    message TEXT,
    error_detail TEXT
);

INSERT INTO bot_settings (key, value, next_run_interval_hours)
VALUES ('active_runner', 'server', 4)
ON CONFLICT (key) DO NOTHING;

CREATE INDEX IF NOT EXISTS idx_trades_status ON trades(status);
CREATE INDEX IF NOT EXISTS idx_trades_opened_at ON trades(opened_at);
CREATE INDEX IF NOT EXISTS idx_strategies_status ON strategies(status);
CREATE INDEX IF NOT EXISTS idx_failure_lessons_strategy ON failure_lessons(strategy_id);

-- Initial Gen-0 Agent (1,000.00 THB)
INSERT INTO agents (id, name, generation, parent_id, balance_thb, status)
VALUES (1, 'Gen-0 Survivor', 0, NULL, 1000.00, 'ACTIVE')
ON CONFLICT (id) DO NOTHING;

SELECT setval('agents_id_seq', COALESCE((SELECT MAX(id) FROM agents), 1));

-- Initial Baseline Strategy
INSERT INTO strategies (id, name, market_regime, json_rules, status)
VALUES (
    1,
    'Gen-0 Conservative Momentum',
    'SIDEWAYS',
    '{"max_position_pct": 0.25, "default_sl_pct": 1.5, "default_tp_pct": 3.0, "prefer_hold_on_uncertainty": true}'::jsonb,
    'TESTING'
)
ON CONFLICT (id) DO NOTHING;

SELECT setval('strategies_id_seq', COALESCE((SELECT MAX(id) FROM strategies), 1));
