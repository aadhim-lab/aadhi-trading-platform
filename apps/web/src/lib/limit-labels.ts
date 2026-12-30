/** What each risk limit is called on every screen. */
export const AMOUNTS = {
  max_order_notional: "Largest single order",
  max_position_notional: "Largest position in one instrument",
  max_gross_exposure: "Largest total exposure",
  max_daily_loss: "Largest loss in one day",
} as const;
export const RATIOS = {
  max_drawdown_pct: "Largest fall from the peak (%)",
  max_leverage: "Largest leverage (times equity)",
} as const;
export const OPTIONAL_RATIOS = {
  max_concentration_pct: "Largest share in one instrument (%)",
  price_collar_pct: "Furthest an order price may be from the market (%)",
  max_volatility_ratio: "Price movement against a usual day (times)",
} as const;
export const OPTIONAL_COUNTS = {
  max_orders_per_minute: "Orders per minute",
  max_quote_age_ms: "Oldest price allowed (milliseconds)",
  max_losing_streak: "Losing trades in a row before a pause of 24 hours",
} as const;
export const LABELS = { ...AMOUNTS, ...RATIOS, ...OPTIONAL_RATIOS, ...OPTIONAL_COUNTS };

export const names = <T extends object>(group: T) => Object.keys(group) as Array<keyof T>;
