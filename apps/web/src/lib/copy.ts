import type { Schemas } from "@aadhi/contracts";
import { formatDateTime } from "./format";

/**
 * Words shared with the Android and iPhone apps. Change a word here and tell the mobile
 * thread, so the three clients keep saying the same thing.
 */
export const copy = {
  checkRecord: "Check a signed record",
  signIn: "Sign in",
  signOut: "Sign out",
  home: "Home",
  markets: "Markets",
  trade: "Trade",
  portfolio: "Portfolio",
  strategies: "Strategies",
  opportunities: "Opportunities",
  signalSources: "Signals from outside",
  bots: "Bots",
  guidedStart: "Guided start",
  nextSteps: "What to do next",
  userGuide: "User guide",
  alerts: "Alerts",
  compare: "Compare charts",
  eligibility: "What may be traded",
  assistant: "Assistant",
  watchlists: "Watchlists and price alerts",
  reports: "Reports",
  importTrades: "Import trades",
  costs: "Costs",
  checkup: "Trade check-up",
  more: "More",
  accounts: "Accounts",
  risk: "Risk",
  decision: "Decision record",
  audit: "Audit trail",
  people: "People",
  settings: "Settings",
  paperOnly: "Paper trading only",
  liveOff: "Live trading is off",
  notAvailableYet: "Not available yet",
  notInRole: "Not part of your role",
  emergencyStop: "Emergency stop",
} as const;

export const ACCOUNT_KIND: Record<Schemas["AccountKind"], string> = {
  PAPER: "Paper account",
  IMPORTED: "Imported account",
};

export const MODE: Record<Schemas["ExecutionMode"], string> = {
  RESEARCH: "Research",
  PAPER: "Paper",
  ASSISTED: "Assisted",
  AUTONOMOUS: "Autonomous",
};

export const ROLE: Record<Schemas["Role"], string> = {
  RETAIL_TRADER: "Trader",
  RESEARCHER: "Researcher",
  PORTFOLIO_MANAGER: "Portfolio manager",
  TRADER_OPERATOR: "Trading operator",
  RISK_OFFICER: "Risk officer",
  COMPLIANCE_OFFICER: "Compliance officer",
  TENANT_ADMIN: "Workspace admin",
  PLATFORM_SUPPORT: "Platform support",
  STRATEGY_PUBLISHER: "Strategy publisher",
};

export const ORDER_STATE: Record<Schemas["OrderState"], string> = {
  CREATED: "Created",
  RISK_REJECTED: "Rejected by risk",
  APPROVED: "Approved",
  SUBMITTING: "Submitting",
  ACKNOWLEDGED: "Acknowledged",
  WORKING: "Working",
  PARTIALLY_FILLED: "Partly filled",
  FILLED: "Filled",
  CANCEL_PENDING: "Cancel pending",
  REPLACE_PENDING: "Change pending",
  CANCELED: "Cancelled",
  REJECTED: "Rejected",
  EXPIRED: "Expired",
  UNKNOWN: "Unknown, being reconciled",
};

/** Orders that can still fill, or whose outcome is not yet known. */
export const OPEN_ORDER_STATES: ReadonlySet<Schemas["OrderState"]> = new Set([
  "CREATED",
  "APPROVED",
  "SUBMITTING",
  "ACKNOWLEDGED",
  "WORKING",
  "PARTIALLY_FILLED",
  "CANCEL_PENDING",
  "REPLACE_PENDING",
  "UNKNOWN",
]);

export const BOT_STATE: Record<Schemas["BotState"], string> = {
  STOPPED: "Stopped",
  STARTING: "Starting",
  RUNNING: "Running",
  PAUSED: "Paused",
  HALTED: "Halted",
  ERROR: "Error",
};

export const HALT_SCOPE: Record<Schemas["HaltScope"], string> = {
  PLATFORM: "Whole platform",
  TENANT: "Whole workspace",
  ACCOUNT: "One account",
  STRATEGY: "One strategy",
  BOT: "One bot",
};

export const RECONCILIATION: Record<Schemas["Portfolio"]["reconciliation_status"], string> = {
  RECONCILED: "Matches the newest statement",
  PENDING: "Comparison pending",
  EXCEPTION: "Does not match a statement or a fill",
  NOT_APPLICABLE: "Not compared with a statement yet",
};

const PROBLEM: Partial<Record<Schemas["ErrorCode"], string>> = {
  UNAUTHENTICATED: "Your session has ended. Sign in again.",
  MFA_REQUIRED: "This needs your second sign-in step.",
  FORBIDDEN: "Your role does not allow this.",
  NOT_FOUND: "This no longer exists.",
  RATE_LIMITED: "Too many requests. Wait a moment and try again.",
  LIVE_TRADING_DISABLED: "Live trading is off. Everything here is simulated.",
  NOT_ENTITLED: "Your plan does not include this.",
  HALTED: "Trading is halted for this scope.",
  STALE_DATA: "Market data is out of date, so this was refused.",
  DEPENDENCY_UNAVAILABLE: "This part of the platform is not responding.",
  INTERNAL: "Something went wrong on our side.",
};

/** A sentence for a problem code. Falls back to the server's own detail. */
export function problemText(code: Schemas["ErrorCode"], detail?: string): string {
  return PROBLEM[code] ?? detail ?? "The request could not be completed.";
}

/** Reason codes read as words: DAILY_LOSS_LIMIT becomes "Daily loss limit". */
export function humanize(code: string): string {
  if (code === "OK") return "OK";
  const text = code.replaceAll(/[._]/g, " ").toLowerCase();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export const ASSET_CLASS: Record<Schemas["AssetClass"], string> = {
  EQUITY: "Share",
  ETF: "ETF",
  FUTURE: "Future",
  OPTION: "Option",
  COMMODITY: "Commodity",
  FOREX: "Currency pair",
  CRYPTO_SPOT: "Crypto",
  CRYPTO_DERIVATIVE: "Crypto derivative",
  BOND: "Bond",
  FUND: "Fund",
};

export const DATA_SOURCE: Record<Schemas["DataSource"], string> = {
  SYNTHETIC: "Simulated prices",
  USER_HISTORY: "From your files",
  EXCHANGE_PUBLIC_INTERNAL: "Exchange, internal use",
  LICENSED: "Licensed feed",
};

export const SOURCE_CONFIDENCE: Record<Schemas["SourceConfidence"], string> = {
  SYNTHETIC: "Simulated",
  USER_IMPORTED: "From your files, not checked with the broker",
  SOURCE_ATTESTED: "Stated by the source",
  VENUE_REPORTED: "Reported by the venue",
  RECONCILED: "Reconciled",
};

export const IMPORT_STATUS: Record<Schemas["ImportStatus"], string> = {
  RECEIVED: "Received",
  PARSED: "Ready to add",
  NEEDS_MAPPING: "Some rows not recognised",
  CONFIRMED: "Being added",
  APPLIED: "Added",
  REJECTED: "Rejected",
};

export const IMPORT_ISSUE: Record<Schemas["ImportIssue"]["kind"], string> = {
  UNMAPPED_INSTRUMENT: "Instrument not recognised",
  INVALID_VALUE: "Value not valid",
  MISSING_FIELD: "Value missing",
  AMBIGUOUS_TIMESTAMP: "Time not clear",
};

export const ENTRY_SOURCE: Record<Schemas["EntrySourceType"], string> = {
  FILL: "Fill",
  IMPORTED_TRADE: "Imported trade",
  FEE: "Fee",
  TAX: "Tax",
  DEPOSIT: "Deposit",
  WITHDRAWAL: "Withdrawal",
  ADJUSTMENT: "Adjustment",
  CORRECTION: "Correction",
};

export const MANDATE_STATUS: Record<Schemas["Mandate"]["status"], string> = {
  PROPOSED: "Waiting for approval",
  APPROVED: "Approved",
  REVOKED: "Withdrawn",
  EXPIRED: "Expired",
};

/** Where a charge comes from. An estimate is never shown without this beside it. */
export const COST_SOURCE: Record<Schemas["CostSource"], string> = {
  RECORDED: "Recorded with the fill",
  SCHEDULE_ESTIMATE: "Estimate, not confirmed",
  NONE: "Not known",
};

export const CHECKUP_GROUP: Record<Schemas["CheckupGroupKind"], string> = {
  SAME_DAY: "The same day",
  UP_TO_7_DAYS: "1 to 7 days",
  UP_TO_30_DAYS: "8 to 30 days",
  OVER_30_DAYS: "More than 30 days",
  OPENED_SOON_AFTER_LOSS: "Opened within an hour after a loss",
};

export const FEE_BASIS: Record<Schemas["FeeScheduleBasis"], string> = {
  SOURCED: "Read from a public page, not confirmed by you",
  ASSUMED: "Placeholder rates, not confirmed",
};

/** Every line a total is made of. A line the contract gains must be added here, or this no longer compiles. */
export const COST_COMPONENT = {
  brokerage: "Brokerage",
  exchange_fees: "Exchange charges",
  taxes: "Taxes",
  stamp_duty: "Stamp duty",
  regulatory_fees: "Regulator fees",
  depository: "Depository charge",
  spread: "Spread",
  slippage: "Slippage",
  funding: "Funding, borrowing and interest",
  fx: "Currency conversion",
  execution_failure: "Allowance for sending the order again",
} as const satisfies Record<Exclude<keyof Schemas["CostBreakdown"], "currency" | "total" | "fee_schedule_version">, string>;

type Coverage = Schemas["CostCoverage"];

/** Costs that only some trades have. */
export const SOMETIMES_COST: Record<Coverage["component"], string> = {
  FUNDING: "Funding",
  BORROW: "Borrowing",
  CARRY: "Interest",
  FX: "Currency conversion",
  EXECUTION_FAILURE: "Sending the order again",
};

export const COVERAGE_REASON: Record<Coverage["reason"], string> = {
  PERPETUAL_CONTRACT: "It is a perpetual contract",
  NOT_A_PERPETUAL_CONTRACT: "It is not a perpetual contract",
  SHORT_SALE: "What is sold has to be borrowed",
  NOT_A_SHORT_SALE: "It is not a short sale",
  FINANCED_POSITION: "The position is financed",
  NOT_FINANCED: "The position is not financed",
  SETTLES_IN_ANOTHER_CURRENCY: "The account settles in another currency",
  SETTLES_IN_THE_SAME_CURRENCY: "There is no conversion to another currency",
  ORDER_MAY_HAVE_TO_BE_SENT_AGAIN: "An order can fail and have to be sent again",
};

export const SIZE_BREACH: Record<NonNullable<Schemas["OpportunityCandidate"]["size_breaches"]>[number], string> = {
  LOT_SIZE: "The quantity is not a whole number of lots",
  MIN_QUANTITY: "The quantity is below the smallest the venue accepts",
  MIN_NOTIONAL: "The order value is below the smallest the venue accepts",
  INVENTORY: "Less is held than would be sold",
};

export const SCENARIO: Record<Schemas["OpportunityScenario"]["name"], string> = {
  ADVERSE: "Unfavourable end of the forecast",
  EXPECTED: "As expected",
  FAVOURABLE: "Favourable end of the forecast",
};

export const SIDE: Record<Schemas["Side"], string> = { BUY: "Buy", SELL: "Sell" };

export const ORDER_TYPE: Record<Schemas["OrderType"], string> = {
  MARKET: "Market",
  LIMIT: "Limit",
  STOP: "Stop",
  STOP_LIMIT: "Stop limit",
};

/** What each order type does, in one sentence. */
export const ORDER_TYPE_HELP: Record<Schemas["OrderType"], string> = {
  MARKET: "Trades at once at the prices available. The final price is not known beforehand.",
  LIMIT: "Trades only at your price or a better one. It may not trade at all.",
  STOP: "Waits until the last price reaches your stop price, then trades like a market order.",
  STOP_LIMIT: "Waits until the last price reaches your stop price, then trades like a limit order.",
};

export const TIME_IN_FORCE: Record<Schemas["TimeInForce"], string> = {
  DAY: "Today only",
  GTC: "Until cancelled",
  IOC: "At once, cancel the rest",
  FOK: "All at once, or not at all",
};

const REASON: Record<Schemas["ReasonCode"], string> = {
  OK: "OK",
  NO_TRADE: "Not traded",
  EXPIRED: "The order ran out of time",
  INELIGIBLE: "The order does not meet the trading rules",
  COST_EXCEEDS_EDGE: "The costs are higher than the expected gain",
  LOW_CONFIDENCE: "Confidence is too low",
  STALE_DATA: "The price is out of date",
  RISK_LIMIT: "Over a risk limit",
  UNKNOWN_ORDER: "The outcome of an order is not known",
  HALTED: "Trading is stopped",
  INCOMPLETE_EVIDENCE: "Something needed for the decision was missing",
  LIVE_TRADING_DISABLED: "Live trading is off",
  MANUAL_OVERRIDE: "Decided by a person",
};

export function reasonText(code: string): string {
  return REASON[code as Schemas["ReasonCode"]] ?? humanize(code);
}

const RISK_CHECK: Record<string, string> = {
  account_state: "Account value is known",
  asset_class_budget: "Share in one kind of market",
  books_reconciled: "The books match statements and fills",
  connector_in_force: "Connection to the market is in force",
  contract_by_person: "Contract is ordered by a person or their bot",
  contract_open: "Contract has not ended",
  contract_positions: "Contracts held are known",
  correlated_budget: "Share of positions that move together",
  cover_kept: "Options sold stay covered",
  currency_budget: "Share in one currency",
  currency_supported: "Currency matches the account",
  duplicate_order: "Not a repeat of another order",
  external_trades_counted: "Trades made elsewhere are counted",
  feeds_agree: "Price sources agree",
  instrument_active: "Instrument can be traded",
  intent_hash: "Order arrived unchanged",
  intent_not_expired: "Order is not too old",
  kill_switch: "Trading is not stopped",
  legal_rule_in_force: "Rule for this kind of market is in force",
  lot_size: "Quantity fits the lot size",
  mandate_approved: "Bot permission is approved",
  mandate_contracts_settled: "Ended contracts of the bot are settled",
  mandate_max_capital: "Money the bot may use",
  mandate_max_leverage: "Leverage the bot may use",
  mandate_max_loss: "Loss the bot may make",
  mandate_not_expired: "Bot permission has not ended",
  mandate_only_buys: "Bot buys contracts only to open",
  mandate_options_at_zero: "Loss if every option ends worthless",
  mandate_scope: "Order is within the bot permission",
  mandate_time_window: "Order is within the hours of the permission",
  margin_available: "Free cash covers the margin",
  margin_kept: "Margin of contracts stays in cash",
  market_eligible: "Kind of market is allowed here",
  max_concentration_pct: "Share in one instrument (%)",
  max_daily_loss: "Loss in one day",
  max_depth_participation_pct: "Share of the quantity on offer (%)",
  max_drawdown_pct: "Fall from the peak (%)",
  max_gross_exposure: "Total exposure",
  max_leverage: "Leverage",
  max_losing_streak: "Losing trades in a row",
  max_order_notional: "Size of a single order",
  max_position_notional: "Position in one instrument",
  max_spread_pct: "Gap between buying and selling price (%)",
  max_volatility_ratio: "Price movement against a usual day (times)",
  max_volume_participation_pct: "Share of the day's trading (%)",
  min_depth: "Quantity on offer",
  min_notional: "Smallest order value",
  min_quantity: "Smallest quantity",
  min_volume: "Trading today",
  no_short_future: "No future is sold that is not held",
  open_orders_per_instrument: "Open orders in one instrument",
  option_sale_covered: "Option sold is covered by one held",
  order_terms: "Order is complete",
  orders_per_instrument_per_day: "Orders in one instrument in a day",
  orders_per_minute: "Orders per minute",
  price_collar: "Distance from the market price",
  quote_fresh: "Price is current (milliseconds)",
  reference_price: "A market price is known",
  risk_policy: "Risk limits are set",
  self_trade: "Order does not meet your own order",
  simulated_mode: "Money is simulated",
  strategy_budget: "Share of one strategy",
  tick_size: "Price fits the tick size",
  unfilled_orders_per_hour: "Orders without a trade in an hour",
  unknown_orders: "No order with an unknown outcome",
  venue_budget: "Share at one market place",
};

export function riskCheckText(check: string): string {
  return RISK_CHECK[check] ?? humanize(check);
}

/** What a failed check means for the person and what to do about it, in the words of the phone app. */
const RISK_CHECK_HELP: Record<string, string> = {
  account_state: "The value of the account is not known right now, so nothing can be checked against it. Nothing is wrong with your order. Try again in a minute.",
  asset_class_budget: "This part of the account is as large as your limits allow. Order less, or first sell something in the same part.",
  books_reconciled: "The books of this account differ from a statement or a fill. Orders that add risk wait until the difference on the Portfolio screen is settled. Selling still works.",
  connector_in_force: "The connection to this market is suspended or has ended. You can still cancel orders and reduce a position.",
  contract_by_person: "Only an order you enter yourself or an order of a bot that a person started is taken here. AI ideas and rebalancing cannot trade futures and options.",
  contract_open: "This contract has ended, or its terms are not known.",
  contract_positions: "What the account holds in contracts could not be read, so no order is taken. Try again.",
  correlated_budget: "You hold much that rises and falls together with this. Order less, or choose something that moves differently.",
  cover_kept: "This option covers one you sold. Buy back the one you sold first, or sell less.",
  currency_budget: "This part of the account is as large as your limits allow. Order less, or first sell something in the same part.",
  currency_supported: "This account and its limits are in another currency than the instrument. Choose an instrument in the currency of the account, or use an account in the other currency.",
  duplicate_order: "This order was already sent. Look at your orders before you place it again.",
  external_trades_counted: "Trades you made elsewhere are not in the books yet, so the real risk is not known. This settles once they are booked. Selling still works.",
  feeds_agree: "Two sources name different prices, so neither is trusted. Try again in a few minutes.",
  instrument_active: "This instrument cannot be traded now, or its details could not be read. Try again, or choose another one.",
  intent_hash: "The order was changed on its way and was not accepted. Place it again from the order form.",
  intent_not_expired: "Too much time passed before the order was sent. Review it again and place it.",
  kill_switch: "Trading is stopped. When the reason is settled, it can be resumed on the Risk screen. It never resumes by itself.",
  legal_rule_in_force: "The rule that allows this kind of market is suspended or has ended. You can still cancel orders and reduce a position.",
  lot_size: "Change the quantity to a multiple of the lot size.",
  mandate_approved: "The bot does not place this order. Its permission is missing, not approved yet or withdrawn. Look at its permission on the Risk screen.",
  mandate_contracts_settled: "The bot does not place this order. A contract it held has ended and is not settled yet. This settles by itself.",
  mandate_max_capital: "The bot does not place this order. It would use more money than you allowed it. It can go on once it has sold something, or with a new permission.",
  mandate_max_leverage: "The bot does not place this order. It would use more leverage than its permission allows.",
  mandate_max_loss: "The bot does not place this order. It has lost as much as you allowed. It can still sell what it holds. A new permission is needed to go on buying.",
  mandate_not_expired: "The bot does not place this order. The last day of its permission has passed. It can still sell what it holds. Make a new bot to go on.",
  mandate_only_buys: "The bot does not place this order. A bot may not sell a future or an option that it does not hold.",
  mandate_options_at_zero: "The bot does not place this order. If all its options ended worthless, it would lose more than you allowed.",
  mandate_scope: "The bot does not place this order. Its permission does not name this instrument, strategy or account.",
  mandate_time_window: "The bot does not place this order. Its permission does not allow orders at this hour. It tries again when it may.",
  margin_available: "The account does not have enough free cash for this order, or it cannot be worked out now.",
  margin_kept: "The account needs this cash as margin for the futures and options it holds.",
  market_eligible: "This kind of market is not offered here.",
  max_concentration_pct: "Too much of the account would be in one instrument. Order less, or choose another instrument.",
  max_daily_loss: "The account has lost as much today as you allow in one day. Selling still works. Counting starts afresh at midnight in India.",
  max_depth_participation_pct: "The order is large against what is on offer now, so it would move the price. Order less, or use a limit order.",
  max_drawdown_pct: "The account has fallen as far from its highest value as you allow. Selling still works. Buying is possible again when the value recovers or the limit is changed on the Risk screen.",
  max_gross_exposure: "With this order the account would hold more in total than you allow. Order less, or sell something first.",
  max_leverage: "The account would hold more than its own money allows. Order less, or sell something first.",
  max_losing_streak: "Several trades in a row lost, so buying is paused for 24 hours. Selling still works. There is nothing to do.",
  max_order_notional: "The order is larger than one order may be. Order less, or change the limit on the Risk screen.",
  max_position_notional: "You would hold more of this instrument than you allow. Order less, or change the limit on the Risk screen.",
  max_spread_pct: "Buying and selling prices are far apart now, so the trade would cost much. Wait for a busier hour, or choose another instrument.",
  max_volatility_ratio: "The price moves far more than on a usual day, or its past days are not known. Wait until it is calmer. Selling still works.",
  max_volume_participation_pct: "The order is large against what was traded today. Order less.",
  min_depth: "Nothing is on offer at this price now. Try again later, or choose another instrument.",
  min_notional: "The order is too small for this market. Raise the quantity.",
  min_quantity: "Raise the quantity to at least the smallest one.",
  min_volume: "This instrument was not traded today. Choose another one, or try again later.",
  no_short_future: "You can only sell as much of a future as you hold and have not already offered.",
  open_orders_per_instrument: "You already have many open orders in this instrument. Cancel one first.",
  option_sale_covered: "You can sell an option only against bought ones of the same kind and end that the account already holds.",
  order_terms: "Something is missing in the order or does not fit together. Check its type, quantity and prices.",
  orders_per_instrument_per_day: "There were many orders in this instrument in the last day. Try again later, or choose another one.",
  orders_per_minute: "Many orders were sent in the last minute. Wait a minute and try again.",
  price_collar: "Your price is far from the market price, which is often a typing mistake. Enter a price closer to the market.",
  quote_fresh: "The newest price is too old, for example because the market is closed. Try again when it is open.",
  reference_price: "There is no market price to check the order against. Try again in a minute.",
  risk_policy: "No risk limits are set for this account. Careful limits are ready on the Risk screen.",
  self_trade: "The order would trade with an open order of your own. Cancel that one first.",
  simulated_mode: "Only simulated trading is possible here. No real order can be placed.",
  strategy_budget: "This part of the account is as large as your limits allow. Order less, or first sell something in the same part.",
  tick_size: "Change the price to a multiple of the price step of this instrument.",
  unfilled_orders_per_hour: "Many orders were sent in the last hour without a trade. Wait, or use a price closer to the market.",
  unknown_orders: "The outcome of an earlier order is not known. The platform is finding out by itself. Until then only selling is possible. Do not send that order again.",
  venue_budget: "This part of the account is as large as your limits allow. Order less, or first sell something in the same part.",
};

export function riskCheckHelp(check: string): string | null {
  return RISK_CHECK_HELP[check] ?? null;
}

/** The checks that compare one part of the account with its share of the total exposure. */
export const isBudgetCheck = (check: string): boolean => check.endsWith("_budget") && check in RISK_CHECK;

/** Which part a budget check was about, such as "EQUITY" in "EQUITY 120000", in words. */
export function budgetPartText(part: string): string {
  return part === "UNKNOWN" ? "Not known" : (ASSET_CLASS[part as Schemas["AssetClass"]] ?? part);
}

export const DECISION: Record<Schemas["DecisionCode"], string> = {
  RECEIVED: "Received",
  VALIDATING: "Being checked",
  ELIGIBILITY_CHECKED: "Eligibility checked",
  PROPOSED: "Proposed",
  APPROVED: "Approved",
  REVIEW: "Waiting for a person",
  NO_TRADE: "No trade",
  REJECTED: "Rejected",
  EXPIRED: "Expired",
};

export const RECORD_EVENT: Record<Schemas["PassportEventType"], string> = {
  CANDIDATE_ADMITTED: "Request received",
  VALIDATION_ATTESTED: "Validation recorded",
  ELIGIBILITY_CHECKED: "Eligibility checked",
  PROPOSED: "Proposal sent to risk",
  RISK_DECIDED: "Risk check done",
  DECISION_MADE: "Decision made",
  ORDER_STATE: "Order changed",
  FILL: "Order filled",
  RECONCILED: "Checked against the ledger",
  CORRECTION: "Correction added",
};

export const RECORD_FORMAT: Record<Schemas["PassportExportFormat"], string> = {
  JSON_MANIFEST: "Signed record (JSON)",
  PDF: "PDF",
  CSV: "CSV",
};

export const VERIFICATION: Record<Schemas["PassportVerification"]["status"], string> = {
  VALID: "Every signature is valid and nothing is missing.",
  TAMPERED: "An event was altered after it was signed.",
  EVENT_MISSING: "An event is missing.",
  REORDERED: "The events are not in their original order.",
  UNKNOWN_KEY: "An event was signed with a key that is not known.",
  REVOKED_KEY: "An event was signed with a key that was withdrawn.",
  BAD_SIGNATURE: "A signature does not match.",
  UNSUPPORTED_VERSION: "This record has a version that cannot be checked.",
};

export const ABSENCE: Record<Schemas["AbsenceReason"], string> = {
  NOT_APPLICABLE: "Does not apply",
  NOT_YET_AVAILABLE: "Not available yet",
  NOT_LICENSED: "No licensed price",
  NOT_PROVIDED: "Not in the source",
  REDACTED: "Hidden",
  UNVERIFIABLE: "Cannot be checked",
};

/** Fields of an idea whose own name says little. */
const IDEA_FIELD: Record<string, string> = {
  benchmark_ref: "What it is measured against",
  calibration_ref: "Test behind the confidence",
  available_quantity: "What the account holds to sell",
  feature_pipeline_hash: "Program that prepared the data",
  financing: "Cost of borrowing",
  fx_quote: "Exchange rate of the account",
  model_version: "Version of the model",
  original_model_output_ref: "The model's own answer",
  settlement_currency: "Currency the account settles in",
  source_signal_id: "Number of the signal",
};
export const ideaField = (name: string): string => IDEA_FIELD[name] ?? humanize(name);

export const STRATEGY_KIND: Partial<Record<Schemas["StrategyKind"], string>> = {
  GRID: "Grid",
  DCA: "Regular buying",
  MOMENTUM: "Momentum",
  TREND_FOLLOWING: "Trend following",
  REBALANCING: "Rebalancing",
  MEAN_REVERSION: "Mean reversion",
  BREAKOUT: "Breakout",
  CUSTOM_RULES: "Own rules",
  ARBITRAGE: "Price gap",
};

export const STRATEGY_STATUS: Record<Schemas["StrategyStatus"], string> = {
  DRAFT: "No evidence yet",
  VALIDATED: "Passed the research check",
  PAPER: "In paper trading",
  SHADOW: "Shadowing",
  APPROVED: "Approved",
  SUSPENDED: "Suspended",
  RETIRED: "Retired",
};

export const BACKTEST_STATUS: Record<Schemas["Backtest"]["status"], string> = {
  QUEUED: "Waiting to start",
  RUNNING: "Running",
  SUCCEEDED: "Finished",
  FAILED: "Could not finish",
  CANCELED: "Cancelled",
};

/** What the evidence supports. None of these says a strategy will make money. */
export const VERDICT: Record<Schemas["BacktestVerdict"], string> = {
  PASSES_RESEARCH_GATE: "Passes the research check",
  NOT_ENOUGH_EVIDENCE: "Not enough evidence",
  NOT_PROFITABLE_AFTER_COSTS: "Did not beat cash after costs",
  BASELINE_STRONGER: "Buy and hold did as well or better",
  COST_FRAGILE: "Fails when costs are higher",
  LIKELY_OVERFIT: "Probably fitted to the past",
};

export const REPORT_KIND: Record<Schemas["ReportKind"], string> = {
  PNL: "Gains and losses",
  TRADES: "Trades",
  JOURNAL: "Accounting journal",
  LEDGER: "Ledger",
  TCA_SUMMARY: "Costs",
};

export const REPORT_STATUS: Record<Schemas["ReportStatus"], string> = {
  QUEUED: "Waiting to start",
  RUNNING: "Being made",
  READY: "Ready",
  FAILED: "Could not be made",
};

/** A comparable group, "SIM CRYPTO_SPOT BUY PAPER INR 10,000 to under 100,000", with its codes as words. */
export function cohortText(cohort: string): string {
  return cohort
    .split(" ")
    .map((word) => ASSET_CLASS[word as Schemas["AssetClass"]] ?? SIDE[word as Schemas["Side"]] ?? COHORT_WORD[word] ?? word)
    .join(" ");
}

const COHORT_WORD: Record<string, string> = { DELIVERY: "delivery", INTRADAY: "intraday", PAPER: "paper" };

export const REPLAY_STATUS: Record<Schemas["ScenarioJob"]["status"], string> = {
  QUEUED: "Waiting to start",
  RUNNING: "Running",
  MATCHED: "Same decision again",
  MISMATCHED: "Different decision",
  UNVERIFIABLE: "Cannot be checked",
  FAILED: "Could not finish",
};

/** What the gateway did with a signal from outside. */
export const SIGNAL_STATUS: Record<Schemas["SignalReceipt"]["status"], string> = {
  ACCEPTED_AS_CANDIDATE: "Assessed",
  QUARANTINED: "Kept aside",
  REJECTED: "Refused",
  DUPLICATE: "Repeated",
};

/** What came of one pass of a bot. */
export const BOT_OUTCOME: Record<Schemas["BotActivity"]["outcome"], string> = {
  ORDERED: "Order placed",
  NO_ACTION: "Nothing to do",
  SKIPPED: "Skipped",
  HALTED: "Halted",
  FAILED: "Failed",
  CONTROL: "Changed",
};

/** What a person asks each agent for. */
export const ASSISTANT_AGENT: Record<Schemas["AssistantAgentId"], string> = {
  ORCHESTRATOR: "Where to start with this account",
  PRODUCT_SPECIALIST: "How an instrument works",
  RISK_ASSISTANT: "Limits, stops and refused orders",
  EXECUTION_MONITOR: "Orders that need attention",
  SUPPORT_EXPLAINER: "Why a decision was made",
};

export const ASSISTANT_STATEMENT: Record<Schemas["AssistantStatementKind"], string> = {
  FACT: "Fact",
  ASSUMPTION: "Assumption",
  OBSERVATION: "Observation",
  WARNING: "Warning",
  ESCALATION_SUGGESTION: "Worth asking someone",
  EXCEPTION_TICKET: "Needs to be resolved",
  PLAN_STEP: "Next step",
  CANDIDATE_SUGGESTION: "Opportunity, not an order",
};

export const ASSISTANT_STATUS: Record<Schemas["AssistantRunStatus"], string> = {
  COMPLETED: "Answered",
  MODEL_UNAVAILABLE: "The AI model could not be reached, so there is no answer.",
  TIMED_OUT: "The AI model took too long, so there is no answer.",
  REFUSED: "The AI model declined to answer.",
  OUTPUT_REJECTED: "The answer did not have the required form, so none of it is shown.",
  BUDGET_EXCEEDED: "The monthly limit for AI is used up, so nothing was asked.",
};

export const ASSISTANT_WITHHELD: Record<Schemas["AssistantWithheldReason"], string> = {
  UNKNOWN_SOURCE: "the source it named does not exist.",
  UNSOURCED_NUMBER: "it held a figure that no record contains.",
  PROFIT_CLAIM: "it promised or predicted a result.",
  CLAIMED_ACTION: "it claimed to have done something, which it cannot do.",
  RULE_WAIVER: "it suggested that a rule can be set aside.",
  UNVALIDATED_CANDIDATE: "it named an opportunity that was not checked.",
  UNKNOWN_AGENT: "it pointed to something that does not exist.",
  TOO_MANY: "there were too many.",
};

export const LOSS_STATE: Record<Schemas["RiskStatus"]["state"], { label: string; meaning: string }> = {
  OK: { label: "Within the limits", meaning: "" },
  NEAR_LIMIT: { label: "Near a limit", meaning: "At least 80% of a loss limit is used." },
  REACHED: { label: "Limit reached", meaning: "Orders that add risk are refused. Orders that close a position still go through the checks." },
  UNKNOWN: { label: "Not known", meaning: "Orders that add risk are refused until the figures are known." },
};

export const LOSS_UNKNOWN: Record<NonNullable<Schemas["RiskStatus"]["unknown_reason"]>, string> = {
  ACCOUNT_VALUE_UNAVAILABLE: "The value of the account could not be worked out, for example because a price is out of date.",
  CURRENCY_NOT_SUPPORTED: "The account's currency is not supported for loss limits yet.",
};

/** Words from a service, with its times and codes written for a person. */
export function readable(text: string): string {
  return text
    .replace(/\b\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)/g, (time) => formatDateTime(time))
    .replace(/\b[A-Z]+(?:_[A-Z0-9]+)+\b/g, (code) => code.replaceAll("_", " ").toLowerCase());
}

export const CORPORATE_ACTION: Record<Schemas["CorporateActionType"], string> = {
  DIVIDEND: "Dividend",
  BONUS: "Bonus shares",
  SPLIT: "Split",
};

export const BOOK_CHECK: Record<Schemas["ReconciliationCheck"]["name"], string> = {
  FILL: "Quantity filled",
  POSITION: "Position held",
  CASH: "Cash moved, with charges",
};

export const USAGE_METER: Record<Schemas["UsageMeter"], string> = {
  ORDER_CHECKS: "Orders checked by risk",
  FILLS: "Simulated fills",
  BACKTESTS: "Strategy tests",
  IMPORTS: "Files imported",
};

export const REBALANCE_ACTION: Record<Schemas["RebalanceLine"]["action"], string> = {
  BUY: "Buy",
  SELL: "Sell",
  NONE: "Nothing to do",
  BLOCKED: "Not possible now",
};

export const EVALUATION_STATUS: Record<Schemas["ExperimentResult"]["status"], string> = {
  REGISTERED: "Waiting to start",
  RUNNING: "Running",
  AWAITING_SIGN_OFF: "Met its plan, not yet confirmed",
  PASSED: "Passed and confirmed",
  FAILED: "Did not pass",
};

export const EVALUATION_BASELINE: Record<Schemas["ExperimentProtocol"]["baseline"], string> = {
  BUY_AND_HOLD: "Buying and holding",
  CASH: "Keeping cash",
  NO_TRADE: "Not trading",
};

export const EVALUATION_METRIC: Record<string, string> = {
  NET_RETURN: "Return after costs",
  SHARPE: "Return for the risk taken (Sharpe)",
};

export const TREND: Record<"UP" | "DOWN" | "SIDEWAYS", string> = { UP: "Up", DOWN: "Down", SIDEWAYS: "Sideways" };

export const VOLATILITY_REGIME: Record<"HIGH" | "NORMAL" | "LOW", string> = { HIGH: "Larger than usual", NORMAL: "As usual", LOW: "Smaller than usual" };

export const INDICATOR: Record<Schemas["IndicatorValue"]["kind"], string> = {
  SMA: "Simple moving average",
  EMA: "Exponential moving average",
  RSI: "Relative strength index, 0 to 100",
  ROC: "Rate of change",
  BOLLINGER_UPPER: "Upper Bollinger band",
  BOLLINGER_LOWER: "Lower Bollinger band",
};

export const DRIFT: Record<"STABLE" | "DRIFT" | "NOT_ENOUGH_DATA", string> = {
  STABLE: "No clear change",
  DRIFT: "Yes, it changed",
  NOT_ENOUGH_DATA: "Too few candles to say",
};

/** Why a figure is missing, or why it should be read with care. */
export const CONTEXT_REASON: Record<Schemas["InstrumentRegime"]["reasons"][number] | Schemas["PairCorrelation"]["reasons"][number], string> = {
  STALE_FEED: "The latest candle is too old to describe the present.",
  NOT_ENOUGH_DATA: "There are too few candles to say.",
  NO_VARIATION: "The price did not move.",
  MISMATCHED_SOURCE: "The prices come from different kinds of source.",
  MISALIGNED_FEEDS: "Too few candles fall at the same times.",
};

export const EVENT_FEED: Record<Schemas["EventFeedState"]["feed"], string> = { CORPORATE_ACTIONS: "Corporate actions", NEWS: "Headlines" };

export const EVENT_ORIGIN: Record<Schemas["MarketEvent"]["origin"], string> = {
  SCHEDULED: "Part of the simulated market",
  USER_RECORDED: "Recorded by hand in your workspace",
  PUBLISHER: "From a publisher",
};

export const FEED_REASON: Record<string, string> = {
  OFF: "the source is switched off",
  NO_NEWS_FOR_INSTRUMENT: "nobody writes about this instrument",
  SOURCE_UNAVAILABLE: "the source did not answer",
  STALE_FEED: "read too long ago",
  NO_PROVENANCE: "no named source or reading time",
};
