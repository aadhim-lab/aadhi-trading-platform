/**
 * A stand-in for the API, for tests and for looking at the screens on a developer's machine.
 * It is typed against the generated contract, so it stops compiling the day it drifts from
 * the real API. It is never part of the built app.
 */
import type { Problem, Schemas } from "@aadhi/contracts";

type S = Schemas;

const T0 = "2026-12-24T09:15:00.000000Z";
export const IDS = {
  tenant: "ten_01jg2m4t6y8a0c2e4g6j8m0p2r",
  user: "usr_01jg2m4t6y8a0c2e4g6j8m0p2r",
  paper: "acc_01jg2m4t6y8a0c2e4g6j8m0p2r",
  imported: "acc_01jg2m4t6y8a0c2e4g6j8m0p3s",
  instrument: "ins_01jg2m4t6y8a0c2e4g6j8m0p2r",
  session: "ses_01jg2m4t6y8a0c2e4g6j8m0p2r",
  crypto: "ins_01jg2m4t6y8a0c2e4g6j8m0p3s",
} as const;

const MARKETS: NonNullable<Schemas["StrategyTemplateList"]["markets"]> = [
  { market: "SHARES", title: "Indian shares and exchange traded funds", asset_classes: ["EQUITY", "ETF"], currencies: ["INR"] },
  { market: "CRYPTO", title: "Crypto coins", asset_classes: ["CRYPTO_SPOT"], currencies: ["INR", "USDT"] },
];
const OBJECTIVES: NonNullable<Schemas["StrategyTemplateList"]["objectives"]> = [
  { objective: "FOLLOW_RISES", title: "Follow a rise", description: "Buy once a price is already rising.", kinds: ["TREND_FOLLOWING"] },
  { objective: "KEEP_A_MIX", title: "Keep a fixed mix", description: "Hold fixed shares.", kinds: ["REBALANCING"] },
];
export const CREDENTIALS = { email: "asha@example.com", password: "correct horse battery staple", code: "123456", organization: "org1.example.one", organizationAnswer: "from-the-provider" };

let counter = 0;
function id(prefix: string): string {
  counter += 1;
  return `${prefix}_01jg2m4t6y8a0c2e4g6j8${counter.toString(32).padStart(5, "0").replaceAll(/[ilou]/g, "0")}`;
}

function order(state: S["OrderState"], side: S["Side"], quantity: string, filled: string): S["Order"] {
  const orderId = id("ord");
  return {
    order_id: orderId,
    account_id: IDS.paper,
    intent: {
      intent_id: id("int"),
      tenant_id: IDS.tenant,
      account_id: IDS.paper,
      instrument_id: IDS.instrument,
      side,
      type: "LIMIT",
      quantity,
      limit_price: "2450.50",
      time_in_force: "DAY",
      client_order_id: `web-${orderId}`,
      source: "MANUAL",
      mode: "PAPER",
      decision_time: T0,
      expires_at: T0,
      intent_hash: "a".repeat(64),
    },
    state,
    filled_quantity: filled,
    remaining_quantity: "0",
    venue: "PAPER",
    created_at: T0,
    updated_at: T0,
    state_sequence: 2,
    mode: "PAPER",
    simulated: true,
  };
}

export interface FakeState {
  me: S["Me"];
  accounts: S["Account"][];
  portfolios: Record<string, S["Portfolio"]>;
  orders: S["Order"][];
  bots: S["Bot"][];
  halts: S["Halt"][];
  riskDecisions: S["RiskDecision"][];
  audit: S["AuditEvent"][];
  sessions: S["Session"][];
  instruments: S["Instrument"][];
  gridSuggestion: Partial<S["GridSuggestion"]>;
  quotes: S["Quote"][];
  candles: S["Candle"][];
  positions: Record<string, S["Position"][]>;
  ledger: Record<string, S["LedgerEntry"][]>;
  imports: S["ImportJob"][];
  policies: Record<string, S["RiskPolicy"]>;
  riskStatus: Partial<S["RiskStatus"]> | null;
  riskPauses: Partial<S["RiskPauses"]>;
  mandates: S["Mandate"][];
  decisions: Record<string, { passport: S["DecisionPassport"]; timeline: S["DecisionTimeline"] }>;
  exports: S["PassportExport"][];
  /** What a check of a signed record answers. */
  verification: S["PassportVerification"];
  /** The largest order the stand-in accepts. Test arithmetic only. */
  maxOrderNotional: number;
  costSummaries: Record<string, S["TcaSummary"]>;
  costReports: Record<string, S["TcaReport"][]>;
  alerts: S["Alert"][];
  notices: S["PriceNotice"][];
  accountNotices: S["AccountNotice"][];
  notes: S["JournalNote"][];
  reconciliations: S["OrderReconciliation"][];
  settlements: S["Settlement"][];
  /** What the check-up of past trades answers. */
  checkup: Partial<S["TradeCheckup"]>;
  checkupAsked: string[];
  statements: S["StatementReconciliation"][];
  outsideActivity: S["ExternalActivity"][];
  fxRates: S["FxRate"][];
  /** What a person agrees to before joining. Null when it cannot be read. */
  notice: S["BetaNotice"] | null;
  /** The line a restricted provider requires on price history and order estimates. */
  sharingNotice: string | null;
  /** When the service made its answer to a request for quotes. */
  servedAt: string;
  assistant: { status: S["AssistantStatus"]; run: Partial<S["AssistantRun"]> };
  watchlists: S["Watchlist"][];
  news: S["NewsList"];
  priceGapWatch: S["PriceGapWatch"] | null;
  botTrackRecord: S["BotTrackRecord"] | null;
  productAnalytics: S["ProductAnalytics"];
  emailAlerts: S["EmailAlerts"];
  /** What the market context answers, or null for one without anything unusual. */
  marketContext: Partial<S["MarketContext"]> | null;
  priceAlerts: S["PriceAlert"][];
  corporateActions: S["CorporateAction"][];
  reports: S["Report"][];
  signalSources: S["SignalSource"][];
  signals: S["SignalReceipt"][];
  /** What running a decision again answers. */
  replay: Partial<S["ScenarioJob"]>;
  strategies: S["Strategy"][];
  /** Guided starts kept so far. A new one is answered from `nextGuidedStart`. */
  guidedStarts: S["GuidedStartPlan"][];
  /** What the assistant service says a person should do next. Its rules are tested in the service. */
  nextSteps: S["NextStep"][];
  nextStepsComplete: boolean;
  nextGuidedStart: S["GuidedStartPlan"] | null;
  opportunities: S["DecisionEvidence"][];
  /** The frozen copy per opportunity. One without an entry was decided before copies were kept. */
  snapshots: Record<string, S["OpportunitySnapshot"]>;
  templates: S["StrategyTemplate"][];
  evaluations: S["ExperimentResult"][];
  comparison: S["StrategyVersionComparison"] | null;
  rebalance: S["RebalanceLine"][];
  costModels: S["CostModel"][];
  backtests: S["Backtest"][];
  curves: Record<string, S["BacktestEquityCurve"]>;
  /** What the next check of rules answers; the rules sent are echoed when it says they are valid. */
  /** The futures and options on every instrument. None unless a test gives them. */
  optionChain: S["OptionChain"] | null;
  payoff: S["ContractPayoff"] | null;
  /** What an order in a future or an option asks of the account. */
  contractRisk: S["ContractRisk"] | null;
  preview: Partial<S["StrategyPreview"]>;
  /** What the next uploaded file is said to contain. */
  nextImport: Pick<S["ImportJob"], "status" | "counts" | "issues"> & Partial<S["ImportJob"]>;
  importColumns: S["ImportFileColumns"];
  mfaEnrolled: boolean;
  members: S["Member"][];
  invitations: S["Invitation"][];
  /** True once a fresh code was confirmed; sensitive changes are refused until then. */
  steppedUp: boolean;
}

export function seed(): FakeState {
  const money = (amount: string): S["Money"] => ({ amount, currency: "INR" });
  return {
    mfaEnrolled: true,
    steppedUp: false,
    members: [
      {
        user: { user_id: IDS.user, display_name: "Asha Rao", email: CREDENTIALS.email, mfa_enrolled: true },
        roles: ["TENANT_ADMIN", "RISK_OFFICER"],
        account_ids: [IDS.paper],
        joined_at: T0,
      },
      {
        user: { user_id: "usr_01jg2m4t6y8a0c2e4g6j8m0p3s", display_name: "Bala Iyer", email: "bala@example.com", mfa_enrolled: false },
        roles: ["RESEARCHER"],
        account_ids: [],
        joined_at: T0,
      },
    ],
    invitations: [],
    me: {
      user: { user_id: IDS.user, display_name: "Asha Rao", email: CREDENTIALS.email, mfa_enrolled: true },
      tenant: { tenant_id: IDS.tenant, name: "Rao Capital", kind: "ORGANIZATION", created_at: T0 },
      membership: { tenant_id: IDS.tenant, user_id: IDS.user, roles: ["TENANT_ADMIN", "RISK_OFFICER"] },
      mode_ceiling: "PAPER",
      live_trading_enabled: false,
      surfaces: [
        { surface: "paper_trading", enabled: true },
        { surface: "live_trading", enabled: false, reason_code: "LIVE_TRADING_DISABLED" },
      ],
    },
    accounts: [
      {
        account_id: IDS.paper,
        tenant_id: IDS.tenant,
        name: "Paper INR",
        kind: "PAPER",
        base_currency: "INR",
        mode: "PAPER",
        simulated: true,
        status: "ACTIVE",
        created_at: T0,
      },
      {
        account_id: IDS.imported,
        tenant_id: IDS.tenant,
        name: "Zerodha history",
        kind: "IMPORTED",
        broker: "zerodha",
        base_currency: "INR",
        mode: "RESEARCH",
        simulated: false,
        status: "ACTIVE",
        created_at: T0,
      },
    ],
    portfolios: {
      [IDS.paper]: {
        account_id: IDS.paper,
        base_currency: "INR",
        cash: [money("812340.25")],
        equity: money("1012345.60"),
        gross_exposure: money("200005.35"),
        net_exposure: money("200005.35"),
        realized_pnl: money("15230.10"),
        unrealized_pnl: money("-2884.50"),
        fees_paid: money("412.75"),
        reconciliation_status: "RECONCILED",
        as_of: new Date().toISOString(),
        mode: "PAPER",
        simulated: true,
      },
      // Imported trades with no licensed price: the ledger gives cost and realised figures only.
      [IDS.imported]: {
        account_id: IDS.imported,
        base_currency: "INR",
        cash: [],
        cash_tracked: false,
        equity: money("0"),
        gross_exposure: money("0"),
        net_exposure: money("0"),
        realized_pnl: money("-1250.75"),
        unrealized_pnl: money("0"),
        fees_paid: money("0"),
        positions_cost: money("96020.00"),
        positions_value: null,
        open_positions: 1,
        valuation_complete: false,
        cost_basis_method: "FIFO",
        source_confidence: "USER_IMPORTED",
        absences: [
          { field: "equity", reason: "NOT_LICENSED" },
          { field: `market_value:${IDS.instrument}`, reason: "NOT_LICENSED" },
        ],
        reconciliation_status: "NOT_APPLICABLE",
        as_of: new Date().toISOString(),
        mode: "RESEARCH",
        simulated: false,
      },
    },
    positions: {
      [IDS.paper]: [
        {
          account_id: IDS.paper,
          instrument_id: IDS.instrument,
          quantity: "68",
          average_cost: money("2941.25"),
          cost_basis: money("200005.00"),
          market_price: money("2950.20"),
          market_value: money("200613.60"),
          unrealized_pnl: money("608.60"),
          realized_pnl: money("15230.10"),
          price_stale: false,
          as_of: T0,
          simulated: true,
        },
      ],
      [IDS.imported]: [
        {
          account_id: IDS.imported,
          instrument_id: IDS.instrument,
          quantity: "40",
          average_cost: money("2400.50"),
          cost_basis: money("96020.00"),
          market_price: null,
          market_value: null,
          unrealized_pnl: null,
          realized_pnl: money("-1250.75"),
          price_stale: false,
          notes: ["SOLD_MORE_THAN_BOUGHT"],
          absences: [{ field: "market_price", reason: "NOT_LICENSED" }],
          source_confidence: "USER_IMPORTED",
          as_of: T0,
          simulated: false,
        },
      ],
    },
    ledger: {
      [IDS.imported]: [
        {
          entry_id: id("ent"),
          posting_group_id: "pgr_01jg2m4t6y8a0c2e4g6j8m0p2r",
          account_id: IDS.imported,
          ledger_account: "position:INR",
          direction: "DEBIT",
          amount: money("96020.00"),
          instrument_id: IDS.instrument,
          posted_at: T0,
          effective_at: "2026-11-03T04:15:00Z",
          source_type: "IMPORTED_TRADE",
          source_id: "trd_1",
          simulated: false,
        },
        {
          entry_id: id("ent"),
          posting_group_id: "pgr_01jg2m4t6y8a0c2e4g6j8m0p2r",
          account_id: IDS.imported,
          ledger_account: "external:INR",
          direction: "CREDIT",
          amount: money("96020.00"),
          instrument_id: IDS.instrument,
          posted_at: T0,
          effective_at: "2026-11-03T04:15:00Z",
          source_type: "IMPORTED_TRADE",
          source_id: "trd_1",
          simulated: false,
        },
      ],
    },
    imports: [],
    policies: {},
    riskStatus: null,
    riskPauses: {},
    decisions: {},
    exports: [],
    verification: { valid: true, status: "VALID", checked_events: 3 },
    maxOrderNotional: 100_000,
    costSummaries: {},
    costReports: {},
    alerts: [],
    notices: [],
    accountNotices: [],
    notes: [],
    reconciliations: [],
    settlements: [],
    checkup: {},
    checkupAsked: [],
    statements: [],
    outsideActivity: [],
    fxRates: [],
    sharingNotice: null,
    servedAt: T0,
    notice: { version: 1, title: "Before you join", points: ["Everything here is simulated.", "You can leave at any time."] },
    assistant: {
      status: { provider: "RULES", model: "agent rules", external_calls_enabled: false, reason: "No provider key is set." },
      run: {},
    },
    watchlists: [],
    news: { available: false, reason: "OFF", items: [] },
    priceGapWatch: null,
    botTrackRecord: null,
    marketContext: null,
    productAnalytics: { allowed: false, notice_version: 1, notice: "We would count which screens you open.", decided_at: null },
    emailAlerts: {
      available: true, address: "asha@example.com", confirmed: false, bot_stopped: false, loss_limit: false,
      price_reached: false, daily_summary: false, time_zone: "UTC", notice: "Email is less private than this app.",
    },
    priceAlerts: [],
    corporateActions: [],
    reports: [],
    signalSources: [],
    signals: [],
    replay: {},
    strategies: [],
    guidedStarts: [],
    nextSteps: [],
    nextStepsComplete: true,
    nextGuidedStart: null,
    evaluations: [],
    comparison: null,
    rebalance: [],
    opportunities: [],
    snapshots: {},
    templates: [],
    costModels: [],
    backtests: [],
    curves: {},
    optionChain: null,
    payoff: null,
    contractRisk: null,
    preview: {},
    mandates: [
      {
        mandate_id: "mdt_01jg2m4t6y8a0c2e4g6j8m0p2r",
        account_id: IDS.paper,
        version: 1,
        status: "PROPOSED",
        proposed_by: "usr_01jg2m4t6y8a0c2e4g6j8m0p3s",
        created_at: T0,
        terms: {
          account_id: IDS.paper,
          strategy_version_ids: ["stv_01jg2m4t6y8a0c2e4g6j8m0p2r"],
          instrument_ids: [IDS.instrument],
          mode: "PAPER",
          max_capital: money("50000"),
          max_loss: money("2500"),
          expires_at: "2027-01-31T10:00:00Z",
        },
      },
    ],
    nextImport: {
      status: "NEEDS_MAPPING",
      counts: { rows_total: 12, rows_new: 8, rows_amended: 1, rows_duplicate: 2, rows_unmapped: 1, rows_invalid: 0 },
      issues: [{ row: 7, kind: "UNMAPPED_INSTRUMENT", message: "NSE:NEWCO is not in the instrument list yet." }],
    },
    importColumns: {
      header_row: 3,
      rows_total: 12,
      columns: [
        { column: 1, name: "Date", samples: ["03/11/2026", "04/11/2026"] },
        { column: 2, name: "Scrip", samples: ["RELIANCE", "NEWCO"] },
        { column: 3, name: "Buy/Sell", samples: ["B", "S"] },
        { column: 4, name: "Qty", samples: ["10", "2"] },
        { column: 5, name: "Net rate", samples: ["2331.50", "90"] },
      ],
      suggested: [
        { field: "TRADE_DATE", column: 1, name: "Date" },
        { field: "SYMBOL", column: 2, name: "Scrip" },
        { field: "SIDE", column: 3, name: "Buy/Sell" },
        { field: "QUANTITY", column: 4, name: "Qty" },
      ],
      date_order: null,
      date_order_unclear: true,
    },
    orders: [order("WORKING", "BUY", "25", "0"), order("PARTIALLY_FILLED", "SELL", "10", "4"), order("FILLED", "BUY", "5", "5"), order("UNKNOWN", "BUY", "1", "0")],
    bots: [
      {
        bot_id: id("bot"),
        name: "Nifty trend follower",
        account_id: IDS.paper,
        kind: "TREND_FOLLOWING",
        strategy_version_id: id("stv"),
        mandate_id: id("man"),
        instrument_ids: [IDS.instrument],
        schedule: { kind: "MARKET_HOURS", timezone: "Asia/Kolkata" },
        state: "RUNNING",
        created_at: T0,
        mode: "PAPER",
        simulated: true,
      },
      {
        bot_id: id("bot"),
        name: "BTC grid",
        account_id: IDS.paper,
        kind: "GRID",
        strategy_version_id: id("stv"),
        mandate_id: id("man"),
        instrument_ids: [IDS.instrument],
        schedule: { kind: "CONTINUOUS", timezone: "Asia/Kolkata" },
        state: "PAUSED",
        state_reason: "Paused by you",
        created_at: T0,
        mode: "PAPER",
        simulated: true,
      },
    ],
    halts: [],
    riskDecisions: [
      {
        risk_decision_id: id("rsk"),
        account_id: IDS.paper,
        intent_id: id("int"),
        intent_hash: "b".repeat(64),
        outcome: "REJECTED",
        reason_codes: ["RISK_LIMIT"],
        checks: [
          { check: "max_order_notional", passed: false, limit: "100000", observed: "250000" },
          { check: "max_daily_loss", passed: true },
        ],
        policy_version: 3,
        kill_epoch: 0,
        decided_at: T0,
        mode: "PAPER",
        simulated: true,
      },
      {
        risk_decision_id: id("rsk"),
        account_id: IDS.paper,
        intent_id: id("int"),
        intent_hash: "c".repeat(64),
        outcome: "APPROVED",
        reason_codes: ["OK"],
        checks: [{ check: "max_order_notional", passed: true }],
        policy_version: 3,
        kill_epoch: 0,
        decided_at: T0,
        mode: "PAPER",
        simulated: true,
      },
    ],
    audit: Array.from({ length: 60 }, (_, index) => ({
      audit_id: id("aud"),
      tenant_id: IDS.tenant,
      actor_id: IDS.user,
      actor_type: "USER" as const,
      action: index % 3 === 0 ? "risk.halt.created" : "account.created",
      resource_type: index % 3 === 0 ? "halt" : "account",
      resource_id: IDS.paper,
      occurred_at: T0,
      correlation_id: `corr-${index}`,
      record_hash: index.toString(16).padStart(64, "0"),
    })),
    sessions: [
      { session_id: IDS.session, device_name: "Chrome on Windows", created_at: T0, last_used_at: T0, expires_at: T0, current: true },
      { session_id: id("ses"), device_name: "Pixel 9", created_at: T0, last_used_at: T0, expires_at: T0, current: false },
    ],
    gridSuggestion: {},
    instruments: [
      {
        instrument_id: IDS.instrument,
        symbol: "RELIANCE",
        name: "Reliance Industries",
        venue: "NSE",
        asset_class: "EQUITY",
        quote_currency: "INR",
        tick_size: "0.05",
        lot_size: "1",
        status: "ACTIVE",
        data_source: "SYNTHETIC",
      } as S["Instrument"],
      {
        instrument_id: IDS.crypto,
        symbol: "BTCINR",
        name: "Bitcoin",
        venue: "SIM",
        asset_class: "CRYPTO_SPOT",
        quote_currency: "INR",
        tick_size: "1",
        lot_size: "0.00001",
        min_quantity: "0.00001",
        status: "ACTIVE",
        data_source: "SYNTHETIC",
      } as S["Instrument"],
    ],
    // Only the share has a price, so screens must cope with an instrument that has none.
    quotes: [
      {
        instrument_id: IDS.instrument,
        bid: "2950.10",
        ask: "2950.35",
        last: "2950.20",
        bid_size: "120",
        ask_size: "80",
        volume: "1234567",
        currency: "INR",
        as_of: new Date().toISOString(),
        received_at: new Date().toISOString(),
        stale: false,
        data_source: "SYNTHETIC",
        sequence: 42,
      } as S["Quote"],
    ],
    candles: [
      { start: "2026-12-24T09:15:00Z", open: "2940.00", high: "2952.00", low: "2938.50", close: "2950.20", volume: "5400" },
      { start: "2026-12-24T09:30:00Z", open: "2950.20", high: "2951.00", low: "2931.05", close: "2933.40", volume: "7100" },
    ],
  };
}

export interface Recorded {
  method: string;
  path: string;
  query: URLSearchParams;
  headers: Headers;
  body: unknown;
}

export interface FakeApi {
  state: FakeState;
  /** Every request received, oldest first. */
  requests: Recorded[];
  /** Make the next matching call fail once, to test error screens and retries. */
  failNext(method: string, path: string, problem: Partial<Problem> & { status: number; code: Problem["code"] }): void;
  /** Answer a request for a path under the API base, for example /v1/me. */
  handle(request: Request): Promise<Response>;
  /** A fetch for createApiClient({ baseUrl, fetch }). */
  fetch: typeof globalThis.fetch;
  /** Tokens that are currently good. */
  accessTokens: Set<string>;
  refreshTokens: Set<string>;
  refreshCalls: number;
}

function json(body: unknown, status = 200, extra: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", "x-aadhi-simulated": "true", ...extra },
  });
}

function problem(status: number, code: Problem["code"], title: string, more: Partial<Problem> = {}): Response {
  const body: Problem = { type: "about:blank", title, status, code, trace_id: "0af7651916cd43dd8448eb211c80319c", request_id: "req-test-1", ...more };
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/problem+json" } });
}

export function regimeOf(instrument_id: string): S["InstrumentRegime"] {
  return {
    instrument_id,
    data_source: "SYNTHETIC",
    data_version: "c".repeat(64),
    bars: 120,
    first_bar: T0,
    last_bar: T0,
    stale: false,
    trend: "UP",
    mean_return: "0.001230",
    mean_return_low: "0.000400",
    mean_return_high: "0.002060",
    volatility: "0.005500",
    volatility_regime: "HIGH",
    volatility_ratio: "1.620000",
    indicators: [
      { kind: "SMA", period: 20, bar: T0, value: "2941.256789012345" },
      { kind: "RSI", period: 14, bar: T0, value: "61.505000" },
      { kind: "ROC", period: 10, bar: T0, value: "-1.250000" },
      { kind: "BOLLINGER_UPPER", period: 20, bar: T0, value: null },
    ],
    reasons: [],
  };
}

export function createFakeApi(options: { requireAuth?: boolean; basePath?: string } = {}): FakeApi {
  const basePath = options.basePath ?? "/api";
  const state = seed();
  const requests: Recorded[] = [];
  const failures: Array<{ method: string; path: string; response: () => Response }> = [];
  const idempotent = new Map<string, { body: string; result: unknown; status: number }>();
  const uploads = new Map<string, S["UploadAnnouncement"]>();
  const accessTokens = new Set<string>();
  const refreshTokens = new Set<string>();
  const mfaTokens = new Set<string>();
  const organizationTokens = new Set<string>();

  const api: FakeApi = {
    state,
    requests,
    accessTokens,
    refreshTokens,
    refreshCalls: 0,
    failNext(method, path, details) {
      failures.push({ method, path, response: () => problem(details.status, details.code, details.title ?? "Refused", details) });
    },
    fetch: ((input: RequestInfo | URL, init?: RequestInit) => api.handle(new Request(input, init))) as typeof globalThis.fetch,
    async handle(request) {
      const url = new URL(request.url);
      const path = url.pathname.startsWith(basePath) ? url.pathname.slice(basePath.length) : url.pathname;
      const method = request.method;
      const multipart = (request.headers.get("content-type") ?? "").startsWith("multipart/form-data");
      const form = multipart ? await request.formData() : null;
      const text = multipart || method === "GET" || method === "HEAD" ? "" : await request.text();
      const body: unknown = form ?? (text ? JSON.parse(text) : undefined);
      requests.push({ method, path, query: url.searchParams, headers: request.headers, body });

      const failure = failures.findIndex((item) => item.method === method && item.path === path);
      if (failure !== -1) return failures.splice(failure, 1)[0]!.response();

      const tokens = (): S["TokenPair"] => {
        const pair: S["TokenPair"] = {
          access_token: `access-${id("tok")}`,
          token_type: "Bearer",
          expires_in: 600,
          refresh_token: `refresh-${id("tok")}`,
          refresh_expires_in: 1_209_600,
          session_id: IDS.session,
        };
        accessTokens.add(pair.access_token);
        refreshTokens.add(pair.refresh_token);
        return pair;
      };

      // Sign-in. No bearer token on these.
      if (path === "/v1/auth/organization/start" && method === "POST") {
        const { organization_code } = body as S["OrganizationSignInStart"];
        if (organization_code !== CREDENTIALS.organization) return problem(422, "VALIDATION_FAILED", "This organization code is not known.");
        const token = `org-${id("tok")}`;
        organizationTokens.add(token);
        return json({
          authorization_url: `https://login.example.com/authorize?state=${token.length}`,
          sign_in_token: token,
          sign_in_token_expires_in: 600,
        } satisfies S["OrganizationSignIn"]);
      }
      if (path === "/v1/auth/organization/finish" && method === "POST") {
        const finish = body as S["OrganizationSignInFinish"];
        if (!organizationTokens.delete(finish.sign_in_token) || finish.provider_id !== CREDENTIALS.organization.split(".")[2] || finish.code !== CREDENTIALS.organizationAnswer) {
          return problem(401, "UNAUTHENTICATED", "Sign-in failed");
        }
        const mfaToken = `mfa-${id("tok")}`;
        mfaTokens.add(mfaToken);
        return json({ status: "MFA_REQUIRED", mfa_token: mfaToken, mfa_token_expires_in: 300, methods: ["TOTP", "RECOVERY_CODE"] } satisfies S["SignInResult"]);
      }
      if (path === "/v1/auth/sign-in" && method === "POST") {
        const { email, password } = body as S["SignInRequest"];
        if (email !== CREDENTIALS.email || password !== CREDENTIALS.password) {
          return problem(401, "UNAUTHENTICATED", "Sign-in failed");
        }
        const mfaToken = `mfa-${id("tok")}`;
        mfaTokens.add(mfaToken);
        const result: S["SignInResult"] = {
          status: state.mfaEnrolled ? "MFA_REQUIRED" : "MFA_ENROLMENT_REQUIRED",
          mfa_token: mfaToken,
          mfa_token_expires_in: 300,
          methods: state.mfaEnrolled ? ["TOTP", "RECOVERY_CODE"] : ["TOTP"],
        };
        return json(result);
      }
      if (path === "/v1/auth/mfa/totp" && method === "POST") {
        if (!mfaTokens.has((body as S["TotpEnrolmentStart"]).mfa_token)) return problem(401, "UNAUTHENTICATED", "Expired");
        const result: S["TotpEnrolment"] = {
          secret: "JBSWY3DPEHPK3PXP",
          otpauth_uri: "otpauth://totp/Example:asha%40example.com?secret=JBSWY3DPEHPK3PXP&issuer=Example",
          digits: 6,
          period_seconds: 30,
        };
        return json(result);
      }
      if (path === "/v1/auth/mfa/totp/confirm" && method === "POST") {
        const input = body as S["TotpEnrolmentConfirm"];
        if (!mfaTokens.has(input.mfa_token)) return problem(401, "UNAUTHENTICATED", "Expired");
        if (input.code !== CREDENTIALS.code) return problem(422, "VALIDATION_FAILED", "Wrong code", { detail: "That code is not right." });
        mfaTokens.delete(input.mfa_token);
        state.mfaEnrolled = true;
        const result: S["TotpEnrolmentResult"] = { tokens: tokens(), recovery_codes: ["AAAA-1111", "BBBB-2222", "CCCC-3333", "DDDD-4444"] };
        return json(result);
      }
      if (path === "/v1/auth/mfa/verify" && method === "POST") {
        const input = body as S["MfaVerify"];
        if (!mfaTokens.has(input.mfa_token)) return problem(401, "UNAUTHENTICATED", "Expired");
        if (input.code !== CREDENTIALS.code && input.recovery_code !== "AAAA-1111") {
          return problem(401, "UNAUTHENTICATED", "Sign-in failed");
        }
        mfaTokens.delete(input.mfa_token);
        return json(tokens());
      }
      if (path === "/v1/auth/refresh" && method === "POST") {
        api.refreshCalls += 1;
        const token = (body as S["RefreshRequest"]).refresh_token;
        // Single use: a second use of the same token ends the session.
        if (!refreshTokens.delete(token)) {
          refreshTokens.clear();
          accessTokens.clear();
          return problem(401, "UNAUTHENTICATED", "Session ended");
        }
        return json(tokens());
      }
      if (path === "/v1/auth/sign-out" && method === "POST") {
        refreshTokens.delete((body as S["RefreshRequest"]).refresh_token);
        return new Response(null, { status: 204 });
      }
      if (path === "/v1/auth/invitations/notice" && method === "GET") {
        return state.notice ? json(state.notice) : problem(503, "INTERNAL", "The notice is not available");
      }
      if (path === "/v1/auth/invitations/accept" && method === "POST") {
        const input = body as S["InvitationAccept"];
        if (input.notice_version !== state.notice?.version) return problem(409, "CONFLICT", "Conflict", { reason_codes: ["NOTICE_CHANGED"] });
        if (input.invitation_token === "known-person") return problem(409, "CONFLICT", "Conflict", { detail: "An account already exists for this email. Sign in instead." });
        if (input.invitation_token !== "good-invitation") return problem(404, "NOT_FOUND", "Invitation not found");
        const user: S["User"] = { user_id: IDS.user, display_name: input.display_name, mfa_enrolled: false };
        return json(user, 201);
      }
      if (path === "/v1/brand" && method === "GET") return json({});

      if (options.requireAuth) {
        const bearer = request.headers.get("authorization")?.replace(/^Bearer /, "");
        if (!bearer || !accessTokens.has(bearer)) return problem(401, "UNAUTHENTICATED", "Not signed in");
      }

      // Every change needs an idempotency key; a repeat returns the first answer.
      const key = request.headers.get("idempotency-key");
      if (method !== "GET" && !["/v1/auth/step-up", "/v1/orders/preview", "/v1/passport/verify", "/v1/strategies/preview", "/v1/imports/columns", "/v1/imports/upload-sessions"].includes(path)) {
        if (!key || key.length < 16) return problem(400, "IDEMPOTENCY_KEY_REQUIRED", "Idempotency key required");
        const seen = idempotent.get(key);
        if (seen) {
          return seen.body === text ? json(seen.result, seen.status) : problem(409, "IDEMPOTENCY_CONFLICT", "Key reused with a different body");
        }
      }
      const remember = (result: unknown, status: number): Response => {
        if (key) idempotent.set(key, { body: text, result, status });
        return status === 204 ? new Response(null, { status }) : json(result, status);
      };

      const match = (pattern: RegExp): RegExpMatchArray | null => path.match(pattern);
      let found: RegExpMatchArray | null;

      if (path === "/v1/me" && method === "GET") return json(state.me);
      if (path === "/v1/accounts" && method === "GET") return json({ items: state.accounts } satisfies S["AccountPage"]);
      if (path === "/v1/accounts" && method === "POST") {
        const input = body as S["AccountCreate"];
        if (input.kind === "IMPORTED") {
          const account: S["Account"] = {
            account_id: id("acc"),
            tenant_id: IDS.tenant,
            name: input.name,
            kind: "IMPORTED",
            broker: input.broker ?? null,
            base_currency: input.base_currency,
            mode: "RESEARCH",
            simulated: false,
            status: "ACTIVE",
            created_at: new Date().toISOString(),
          };
          state.accounts.push(account);
          return remember(account, 201);
        }
        if (typeof input.starting_cash?.amount !== "string") {
          return problem(422, "VALIDATION_FAILED", "Invalid", { errors: [{ field: "starting_cash.amount", message: "must be a decimal string" }] });
        }
        const account: S["Account"] = {
          account_id: id("acc"),
          tenant_id: IDS.tenant,
          name: input.name,
          kind: input.kind,
          base_currency: input.base_currency,
          mode: "PAPER",
          simulated: true,
          status: "ACTIVE",
          created_at: new Date().toISOString(),
        };
        state.accounts.push(account);
        const zero = { amount: "0", currency: input.base_currency };
        state.portfolios[account.account_id] = {
          account_id: account.account_id,
          base_currency: input.base_currency,
          cash: [input.starting_cash],
          equity: input.starting_cash,
          gross_exposure: zero,
          net_exposure: zero,
          realized_pnl: zero,
          unrealized_pnl: zero,
          fees_paid: zero,
          reconciliation_status: "NOT_APPLICABLE",
          as_of: new Date().toISOString(),
          mode: "PAPER",
          simulated: true,
        };
        return remember(account, 201);
      }
      if ((found = match(/^\/v1\/accounts\/([^/]+)\/portfolio$/)) && method === "GET") {
        const portfolio = state.portfolios[found[1]!];
        return portfolio ? json({ ...portfolio, as_of: new Date().toISOString() }) : problem(404, "NOT_FOUND", "No portfolio");
      }
      if (path === "/v1/orders" && method === "GET") {
        const account = url.searchParams.get("account_id");
        const wanted = url.searchParams.get("state");
        return json({ items: state.orders.filter((item) => (!account || item.account_id === account) && (!wanted || item.state === wanted)) } satisfies S["OrderPage"]);
      }
      // Judged as the risk service does: one limit on the size of an order, set by the test.
      const judge = (input: S["OrderRequest"]): S["OrderPreview"] => {
        const price = Number(input.limit_price ?? "2950.35");
        const notional = (price * Number(input.quantity)).toFixed(2);
        const fits = Number(notional) <= state.maxOrderNotional;
        return {
          estimated_notional: { amount: notional, currency: "INR" },
          estimated_costs: { currency: "INR", brokerage: "7.35", exchange_fees: "0.80", taxes: "0", total: "8.15", fee_schedule_version: "paper-v1" },
          margin: {
            required_by_order: { amount: (Number(notional) / 2).toFixed(2), currency: "INR" },
            required_in_total: { amount: (Number(notional) / 2).toFixed(2), currency: "INR" },
            equity: { amount: "500000.00", currency: "INR" },
            left: { amount: (500000 - Number(notional) / 2).toFixed(2), currency: "INR" },
            leverage_after: "0.1",
            max_leverage: "2",
            simulated: true,
          },
          contract: state.contractRisk,
          risk_checks: [
            { check: "kill_switch", passed: true },
            { check: "max_order_notional", passed: fits, limit: String(state.maxOrderNotional), observed: notional },
          ],
          would_be_accepted: fits,
          reason_codes: [fits ? "OK" : "RISK_LIMIT"],
          quote_stale: false,
          sharing_notice: state.sharingNotice,
          mode: "PAPER",
          simulated: true,
        };
      };
      if (path === "/v1/orders/preview" && method === "POST") return json(judge(body as S["OrderRequest"]));
      if (path === "/v1/rebalances/proposal" && method === "POST") {
        const input = body as S["RebalanceRequest"];
        return json({
          account_id: input.account_id,
          mandate_id: input.mandate_id,
          capital: input.capital ?? { amount: "50000", currency: "INR" },
          unallocated_pct: "40",
          lines: state.rebalance,
          sharing_notice: state.sharingNotice,
          as_of: T0,
          mode: "PAPER",
          simulated: true,
        } satisfies S["RebalanceProposal"]);
      }
      if (path === "/v1/orders" && method === "POST") {
        const input = body as S["OrderRequest"];
        const placed = order(judge(input).would_be_accepted ? "WORKING" : "RISK_REJECTED", input.side, input.quantity, "0");
        placed.account_id = input.account_id;
        Object.assign(placed.intent, input);
        placed.remaining_quantity = input.quantity;
        state.orders.unshift(placed);
        return remember(placed, 202);
      }
      if ((found = match(/^\/v1\/orders\/([^/]+)(?:\/(cancel|replace))?$/))) {
        const current = state.orders.find((item) => item.order_id === found![1]);
        if (!current) return problem(404, "NOT_FOUND", "Order not found");
        if (method === "GET") return json(current);
        if (found[2] === "cancel") {
          current.state = "CANCEL_PENDING";
          return remember({ ...current }, 202);
        }
        const change = body as S["OrderReplace"];
        const next = order("WORKING", current.intent.side, change.quantity ?? current.intent.quantity, "0");
        next.intent.limit_price = change.limit_price ?? current.intent.limit_price ?? null;
        next.remaining_quantity = next.intent.quantity;
        current.state = "CANCELED";
        state.orders.unshift(next);
        return remember(next, 202);
      }
      if ((found = match(/^\/v1\/decisions\/([^/]+)\/(passport|timeline)$/)) && method === "GET") {
        const decision = state.decisions[found[1]!];
        return decision ? json(decision[found[2] as "passport" | "timeline"]) : problem(404, "NOT_FOUND", "Decision not found");
      }
      if ((found = match(/^\/v1\/decisions\/([^/]+)\/exports$/)) && method === "POST") {
        const queued: S["PassportExport"] = { export_id: id("exp"), decision_id: found[1]!, status: "QUEUED", created_at: T0 };
        state.exports.push({ ...queued, status: "READY", expires_at: "2027-01-24T09:15:00Z", download_urls: Object.fromEntries((body as S["PassportExportRequest"]).formats.map((name) => [name, `/v1/exports/${queued.export_id}/files/${name}`])) });
        return remember(queued, 202);
      }
      if ((found = match(/^\/v1\/exports\/([^/]+)$/)) && method === "GET") {
        const ready = state.exports.find((item) => item.export_id === found![1]);
        return ready ? json(ready) : problem(404, "NOT_FOUND", "Export not found");
      }
      if ((found = match(/^\/v1\/exports\/([^/]+)\/files\/JSON_MANIFEST$/)) && method === "GET") {
        const ready = state.exports.find((item) => item.export_id === found![1])!;
        const { events } = state.decisions[ready.decision_id]!.timeline;
        return json({ manifest_version: 1, decision_id: ready.decision_id, events, head_hash: events.at(-1)!.event_hash, signing_key_id: "key-1", signature: "c2ln", exported_at: T0 } satisfies S["PassportManifest"]);
      }
      if (path === "/v1/passport/verify" && method === "POST") return json(state.verification);
      if (path === "/v1/bot-track-record" && method === "GET") {
        const pass_mark = { version: "bot-pass-mark@1", min_days: 30, min_trades: 100, bots_compared: 0, text: "" };
        return json(state.botTrackRecord ?? ({ available: false, items: [], never_started: 0, pass_mark, statement: "", simulated: true } satisfies S["BotTrackRecord"]));
      }
      if (path === "/v1/bots" && method === "GET") {
        const account = url.searchParams.get("account_id");
        const found = state.bots.filter((item) => !account || item.account_id === account);
        const from = Number(url.searchParams.get("cursor") ?? 0);
        const to = from + Number(url.searchParams.get("limit") ?? 50);
        return json({ items: found.slice(from, to), next_cursor: to < found.length ? String(to) : null } satisfies S["BotPage"]);
      }
      if (path === "/v1/bots" && method === "POST") {
        const input = body as S["BotCreate"];
        const owner = state.strategies.find((item) => item.versions.some((v) => v.strategy_version_id === input.strategy_version_id));
        const capital = (input.parameters as { capital: S["Money"] }).capital;
        const bot: S["Bot"] = {
          ...input,
          bot_id: id("bot"),
          kind: owner?.kind ?? "CUSTOM_RULES",
          state: "STOPPED",
          capital,
          cash: capital,
          fees_paid: { amount: "0", currency: capital.currency },
          realized_pnl: { amount: "0", currency: capital.currency },
          holdings: [],
          recent_activity: [],
          created_at: T0,
          mode: "PAPER",
          simulated: true,
        };
        state.bots.unshift(bot);
        return remember(bot, 201);
      }
      if ((found = match(/^\/v1\/bots\/([^/]+)(?:\/(start|pause|resume|stop))?$/))) {
        const bot = state.bots.find((item) => item.bot_id === found![1]);
        if (!bot) return problem(404, "NOT_FOUND", "Bot not found");
        if (!found[2]) return json(bot);
        bot.state = found[2] === "stop" ? "STOPPED" : found[2] === "pause" ? "PAUSED" : "RUNNING";
        bot.state_reason = { start: "Started by a person.", resume: "Resumed by a person.", pause: "Paused by a person.", stop: "Stopped by a person." }[found[2]]!;
        return remember({ ...bot }, 200);
      }
      if ((found = match(/^\/v1\/strategy-versions\/([^/]+)$/)) && method === "GET") {
        for (const item of state.strategies) {
          const version = item.versions.find((v) => v.strategy_version_id === found![1]);
          if (version) return json({ strategy_id: item.strategy_id, name: item.name, kind: item.kind, status: item.status, version, summary: `Version ${version.version} buys when the fast average crosses above the slow one.`, code: `# code of version ${version.version}` } satisfies S["StrategyVersionDetail"]);
        }
        return problem(404, "NOT_FOUND", "Strategy version not found");
      }
      if (path === "/v1/assistant/next-steps" && method === "GET") {
        return json({
          account_id: url.searchParams.get("account_id"), items: state.nextSteps, complete: state.nextStepsComplete, checked_at: T0, simulated: true,
        } satisfies S["NextStepList"]);
      }
      if ((found = match(/^\/v1\/risk\/policies\/([^/]+)\/suggestion$/)) && method === "GET") {
        const inr = (amount: string) => ({ amount, currency: "INR" });
        return json({
          account_id: found[1]!,
          limits: {
            max_order_notional: inr(url.searchParams.get("amount") ?? "100000"), max_position_notional: inr("200000"), max_gross_exposure: inr("1000000"),
            max_daily_loss: inr("20000"), max_drawdown_pct: "10", max_leverage: "1",
          },
          equity: inr("1000000"), rules_version: "careful-limits@1", statement: "They are shares of what the account is worth now. They limit a loss and do not rule one out.", simulated: true,
        } satisfies S["RiskLimitsSuggestion"]);
      }
      if ((found = match(/^\/v1\/risk\/status\/([^/]+)$/))) {
        if (!state.riskStatus) return problem(404, "NOT_FOUND", "No limits are set");
        return json({
          account_id: found[1]!, state: "OK", unknown_reason: null, policy_version: 1, day_start: T0, time_zone: "Asia/Kolkata",
          day_start_equity: { amount: "1000000", currency: "INR" }, equity: { amount: "980000", currency: "INR" },
          day_pnl: { amount: "-20000", currency: "INR" }, daily_loss: { amount: "20000", currency: "INR" }, max_daily_loss: { amount: "25000", currency: "INR" },
          drawdown_pct: "2.0", max_drawdown_pct: "10", as_of: T0, simulated: true,
          ...state.riskStatus,
        } satisfies S["RiskStatus"]);
      }
      if ((found = match(/^\/v1\/risk\/pauses\/([^/]+)$/))) {
        if (!state.riskStatus) return problem(404, "NOT_FOUND", "No limits are set");
        return json({
          account_id: found[1]!, losing_streak: 1, max_losing_streak: 5, max_volatility_ratio: "4", paused_until: null, as_of: T0, simulated: true,
          ...state.riskPauses,
        } satisfies S["RiskPauses"]);
      }
      if ((found = match(/^\/v1\/risk\/policies\/([^/]+)$/))) {
        const current = state.policies[found[1]!];
        if (method === "GET") return current ? json(current) : problem(404, "NOT_FOUND", "Risk policy not found");
        if (request.headers.get("if-match") !== `"${current?.version ?? 0}"`) {
          return problem(412, "PRECONDITION_FAILED", "Changed", { detail: "Someone else changed this first. Read it again." });
        }
        const { max_losing_streak, max_volatility_ratio, budgets = current?.budgets, ...limits } = body as S["RiskLimits"];
        const policy: S["RiskPolicy"] = {
          policy_id: id("rpl"),
          account_id: found[1]!,
          version: (current?.version ?? 0) + 1,
          limits,
          pauses: { ...(max_losing_streak ? { max_losing_streak } : {}), ...(max_volatility_ratio ? { max_volatility_ratio } : {}) },
          ...(budgets && Object.keys(budgets).length ? { budgets } : {}),
          effective_from: new Date().toISOString(),
          created_by: IDS.user,
        };
        state.policies[found[1]!] = policy;
        return remember(policy, 200);
      }
      if (path === "/v1/tca/summary" && method === "GET") {
        const account = url.searchParams.get("account_id") ?? "";
        return json(
          state.costSummaries[account] ??
            ({ account_id: account, cohorts: [], denominator_policy: "Every order is counted.", orders: 0, totals: [], simulated: true } satisfies S["TcaSummary"]),
        );
      }
      if (path === "/v1/tca/orders" && method === "GET") {
        return json({ items: state.costReports[url.searchParams.get("account_id") ?? ""] ?? [] } satisfies S["TcaReportPage"]);
      }
      if (path === "/v1/markets/watchlists" && method === "GET") return json({ items: state.watchlists } satisfies S["WatchlistList"]);
      if (path === "/v1/markets/watchlists" && method === "POST") {
        const input = body as S["WatchlistInput"];
        const list: S["Watchlist"] = { watchlist_id: id("wls"), name: input.name, instrument_ids: input.instrument_ids ?? [], version: 1, created_at: T0, updated_at: T0 };
        state.watchlists.push(list);
        return remember(list, 201);
      }
      if ((found = match(/^\/v1\/markets\/watchlists\/([^/]+)$/)) && method !== "GET") {
        const index = state.watchlists.findIndex((item) => item.watchlist_id === found![1]);
        const list = state.watchlists[index];
        if (!list) return problem(404, "NOT_FOUND", "Watchlist not found");
        if (method === "DELETE") {
          state.watchlists.splice(index, 1);
          return remember(null, 204);
        }
        if (request.headers.get("if-match") !== `"${list.version}"`) return problem(412, "PRECONDITION_FAILED", "The list was changed meanwhile");
        const input = body as S["WatchlistInput"];
        const next: S["Watchlist"] = { ...list, name: input.name, instrument_ids: input.instrument_ids ?? [], version: list.version + 1 };
        state.watchlists[index] = next;
        return remember(next, 200);
      }
      if (path === "/v1/markets/corporate-actions" && method === "GET") {
        const wanted = url.searchParams.get("instrument_id");
        return json({ items: state.corporateActions.filter((item) => item.instrument_id === wanted) } satisfies S["CorporateActionList"]);
      }
      if (path === "/v1/markets/corporate-actions" && method === "POST") {
        const action: S["CorporateAction"] = {
          ...(body as S["CorporateActionInput"]),
          corporate_action_id: id("cact"),
          factor_numerator: 1,
          factor_denominator: 1,
          currency: "INR",
          origin: "USER_RECORDED",
          data_source: "USER_HISTORY",
          simulated: false,
          recorded_at: T0,
        };
        state.corporateActions.push(action);
        return remember(action, 201);
      }
      if ((found = match(/^\/v1\/markets\/corporate-actions\/([^/]+)$/)) && method === "DELETE") {
        const index = state.corporateActions.findIndex((item) => item.corporate_action_id === found![1]);
        if (index < 0) return problem(404, "NOT_FOUND", "Corporate action not found");
        state.corporateActions.splice(index, 1);
        return remember(null, 204);
      }
      if (path === "/v1/markets/price-alerts" && method === "GET") return json({ items: state.priceAlerts } satisfies S["PriceAlertPage"]);
      if (path === "/v1/markets/price-alerts" && method === "POST") {
        const alert: S["PriceAlert"] = {
          ...(body as S["PriceAlertInput"]),
          price_alert_id: id("pal"),
          user_id: IDS.user,
          symbol: "RELIANCE",
          venue: "NSE",
          currency: "INR",
          status: "ACTIVE",
          created_at: T0,
          data_source: "SYNTHETIC",
          simulated: true,
        };
        state.priceAlerts.unshift(alert);
        return remember(alert, 201);
      }
      if ((found = match(/^\/v1\/markets\/price-alerts\/([^/]+)(\/rearm)?$/)) && method !== "GET") {
        const index = state.priceAlerts.findIndex((item) => item.price_alert_id === found![1]);
        const alert = state.priceAlerts[index];
        if (!alert) return problem(404, "NOT_FOUND", "Price alert not found");
        if (!found[2]) {
          state.priceAlerts.splice(index, 1);
          return remember(null, 204);
        }
        const armed: S["PriceAlert"] = { ...alert, status: "ACTIVE", triggered_at: null, triggered_price: null, expires_at: null };
        state.priceAlerts[index] = armed;
        return remember(armed, 200);
      }
      if (path === "/v1/eligibility" && method === "GET") {
        const rule = (mode: S["ExecutionMode"], prices: S["PriceKind"], allowed: boolean, explanation: string, needs: string[]): S["EligibilityRule"] => ({
          asset_class: "EQUITY", mode, prices, allowed, reason_code: allowed ? null : "NOT_CONFIRMED", explanation, legal_review: "UNCONFIRMED", needs,
        });
        return json({
          version: 1,
          legal_review: "UNCONFIRMED",
          items: [
            rule("PAPER", "GENERATED", true, "Simulated orders at generated prices.", ["A lawyer's confirmation."]),
            rule("ASSISTED", "REAL", false, "Orders with real money are not possible.", ["Broker approval."]),
            rule("AUTONOMOUS", "REAL", false, "Orders with real money are not possible.", ["Broker approval."]),
          ],
        } satisfies S["EligibilityMatrix"]);
      }
      if (path === "/v1/usage" && method === "GET") {
        return json({
          from: url.searchParams.get("from")!, to: url.searchParams.get("to")!,
          days: [{ day: "2026-12-24", meter: "FILLS", quantity: 1200 }],
          totals: [{ meter: "ORDER_CHECKS", quantity: 0 }, { meter: "FILLS", quantity: 1200 }],
        } satisfies S["Usage"]);
      }
      if (path === "/v1/assistant/agents" && method === "GET") {
        const agent = (agent_id: S["AssistantAgentId"], subject: S["AssistantSubjectKind"]): S["AssistantAgent"] => ({
          agent_id, subject, version: "1", purpose: "", reads: [], statement_kinds: [], data_classification: "CONFIDENTIAL",
          timeout_seconds: 20, max_input_tokens: 24000, max_output_tokens: 2000, can_change_state: false,
        });
        return json({
          status: state.assistant.status,
          items: [agent("ORCHESTRATOR", "ACCOUNT"), agent("PRODUCT_SPECIALIST", "INSTRUMENT"), agent("RISK_ASSISTANT", "ACCOUNT"), agent("SUPPORT_EXPLAINER", "DECISION")],
        } satisfies S["AssistantAgentList"]);
      }
      if (path === "/v1/assistant/usage" && method === "GET") {
        return json({ month: "2026-12", runs: 4, input_tokens: 0, output_tokens: 0, token_limit: 2000000, tokens_remaining: 2000000, external_calls_enabled: false } satisfies S["AssistantUsage"]);
      }
      if (path === "/v1/assistant/runs" && method === "POST") {
        const run: S["AssistantRun"] = {
          ...(body as S["AssistantRunRequest"]),
          run_id: id("run"), agent_version: "1", status: "COMPLETED", statements: [], sources: [], withheld: [], absences: [],
          injection_suspected: false, provider: "RULES", model: "agent rules", usage: { input_tokens: 0, output_tokens: 0 },
          trace: { trace_id: "t", prompt_sha256: "a".repeat(64), latency_ms: 1 }, requested_by: IDS.user, created_at: T0,
          notice: "Statements about records. Not advice.", simulated: true,
          ...state.assistant.run,
        };
        return remember(run, 201);
      }
      if (match(/^\/v1\/accounts\/([^/]+)\/reconciliations$/) && method === "GET") {
        return json({ items: state.reconciliations.filter((item) => item.order_id === url.searchParams.get("order_id")) } satisfies S["OrderReconciliationPage"]);
      }
      if ((found = match(/^\/v1\/accounts\/([^/]+)\/trade-checkup$/)) && method === "GET") {
        state.checkupAsked.push(url.searchParams.get("from") ?? "");
        return json({
          account_id: found[1]!, orders: 0, results: [], minimum_cases: 10, method: ["A closed trade is one order that closed something."],
          left_out: { sales_without_purchase: 0, open_positions: 0, ended_contracts: 0, orders_without_time: 0 },
          notice: "It is not advice.", absences: [], simulated: false, ...state.checkup,
        } satisfies S["TradeCheckup"]);
      }
      if (match(/^\/v1\/accounts\/([^/]+)\/settlements$/) && method === "GET") {
        const wanted = url.searchParams.get("status");
        return json({ items: state.settlements.filter((item) => !wanted || item.status === wanted) } satisfies S["SettlementPage"]);
      }
      if (match(/^\/v1\/accounts\/([^/]+)\/external-activity$/) && method === "GET") {
        const wanted = url.searchParams.get("status");
        return json({ items: state.outsideActivity.filter((item) => !wanted || item.status === wanted) } satisfies S["ExternalActivityPage"]);
      }
      if ((found = match(/^\/v1\/accounts\/([^/]+)\/statement-reconciliations\/([^/]+)$/)) && method === "GET") {
        const one = state.statements.find((item) => item.statement_reconciliation_id === found![2]);
        return one ? json(one) : problem(404, "NOT_FOUND", "Statement comparison not found");
      }
      if (match(/^\/v1\/accounts\/([^/]+)\/statement-reconciliations$/) && method === "GET") {
        return json({ items: state.statements } satisfies S["StatementReconciliationPage"]);
      }
      if ((found = match(/^\/v1\/accounts\/([^/]+)\/statement-reconciliations$/)) && method === "POST") {
        const given = body as S["VenueStatement"];
        const result: S["StatementReconciliation"] = {
          statement_reconciliation_id: id("rec"), account_id: found[1]!, venue: given.venue, origin: given.origin, period_start: given.period_start, period_end: given.period_end,
          statement_sha256: "a".repeat(64), status: "RECONCILED", compared: ["TRADES", ...(given.positions ? ["POSITIONS" as const] : []), ...(given.cash ? ["CASH" as const] : [])],
          statement_trades: given.trades.length, ledger_trades: 0, matched_trades: 0, breaks: [], reconciled_at: T0, simulated: given.origin === "SIMULATED",
        };
        state.statements.unshift(result);
        return remember(result, 201);
      }
      if (match(/^\/v1\/accounts\/([^/]+)\/fx-rates$/) && method === "GET") return json({ items: state.fxRates } satisfies S["FxRatePage"]);
      if ((found = match(/^\/v1\/accounts\/([^/]+)\/fx-rates$/)) && method === "POST") {
        const base = state.portfolios[found[1]!]!.base_currency;
        const rate: S["FxRate"] = { ...(body as S["FxRateDraft"]), fx_rate_id: id("fxr"), account_id: found[1]!, to_currency: base, recorded_at: T0 };
        state.fxRates.unshift(rate);
        return remember(rate, 201);
      }
      if (path === "/v1/journal/notes" && method === "GET") {
        const query = url.searchParams;
        const items = state.notes.filter(
          (item) =>
            item.account_id === query.get("account_id") &&
            (!query.get("order_id") || item.order_id === query.get("order_id")) &&
            (!query.get("tag") || item.tags.includes(query.get("tag")!)),
        );
        return json({ items } satisfies S["JournalNotePage"]);
      }
      if (path === "/v1/journal/notes" && method === "POST") {
        const note: S["JournalNote"] = {
          tags: [],
          ...(body as S["JournalNoteDraft"]),
          note_id: id("nte"),
          author_id: IDS.user,
          created_at: T0,
          updated_at: T0,
          version: 1,
          simulated: true,
        };
        state.notes.unshift(note);
        return remember(note, 201);
      }
      if ((found = match(/^\/v1\/journal\/notes\/([^/]+)$/)) && method !== "GET") {
        const index = state.notes.findIndex((item) => item.note_id === found![1]);
        const note = state.notes[index];
        if (!note) return problem(404, "NOT_FOUND", "Note not found");
        if (request.headers.get("if-match") !== `"${note.version}"`) return problem(412, "PRECONDITION_FAILED", "The note was changed meanwhile");
        if (method === "DELETE") {
          state.notes.splice(index, 1);
          return remember(null, 204);
        }
        const changed: S["JournalNote"] = { ...note, ...(body as S["JournalNoteChange"]), version: note.version + 1 };
        state.notes[index] = changed;
        return remember(changed, 200);
      }
      if (path === "/v1/price-notices" && method === "GET") {
        const wanted = url.searchParams.get("status");
        return json({
          items: state.notices.filter((item) => !wanted || item.status === wanted),
          unacknowledged_count: state.notices.filter((item) => item.status === "OPEN").length,
        } satisfies S["PriceNoticePage"]);
      }
      if ((found = match(/^\/v1\/price-notices\/([^/]+)\/acknowledge$/)) && method === "POST") {
        const index = state.notices.findIndex((item) => item.notice_id === found![1]);
        const notice = state.notices[index];
        if (!notice) return problem(404, "NOT_FOUND", "Notice not found");
        const seen: S["PriceNotice"] = { ...notice, status: "RESOLVED", acknowledged_at: T0 };
        state.notices[index] = seen;
        return remember(seen, 200);
      }
      if (path === "/v1/account-notices" && method === "GET") {
        const wanted = url.searchParams.get("status");
        return json({
          items: state.accountNotices.filter((item) => !wanted || item.status === wanted),
          unacknowledged_count: state.accountNotices.filter((item) => item.status === "OPEN" && !item.acknowledged_at).length,
        } satisfies S["AccountNoticePage"]);
      }
      if ((found = match(/^\/v1\/account-notices\/([^/]+)\/acknowledge$/)) && method === "POST") {
        const index = state.accountNotices.findIndex((item) => item.notice_id === found![1]);
        const notice = state.accountNotices[index];
        if (!notice) return problem(404, "NOT_FOUND", "Notice not found");
        const seen: S["AccountNotice"] = { ...notice, acknowledged_at: T0 };
        state.accountNotices[index] = seen;
        return remember(seen, 200);
      }
      if (path === "/v1/alerts" && method === "GET") {
        const wanted = url.searchParams.get("status");
        const open = state.alerts.filter((item) => item.status === "OPEN");
        return json({
          items: state.alerts.filter((item) => !wanted || item.status === wanted),
          open_count: open.length,
          unacknowledged_count: open.filter((item) => !item.acknowledged_at).length,
        } satisfies S["AlertPage"]);
      }
      if ((found = match(/^\/v1\/alerts\/([^/]+)\/acknowledge$/)) && method === "POST") {
        const index = state.alerts.findIndex((item) => item.alert_id === found![1]);
        const alert = state.alerts[index];
        if (!alert) return problem(404, "NOT_FOUND", "Alert not found");
        // As the service does: a halt or an unknown order stays open until the condition ends.
        const ends = alert.kind === "RISK_REJECTED" || alert.kind === "STALE_DATA";
        const seen: S["Alert"] = { ...alert, acknowledged_at: T0, acknowledged_by: IDS.user, ...(ends ? { status: "RESOLVED", resolved_at: T0 } : {}) };
        state.alerts[index] = seen;
        return remember(seen, 200);
      }
      if (path === "/v1/replays" && method === "POST") {
        const input = body as S["ReplayRequest"];
        const job: S["ScenarioJob"] = {
          replay_id: id("rpl"),
          decision_id: input.decision_id,
          replay_type: input.replay_type,
          status: "MATCHED",
          input_manifest_hash: "d".repeat(64),
          detail: "The same inputs give the same decision.",
          differences: [],
          created_at: T0,
          simulated: true,
          ...state.replay,
        };
        return remember(job, 202);
      }
      if (path === "/v1/signal-sources" && method === "GET") return json({ items: state.signalSources } satisfies S["SignalSourceList"]);
      if (path === "/v1/signals" && method === "GET") {
        const source = url.searchParams.get("source_id");
        return json({ items: state.signals.filter((item) => item.source_id === source) } satisfies S["SignalReceiptList"]);
      }
      if (path === "/v1/signal-sources" && method === "POST") {
        const input = body as S["SignalSourceCreate"];
        const made: S["SignalSource"] = {
          source_id: id("sgs"),
          kind: "SIGNED_PROGRAM",
          name: input.name,
          account_id: input.account_id,
          status: "ACTIVE",
          strategies: input.strategies,
          instruments: input.instrument_ids.map((instrument_id) => ({ instrument_id, symbol: "RELIANCE", venue: "SIM" })),
          max_quantity: input.max_quantity,
          max_per_minute: input.max_per_minute ?? 10,
          keys: [{ key_id: id("sgk"), public_key: input.public_key, created_at: T0, ends_at: null }],
          created_by: IDS.user,
          created_at: T0,
          revoked_at: null,
        };
        state.signalSources.unshift(made);
        return remember(made, 201);
      }
      if (path === "/v1/signal-sources/tradingview" && method === "POST") {
        const input = body as S["TradingViewSourceCreate"];
        const made: S["SignalSource"] = {
          source_id: id("sgs"),
          kind: "TRADINGVIEW",
          name: input.name,
          account_id: input.account_id,
          status: "ACTIVE",
          strategies: [{ strategy_ref: "tradingview", strategy_version_id: input.strategy_version_id }],
          instruments: input.instruments.map((item) => ({ ...item, symbol: "RELIANCE", venue: "SIM" })),
          max_quantity: input.max_quantity,
          max_per_minute: input.max_per_minute ?? 10,
          keys: [],
          created_by: IDS.user,
          created_at: T0,
          revoked_at: null,
        };
        state.signalSources.unshift(made);
        return remember({ source: made, token: "secret-of-the-source" } satisfies S["TradingViewSourceIssued"], 201);
      }
      if ((found = match(/^\/v1\/signal-sources\/([^/]+)\/(keys|revoke)$/)) && method === "POST") {
        const [, sourceId, change] = found;
        const index = state.signalSources.findIndex((item) => item.source_id === sourceId);
        const source = state.signalSources[index]!;
        const next: S["SignalSource"] =
          change === "revoke"
            ? { ...source, status: "REVOKED", revoked_at: T0, keys: source.keys.map((item) => ({ ...item, ends_at: T0 })) }
            : {
                ...source,
                keys: [
                  { key_id: id("sgk"), public_key: (body as S["SignalKeyCreate"]).public_key, created_at: T0, ends_at: null },
                  ...source.keys.map((item) => ({ ...item, ends_at: T0 })),
                ],
              };
        state.signalSources[index] = next;
        return remember(next, change === "revoke" ? 200 : 201);
      }
      if (path === "/v1/reports" && method === "GET") return json({ items: state.reports } satisfies S["ReportPage"]);
      if (path === "/v1/reports" && method === "POST") {
        const input = body as S["ReportRequest"];
        const reportId = id("rpt");
        const report: S["Report"] = {
          report_id: reportId,
          kind: input.kind,
          format: input.format,
          account_id: input.account_id ?? IDS.paper,
          from: input.from ?? null,
          to: input.to ?? null,
          row_count: 3,
          status: "READY",
          download_url: `/v1/reports/${reportId}/content`,
          created_at: T0,
          simulated: true,
        };
        state.reports.unshift(report);
        return remember(report, 202);
      }
      if (path === "/v1/opportunities" && method === "GET") {
        const account = url.searchParams.get("account_id");
        const code = url.searchParams.get("decision_code");
        const items = state.opportunities.map((item) => item.candidate).filter((item) => item.account_scope === account && (!code || item.decision_code === code));
        return json({ items } satisfies S["OpportunityPage"]);
      }
      if ((found = match(/^\/v1\/opportunities\/([^/]+)\/evidence$/)) && method === "GET") {
        const evidence = state.opportunities.find((item) => item.candidate.candidate_id === found![1]);
        return evidence ? json(evidence) : problem(404, "NOT_FOUND", "Opportunity not found");
      }
      if ((found = match(/^\/v1\/opportunities\/([^/]+)\/snapshot$/)) && method === "GET") {
        const snapshot = state.snapshots[found[1]!];
        return snapshot ? json(snapshot) : problem(404, "NOT_FOUND", "A frozen copy for this opportunity not found");
      }
      if (path === "/v1/strategy-templates" && method === "GET") return json({ items: state.templates, markets: MARKETS, objectives: OBJECTIVES } satisfies S["StrategyTemplateList"]);
      if (path === "/v1/cost-models" && method === "GET") return json({ items: state.costModels } satisfies S["CostModelList"]);
      if (path === "/v1/strategies/preview" && method === "POST") {
        const input = body as S["StrategyPreviewRequest"];
        return json({
          valid: true,
          kind: input.kind ?? "TREND_FOLLOWING",
          spec: { ...(input.spec ?? { params: {} }), ...(input.goal ? { goal: input.goal } : {}) },
          goal: input.goal ?? null,
          summary: "Buy when the fast average crosses above the slow one.",
          issues: [],
          understood: [],
          not_understood: [],
          drafted_by: "client",
          ...state.preview,
        } satisfies S["StrategyPreview"]);
      }
      if (path === "/v1/strategies" && method === "GET") return json({ items: state.strategies } satisfies S["StrategyPage"]);
      if (path === "/v1/strategies" && method === "POST") {
        const input = body as S["StrategyCreate"];
        const strategy: S["Strategy"] = {
          strategy_id: id("stg"),
          tenant_id: IDS.tenant,
          name: input.name,
          kind: input.kind,
          status: "DRAFT",
          created_by: IDS.user,
          created_at: T0,
          draft_spec: input.spec ?? null,
          summary: "Buy when the fast average crosses above the slow one.",
          versions: [],
        };
        state.strategies.unshift(strategy);
        return remember(strategy, 201);
      }
      if ((found = match(/^\/v1\/strategy-versions\/([^/]+)\/decision$/)) && method === "POST") {
        const input = body as S["StrategyVersionDecision"];
        const strategy = state.strategies.find((item) => item.versions.some((v) => v.strategy_version_id === found![1]));
        const version = strategy?.versions.find((v) => v.strategy_version_id === found![1]);
        if (!strategy || !version) return problem(404, "NOT_FOUND", "Strategy version not found");
        const me = state.me.user.user_id;
        if (!state.me.membership.roles.includes("RETAIL_TRADER") && version.created_by === me) return problem(403, "FORBIDDEN", "A second person approves it.");
        if (input.spec_hash !== version.spec_hash) return problem(409, "CONFLICT", "The hash does not belong to this version.");
        const same = version.review?.status === (input.decision === "APPROVE" ? "APPROVED" : "REJECTED") && version.review.decided_by === me;
        if (same) return remember({ ...strategy }, 200); // the same decision sent again
        if (version.review) return problem(409, "CONFLICT", "This version was already decided.");
        version.review = {
          status: input.decision === "APPROVE" ? "APPROVED" : "REJECTED",
          spec_hash: version.spec_hash,
          decided_by: me,
          decided_at: T0,
          independent: version.created_by !== me,
          ...(input.note ? { note: input.note } : {}),
        };
        if (input.decision === "APPROVE") strategy.current_version_id = version.strategy_version_id;
        return remember(structuredClone(strategy), 200);
      }
      if ((found = match(/^\/v1\/strategies\/([^/]+)\/rollback$/)) && method === "POST") {
        const strategy = state.strategies.find((item) => item.strategy_id === found![1])!;
        const version = strategy.versions.find((v) => v.strategy_version_id === (body as S["StrategyRollback"]).strategy_version_id);
        if (version?.review?.status !== "APPROVED") return problem(409, "CONFLICT", "Only an approved version can be made current. This one was not approved.");
        strategy.current_version_id = version.strategy_version_id;
        return remember(structuredClone(strategy), 200);
      }
      if ((found = match(/^\/v1\/strategies\/([^/]+)(\/versions|\/suspend)?$/))) {
        const strategy = state.strategies.find((item) => item.strategy_id === found![1]);
        if (!strategy) return problem(404, "NOT_FOUND", "Strategy not found");
        if (!found[2]) return json(strategy);
        if (found[2] === "/suspend") {
          strategy.status = "SUSPENDED";
          return remember({ ...strategy }, 200);
        }
        const version: S["StrategyVersion"] = {
          strategy_version_id: id("stv"),
          strategy_id: strategy.strategy_id,
          version: strategy.versions.length + 1,
          spec: (body as S["StrategyVersionCreate"]).spec,
          spec_hash: "b".repeat(64),
          sdk_version: "1",
          created_by: IDS.user,
          created_at: T0,
        };
        strategy.versions = [...strategy.versions, version];
        strategy.draft_spec = version.spec;
        return remember(version, 201);
      }
      if (path === "/v1/research/evaluations" && method === "GET") {
        const strategy = url.searchParams.get("strategy_id");
        return json({ items: state.evaluations.filter((item) => item.strategy_id === strategy), simulated: true } satisfies S["ExperimentResultPage"]);
      }
      if (path === "/v1/research/evaluations" && method === "POST") {
        const protocol = body as S["ExperimentProtocol"];
        const owner = state.strategies.find((item) => item.versions.some((v) => v.strategy_version_id === protocol.strategy_version_id));
        if (!owner) return problem(404, "NOT_FOUND", "Strategy version not found");
        const evaluation: S["ExperimentResult"] = {
          evaluation_id: id("evl"),
          protocol,
          protocol_hash: "d".repeat(64),
          status: "REGISTERED",
          strategy_id: owner.strategy_id,
          registered_at: T0,
          earlier_evaluations: state.evaluations.length,
          simulated: true,
        };
        state.evaluations.unshift(evaluation);
        return remember(evaluation, 202);
      }
      if ((found = match(/^\/v1\/research\/evaluations\/([^/]+)$/)) && method === "GET") {
        const evaluation = state.evaluations.find((item) => item.evaluation_id === found![1]);
        return evaluation ? json(evaluation) : problem(404, "NOT_FOUND", "Evaluation not found");
      }
      if (/^\/v1\/strategies\/[^/]+\/versions\/compare$/.test(path) && method === "GET") {
        return state.comparison ? json(state.comparison) : problem(404, "NOT_FOUND", "Strategy version not found");
      }
      if (path === "/v1/backtests" && method === "GET") {
        const strategy = url.searchParams.get("strategy_id");
        return json({ items: state.backtests.filter((item) => item.strategy_id === strategy), simulated: true } satisfies S["BacktestPage"]);
      }
      if (path === "/v1/backtests" && method === "POST") {
        const input = body as S["BacktestRequest"];
        const tested = state.strategies.find((item) => item.versions.some((v) => v.strategy_version_id === input.strategy_version_id));
        if (!tested) return problem(404, "NOT_FOUND", "Strategy version not found");
        const test: S["Backtest"] = {
          backtest_id: id("bkt"),
          status: "QUEUED",
          request: input,
          strategy_id: tested.strategy_id,
          created_at: T0,
          simulated: true,
        };
        state.backtests.unshift(test);
        return remember(test, 202);
      }
      if ((found = match(/^\/v1\/backtests\/([^/]+)(\/equity-curve)?$/)) && method === "GET") {
        const answer = found[2] ? state.curves[found[1]!] : state.backtests.find((item) => item.backtest_id === found![1]);
        return answer ? json(answer) : problem(404, "NOT_FOUND", "Backtest not found");
      }
      if (path === "/v1/guided-start/plans" && method === "GET") {
        return json({
          items: state.guidedStarts.map((plan) => ({
            guided_start_id: plan.guided_start_id, status: plan.status, outcome: plan.outcome ?? null, created_at: plan.created_at, finished_at: plan.finished_at ?? null,
            strategy_version_ids: plan.candidates.filter((item) => item.backtest_id).map((item) => item.strategy_version_id),
            autopilot_status: plan.autopilot?.status ?? null, autopilot_ends_at: plan.autopilot?.ends_at ?? null, autopilot_may_buy: null, simulated: true,
          })),
        } satisfies S["GuidedStartList"]);
      }
      if (path === "/v1/guided-start/plans" && method === "POST") {
        if (!state.nextGuidedStart) return problem(503, "DEPENDENCY_UNAVAILABLE", "Temporarily unavailable");
        const plan: S["GuidedStartPlan"] = { ...structuredClone(state.nextGuidedStart), guided_start_id: id("gst"), request: body as S["GuidedStartRequest"] };
        state.guidedStarts.unshift(plan);
        return remember({ ...plan, status: "TESTING", outcome: null }, 202);
      }
      if ((found = match(/^\/v1\/guided-start\/plans\/([^/]+)$/)) && method === "GET") {
        const plan = state.guidedStarts.find((item) => item.guided_start_id === found![1]);
        return plan ? json(plan) : problem(404, "NOT_FOUND", "Guided start not found");
      }
      if ((found = match(/^\/v1\/guided-start\/plans\/([^/]+)\/autopilot(\/off)?$/)) && method === "POST") {
        const plan = state.guidedStarts.find((item) => item.guided_start_id === found![1]);
        if (!plan) return problem(404, "NOT_FOUND", "Guided start not found");
        if (found[2]) {
          if (!plan.autopilot) return problem(409, "CONFLICT", "This guided start has no autopilot.");
          const plain = "You turned the autopilot off. Its bots buy nothing more; each still sells what it holds by its own rules.";
          plan.autopilot = { ...plan.autopilot, status: "OFF", selected_candidate_id: null, practice: false, plain, turned_off_at: T0, changes: [{ at: T0, candidate_id: null, practice: false, plain, simulated: true }, ...plan.autopilot.changes] };
          return remember(structuredClone(plan), 200);
        }
        const allow = (body as S["GuidedAutopilotRequest"]).allow_practice;
        if (plan.autopilot) return plan.autopilot.status === "ON" && plan.autopilot.allow_practice === allow ? remember(structuredClone(plan), 200) : problem(409, "CONFLICT", "This guided start already has its autopilot.");
        const named = plan.suggested_candidate_id ?? (allow ? plan.practice_candidate_id : null) ?? null;
        const practice = named !== null && !plan.suggested_candidate_id;
        const plain = named === null ? "No strategy passes its test now, so nothing is bought." : practice ? "It trades simulated money as practice, as you allowed." : "It passes its test and may trade.";
        plan.autopilot = {
          status: "ON", allow_practice: allow, selected_candidate_id: named, practice, plain,
          turned_on_at: T0, ends_at: "2027-01-23T09:15:00Z", valid_until: "2026-12-27T09:15:00Z",
          checks_made: 0, results: [], changes: [{ at: T0, candidate_id: named, practice, plain, simulated: true }], simulated: true,
        };
        return remember(structuredClone(plan), 200);
      }
      if (path === "/v1/mandates" && method === "GET") {
        const account = url.searchParams.get("account_id");
        return json({ items: state.mandates.filter((item) => !account || item.account_id === account) } satisfies S["MandatePage"]);
      }
      if (path === "/v1/mandates" && method === "POST") {
        const terms = body as S["MandateCreate"];
        const mandate: S["Mandate"] = { mandate_id: id("mdt"), account_id: terms.account_id, version: 1, status: "PROPOSED", terms, proposed_by: IDS.user, created_at: T0 };
        state.mandates.unshift(mandate);
        return remember({ ...mandate }, 201);
      }
      if ((found = match(/^\/v1\/mandates\/([^/]+)\/(approve|revoke)$/)) && method === "POST") {
        const mandate = state.mandates.find((item) => item.mandate_id === found![1]);
        if (!mandate) return problem(404, "NOT_FOUND", "Mandate not found");
        mandate.status = found[2] === "approve" ? "APPROVED" : "REVOKED";
        return remember({ ...mandate }, 200);
      }
      if (path === "/v1/risk/halts" && method === "GET") return json({ items: state.halts } satisfies S["HaltPage"]);
      if (path === "/v1/risk/halts" && method === "POST") {
        const input = body as S["HaltCreate"];
        const open = state.orders.filter((item) => item.state === "WORKING" || item.state === "PARTIALLY_FILLED").length;
        const halt: S["Halt"] = {
          halt_id: id("hlt"),
          tenant_id: IDS.tenant,
          scope: input.scope,
          scope_id: input.scope_id ?? null,
          status: "ACTIVE",
          reason: input.reason,
          kill_epoch: state.halts.length + 1,
          created_by: IDS.user,
          created_at: new Date().toISOString(),
          open_orders_at_halt: open,
          cancel_requests_sent: input.cancel_open_orders === false ? 0 : open,
          unresolved_exposure: state.orders.some((item) => item.state === "UNKNOWN"),
        };
        state.halts.unshift(halt);
        return remember(halt, 201);
      }
      if ((found = match(/^\/v1\/risk\/halts\/([^/]+)\/resume$/)) && method === "POST") {
        const halt = state.halts.find((item) => item.halt_id === found![1]);
        if (!halt) return problem(404, "NOT_FOUND", "No such halt");
        const input = body as S["HaltResume"];
        if (!input.reconciliation_confirmed) return problem(409, "CONFLICT", "Reconcile first", { reason_codes: ["UNKNOWN_ORDER"] });
        halt.status = "RESUMED";
        halt.resumed_by = IDS.user;
        halt.resumed_at = new Date().toISOString();
        return remember(halt, 200);
      }
      if (path === "/v1/risk/events" && method === "GET") {
        const account = url.searchParams.get("account_id");
        return json({ items: state.riskDecisions.filter((item) => !account || item.account_id === account) } satisfies S["RiskDecisionPage"]);
      }
      if (path === "/v1/audit/events" && method === "GET") {
        const action = url.searchParams.get("action");
        const rows = state.audit.filter((item) => !action || item.action === action);
        const start = Number(url.searchParams.get("cursor") ?? "0");
        const limit = Number(url.searchParams.get("limit") ?? "50");
        const next = start + limit < rows.length ? String(start + limit) : null;
        return json({ items: rows.slice(start, start + limit), next_cursor: next } satisfies S["AuditEventPage"]);
      }
      if (path === "/v1/audit/integrity" && method === "GET") {
        return json({ intact: true, records_checked: state.audit.length, head_hash: "f".repeat(64) } satisfies S["AuditIntegrity"]);
      }
      const stepUpFirst = (): Response | null =>
        state.steppedUp ? null : problem(401, "MFA_REQUIRED", "Confirm it is you", { reason_codes: ["STEP_UP_REQUIRED"] });
      if (path === "/v1/auth/step-up" && method === "POST") {
        if ((body as S["StepUp"]).code !== CREDENTIALS.code) return problem(401, "UNAUTHENTICATED", "Wrong code");
        state.steppedUp = true;
        return json({ step_up_expires_in: 300 } satisfies S["StepUpResult"]);
      }
      if (path === "/v1/members" && method === "GET") return json({ items: state.members } satisfies S["MemberPage"]);
      if (path === "/v1/invitations" && method === "GET") return json({ items: state.invitations } satisfies S["InvitationList"]);
      if (path === "/v1/invitations" && method === "POST") {
        const refused = stepUpFirst();
        if (refused) return refused;
        const input = body as S["InvitationCreate"];
        const invitation = {
          invitation_id: id("inv"),
          email: input.email,
          roles: input.roles,
          status: "PENDING",
          created_at: T0,
          expires_at: T0,
        } as S["Invitation"];
        state.invitations.unshift(invitation);
        return remember({ invitation, invitation_token: "one-time-token" } satisfies S["InvitationIssued"], 201);
      }
      if ((found = match(/^\/v1\/invitations\/([^/]+)$/)) && method === "DELETE") {
        const invitation = state.invitations.find((item) => item.invitation_id === found![1]);
        if (invitation) invitation.status = "REVOKED";
        return remember(null, 204);
      }
      if ((found = match(/^\/v1\/members\/([^/]+)\/roles$/)) && method === "PUT") {
        const refused = stepUpFirst();
        if (refused) return refused;
        const member = state.members.find((item) => item.user.user_id === found![1]);
        if (!member) return problem(404, "NOT_FOUND", "No such member");
        const roles = (body as S["MemberRolesReplace"]).roles;
        if (roles.includes("RISK_OFFICER") && roles.includes("TRADER_OPERATOR")) {
          return problem(422, "VALIDATION_FAILED", "Request is not valid", {
            detail: "RISK_OFFICER and TRADER_OPERATOR cannot be held by the same person.",
            reason_codes: ["SEPARATION_OF_DUTIES"],
          });
        }
        member.roles = roles;
        return remember(member, 200);
      }
      if ((found = match(/^\/v1\/members\/([^/]+)$/)) && method === "DELETE") {
        const refused = stepUpFirst();
        if (refused) return refused;
        state.members = state.members.filter((item) => item.user.user_id !== found![1]);
        return remember(null, 204);
      }
      if (path === "/v1/me/product-analytics") {
        if (method === "PUT") {
          const choice = body as S["ProductAnalyticsChoice"];
          if (choice.notice_version !== state.productAnalytics.notice_version) return problem(409, "CONFLICT", "The notice has changed");
          state.productAnalytics = { ...state.productAnalytics, allowed: choice.allowed, decided_at: T0 };
        }
        return json(state.productAnalytics);
      }
      if (path === "/v1/me/email-alerts") {
        if (method === "PUT") state.emailAlerts = { ...state.emailAlerts, ...(body as S["EmailAlertsChoice"]) };
        return json(state.emailAlerts);
      }
      if (path === "/v1/me/email-alerts/code" && method === "POST") return json(state.emailAlerts);
      if (path === "/v1/me/email-alerts/confirm" && method === "POST") {
        if ((body as S["EmailCode"]).code !== "123456") return problem(422, "VALIDATION_FAILED", "This code is wrong or has expired.");
        state.emailAlerts = { ...state.emailAlerts, confirmed: true };
        return json(state.emailAlerts);
      }
      if (path === "/v1/product-events" && method === "POST") {
        return json({ counted: (body as S["ProductEvents"]).screens.length } satisfies S["ProductEventsResult"]);
      }
      if (path === "/v1/sessions" && method === "GET") return json({ items: state.sessions } satisfies S["SessionList"]);
      if ((found = match(/^\/v1\/sessions\/([^/]+)$/)) && method === "DELETE") {
        state.sessions = state.sessions.filter((item) => item.session_id !== found![1]);
        return remember(null, 204);
      }
      if ((found = match(/^\/v1\/markets\/instruments\/([^/]+)$/)) && method === "GET") {
        const instrument = state.instruments.find((item) => item.instrument_id === found![1]);
        return instrument ? json(instrument) : problem(404, "NOT_FOUND", "No such instrument");
      }
      if ((found = match(/^\/v1\/accounts\/([^/]+)\/positions$/)) && method === "GET") {
        return json({ items: state.positions[found[1]!] ?? [] } satisfies S["PositionPage"]);
      }
      if ((found = match(/^\/v1\/accounts\/([^/]+)\/ledger$/)) && method === "GET") {
        return json({ items: state.ledger[found[1]!] ?? [] } satisfies S["LedgerEntryPage"]);
      }
      if (path === "/v1/imports/columns" && method === "POST") return json(state.importColumns);
      if (path === "/v1/imports/upload-sessions" && method === "POST") {
        const token = id("upload");
        uploads.set(token, body as S["UploadAnnouncement"]);
        return json({ upload_token: token, expires_at: new Date(Date.now() + 900_000).toISOString() } satisfies S["UploadSession"], 201);
      }
      if (path === "/v1/imports" && method === "POST") {
        const announced = uploads.get(String(form?.get("upload_token")));
        if (!announced || announced.file_bytes !== (form?.get("file") as Blob).size) return problem(409, "CONFLICT", "This upload has ended or was used.");
        const file = form?.get("file");
        const account = state.accounts.find((item) => item.account_id === form?.get("account_id"));
        if (!account) return problem(403, "FORBIDDEN", "You do not have access to this account.");
        if (!(file instanceof Blob)) {
          return problem(422, "VALIDATION_FAILED", "Invalid", { errors: [{ field: "file", message: "must be a file" }] });
        }
        const job: S["ImportJob"] = {
          import_id: id("imp"),
          account_id: account.account_id,
          source: form!.get("source") as S["ImportSource"],
          source_sha256: "ab".repeat(32),
          source_confidence: "USER_IMPORTED",
          created_at: new Date().toISOString(),
          applied_at: null,
          ...(form!.get("mapping") ? { mapping: JSON.parse(form!.get("mapping") as string) as S["ImportMapping"] } : {}),
          ...state.nextImport,
        };
        state.imports.push(job);
        return remember(job, 201);
      }
      if ((found = match(/^\/v1\/imports\/([^/]+)\/confirm$/)) && method === "POST") {
        const index = state.imports.findIndex((item) => item.import_id === found![1]);
        const job = state.imports[index];
        if (!job) return problem(404, "NOT_FOUND", "No such import");
        if (job.status === "REJECTED") return problem(409, "CONFLICT", "This file was rejected and cannot be confirmed.");
        state.imports[index] = { ...job, status: "APPLIED", applied_at: new Date().toISOString() };
        return remember(state.imports[index], 200);
      }
      if (path === "/v1/markets/instruments" && method === "GET") {
        const q = (url.searchParams.get("q") ?? "").toLowerCase();
        const assetClass = url.searchParams.get("asset_class");
        const items = state.instruments.filter(
          (item) =>
            (!assetClass || item.asset_class === assetClass) &&
            (!q || item.symbol.toLowerCase().includes(q) || (item.name ?? "").toLowerCase().includes(q)),
        );
        return json({ items } satisfies S["InstrumentPage"]);
      }
      if (path === "/v1/markets/quotes" && method === "GET") {
        // One comma-separated value, as the contract says. A repeated parameter finds nothing.
        const wanted = (url.searchParams.get("instrument_ids") ?? "").split(",");
        return json({ items: state.quotes.filter((item) => wanted.includes(item.instrument_id)), served_at: state.servedAt } satisfies S["QuoteList"]);
      }
      if (path === "/v1/markets/candles/compare" && method === "GET") {
        return json({
          interval: url.searchParams.get("interval") as S["CandleInterval"],
          from: T0,
          to: T0,
          as_of: T0,
          series: url.searchParams.get("instrument_ids")!.split(",").map((instrument_id, index) => ({
            instrument_id, data_source: "SYNTHETIC", simulated: true, items: index === 0 ? state.candles : state.candles.slice(1),
            sharing_notice: index === 0 ? state.sharingNotice : null,
          })),
        } satisfies S["CandleSeriesSet"]);
      }
      if (path === "/v1/grid-suggestion" && method === "GET") {
        return json({
          rules_version: "grid-range@1",
          instrument_id: url.searchParams.get("instrument_id")!,
          interval: url.searchParams.get("interval") as S["CandleInterval"],
          as_of: T0,
          bars: 120,
          currency: "INR",
          suggested: true,
          grid: { lower: "2400.00", upper: "3000.00", levels: 13, order_amount: "8333.33" },
          lowest_step_pct: "1.69",
          highest_step_pct: "2.08",
          round_trip_cost_pct: "0.38",
          cost_model_id: "in-equity-delivery-v1",
          statement: "It describes the past and is not a forecast.",
          ...state.gridSuggestion,
        } satisfies S["GridSuggestion"]);
      }
      if (path === "/v1/market-context" && method === "GET") {
        const asked = url.searchParams.get("instrument_ids")!.split(",");
        return json({
          model_version: "market-context@2",
          interval: url.searchParams.get("interval") as S["CandleInterval"],
          as_of: T0,
          instruments: asked.map(regimeOf),
          correlations: [],
          events: [],
          event_feeds: [],
          statement: "Not a forecast.",
          ...state.marketContext,
        } satisfies S["MarketContext"]);
      }
      if (path === "/v1/markets/news" && method === "GET") return json(state.news);
      if (path === "/v1/markets/price-gap-watch" && method === "GET") {
        const off = { available: false, watch_only: true, looks: 0, asked_pct: "0.1", best_now: [], days: [], picks: [], removed_picks: 0, picks_full: false, statement: "" } satisfies S["PriceGapWatch"];
        return json(state.priceGapWatch ?? off);
      }
      if (/^\/v1\/markets\/instruments\/[^/]+\/option-chain$/.test(path) && method === "GET") {
        const none = { underlying_instrument_id: path.split("/")[4]!, expiries: [], rows: [], data_source: "SYNTHETIC", simulated: true } satisfies S["OptionChain"];
        return json(state.optionChain ?? none);
      }
      if (/^\/v1\/markets\/instruments\/[^/]+\/payoff$/.test(path) && method === "GET") {
        const none = { instrument_id: path.split("/")[4]!, currency: "INR", points: [], data_source: "SYNTHETIC", simulated: true } satisfies S["ContractPayoff"];
        return json(state.payoff ?? none);
      }
      if (path === "/v1/markets/candles" && method === "GET") {
        const instrument = state.instruments.find((item) => item.instrument_id === url.searchParams.get("instrument_id"));
        if (!instrument) return problem(404, "NOT_FOUND", "No such instrument");
        return json({
          instrument_id: instrument.instrument_id,
          interval: url.searchParams.get("interval") as S["CandleInterval"],
          data_source: instrument.data_source,
          items: instrument.instrument_id === IDS.instrument ? state.candles : [],
          sharing_notice: state.sharingNotice,
        } satisfies S["CandlePage"]);
      }
      return problem(404, "NOT_FOUND", `No fake for ${method} ${path}`);
    },
  };
  return api;
}
