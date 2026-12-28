-- An account whose futures and options need more margin than its free cash (ADR 0078).
ALTER TABLE limit_breaches DROP CONSTRAINT limit_breaches_limit_name_check;
ALTER TABLE limit_breaches ADD CONSTRAINT limit_breaches_limit_name_check
  CHECK (limit_name IN ('MAX_DAILY_LOSS', 'MAX_DRAWDOWN_PCT', 'MAX_LOSING_STREAK', 'MARGIN_SHORT'));
