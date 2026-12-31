import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_sdk/aadhi_sdk.dart' show Decimal, Rounding;

import 'api/backend.dart';

/// Every word the app shows, in one place, so the phone apps and the web app can keep the
/// same wording. The product name is never written here; it comes from the brand.
abstract final class Strings {
  static const signIn = 'Sign in';
  static const signOut = 'Sign out';
  static const home = 'Home';
  static const accounts = 'Accounts';
  static const markets = 'Markets';
  static const portfolio = 'Portfolio';
  static const settings = 'Settings';
  static const userGuide = 'User guide';
  static const userGuideHint = 'New here? How to start, step by step.';
  static const userGuideMissing = 'The guide could not be opened.';
  static const retry = 'Try again';
  static const unlock = 'Unlock';
  static const loadMore = 'Show more';

  static const paperOnly = 'Paper trading only';
  static const liveTradingOff = 'Live trading is off';
  static const liveTradingOffDetail =
      'Every order, fill and result in this app is simulated. No real order can be placed.';
  static const liveTradingOn = 'Live trading is on';

  static const email = 'Email';
  static const password = 'Password';
  static const next = 'Continue';
  static const startAgain = 'Start again';
  static const sessionEnded = 'Your session has ended. Sign in again.';
  static const byInvitation = 'Accounts are opened by invitation.';

  static const codeTitle = 'Enter your code';
  static const codeDetail = 'Open your authenticator app and enter the 6-digit code.';
  static const code = '6-digit code';
  static const useRecoveryCode = 'Use a recovery code instead';
  static const useAppCode = 'Use the authenticator app instead';
  static const recoveryCode = 'Recovery code';
  static const recoveryCodeDetail = 'Enter one of the recovery codes you saved. Each works once.';

  static const enrolTitle = 'Set up your authenticator app';
  static const enrolDetail =
      'Add a new account in an authenticator app with this key, then enter the 6-digit code it shows.';
  static const setupKey = 'Setup key';
  static const copy = 'Copy';
  static const copied = 'Copied';
  static const recoveryTitle = 'Save your recovery codes';
  static const recoveryDetail =
      'Each code signs you in once if you lose your authenticator app. They are shown only now. Keep them somewhere safe, not on this phone alone.';
  static const recoverySaved = 'I have saved these codes';

  static const lockedTitle = 'Locked';
  static const lockedDetail = 'Confirm it is you to open your accounts.';
  static const unlockReason = 'Unlock to open your accounts';
  static const appLock = 'App lock';
  static const appLockDetail = 'Ask for fingerprint, face or the phone passcode when the app opens.';
  static const appLockUnavailable = 'Set a screen lock on this phone to use app lock.';
  static const appLockOnReason = 'Confirm it is you to turn on app lock';
  static const appLockOffReason = 'Confirm it is you to turn off app lock';

  static const loadingProfile = 'Opening your workspace';
  static const workspace = 'Workspace';
  static const mode = 'Highest mode allowed';
  static const roles = 'Roles';
  static const whatIsAvailable = 'What is available';
  static const available = 'Available';
  static const notAvailableYet = 'Not available yet';
  static const nothingListed = 'The server listed nothing yet.';
  static const noAccounts = 'No accounts yet';
  static const noAccountsDetail = 'Paper and imported accounts will appear here.';
  static const searchInstruments = 'Search by symbol or name';
  static const noInstruments = 'No instruments found';
  static const noPrice = 'No price';
  static const stale = 'Stale';
  static const staleDetail = 'This price is older than the freshness limit. New orders are blocked until it is fresh.';
  static const lastPrice = 'Last price';
  static const bid = 'Bid';
  static const ask = 'Ask';
  static const volume = 'Volume';
  static const asOf = 'As of';
  static const priceSource = 'Price source';
  static const tradingRules = 'Trading rules';
  static const priceHistory = 'Price history';
  static const noPriceHistory = 'No price history for this period';
  static const noPriceHistoryDetail = 'The market may have been closed. Try a longer candle.';
  static const candleLength = 'Candle length';
  static const candleOpen = 'Open';
  static const candleHigh = 'High';
  static const candleLow = 'Low';
  static const candleClose = 'Close';
  static const candleUp = 'up';
  static const candleDown = 'down';
  static const lowestShown = 'Lowest shown';
  static const highestShown = 'Highest shown';
  static String candleInterval(api.CandleInterval interval) => switch (interval) {
    api.CandleInterval.n1m => '1 min',
    api.CandleInterval.n5m => '5 min',
    api.CandleInterval.n15m => '15 min',
    api.CandleInterval.n1h => '1 hour',
    api.CandleInterval.n1d => '1 day',
  };
  static String priceHistoryOf(String symbol, int candles) => 'Price history of $symbol. $candles candles.';
  static String candleSpoken(
    String at, {
    required String open,
    required String high,
    required String low,
    required String close,
    required String direction,
  }) => '$at. $candleOpen $open, $candleHigh $high, $candleLow $low, $candleClose $close, $direction.';
  static const tickSize = 'Tick size';
  static const lotSize = 'Lot size';
  static const minQuantity = 'Smallest quantity';
  static const calendar = 'Trading calendar';
  static const status = 'Status';
  static const account = 'Account';
  static const equity = 'Equity';
  static const cash = 'Cash';
  static const notTracked = 'Not tracked';
  static const netPnl = 'Net profit or loss';
  static const realisedPnl = 'Realised profit or loss';
  static const unrealisedPnl = 'Unrealised profit or loss';
  static const feesRecorded = 'Fees recorded';
  static const positionsCost = 'Cost of open positions';
  static const marketValue = 'Market value';
  static const noMarketValue = 'Market value is not shown for this account.';
  static const partialValuation = 'Some positions have no price. Totals cover only what could be valued.';
  static const openPositions = 'Open positions';
  static const noPositions = 'No open positions';
  static const quantity = 'Qty';
  static const averageCost = 'Avg';
  static const noLicensedPrice = 'No licensed price';
  static const noPriceYet = 'No price yet';
  static const trade = 'Trade';
  static const more = 'More';
  static const newOrder = 'New order';
  static const reviewTitle = 'Review your order';
  static const reviewOrder = 'Review order';
  static const nothingSentYet = 'Nothing is sent until you confirm on the next step.';
  static const instrument = 'Instrument';
  static const change = 'Change';
  static const sideLabel = 'Side';
  static const quantityLabel = 'Quantity';
  static const orderTypeLabel = 'Order type';
  static const stopPrice = 'Stop price';
  static const limitPrice = 'Limit price';
  static const validFor = 'Valid for';
  static const refreshPrice = 'Read the price again';
  static const noPriceSoRefused = 'No price yet, so orders are refused.';
  static const estimate = 'Estimate';
  static const orderValue = 'Order value';
  static const orderValueIsHighest = 'The order value is the highest the risk check allows for.';
  static const chargesNote =
      'Charges use the simulated venue’s own rates, not your broker’s. The gap between buying and selling prices is paid in the price itself.';
  static const ownMoneyTiedUp = 'Own money this order ties up';
  static const ownMoneyLeft = 'Own money still free after it';
  static String ownMoneyNote(String times) =>
      'Worked out with this account’s limit: everything held and ordered may be at most $times times what the account is worth. It is before charges, and this platform’s own rule, not a broker’s margin.';
  // Futures and options.

  static const mostItCanLose = 'The most this order can lose';
  static const lossNote = 'Before charges. This is a limit, not a forecast.';
  static const marginForOrder = 'Margin this order ties up';
  static const marginInTotal = 'Margin in total with this order';
  static const freeCash = 'Free cash before this order';
  static const marginNote = 'A loss can be larger than the margin.';
  static const marginAssumed =
      'The margin rate is an assumption of this simulation, not that of an exchange or a broker.';
  static const futuresAndOptions = 'Futures and options';
  static String optionsOn(String symbol) => 'Options on $symbol';
  static const noOptions = 'There are no open options here.';
  static const formulaPrices =
      'These prices come from a formula with fixed inputs. They are not market prices and not a forecast.';
  static String formulaInputs(String volatility, String rate) =>
      'Inputs, as yearly fractions: volatility $volatility, interest $rate. Both are assumptions.';
  static const greeksNote =
      'For each unit: delta is the change in price when the underlying rises by 1, gamma the change in delta then, '
      'theta the change over one day, and vega the change when volatility rises by one percentage point.';
  static const contractEnds = 'Ends on';
  static const strikePrice = 'Strike price';
  static String strikeAt(String price) => 'Strike $price';
  static const futureOfExpiry = 'Future that ends on the same day';
  static String openContract(String symbol) => 'Open $symbol';
  static const aboutContract = 'About this contract';
  static const writtenOn = 'Written on';
  static const settledIn = 'At the end';
  static String settlement(api.SettlementType type) => switch (type) {
    api.SettlementType.CASH => 'The difference is paid in money',
    api.SettlementType.PHYSICAL => 'The underlying is delivered',
  };
  static String optionTypes(api.OptionType type) => switch (type) {
    api.OptionType.CALL => 'Calls',
    api.OptionType.PUT => 'Puts',
  };
  static String optionMeaning(api.OptionType type) => switch (type) {
    api.OptionType.CALL => 'A call is the right to buy at the strike price.',
    api.OptionType.PUT => 'A put is the right to sell at the strike price.',
  };

  // What one lot comes to at its end.

  static const payoffTitle = 'What one lot comes to at its end';
  static const payoffNoPrice =
      'There is no current asking price for this contract or no price of its market, as when the market is closed. '
      'So there is no result to show. It returns with the next prices.';
  static String payoffOf(String units, String price, String? when) =>
      'One lot is $units units. This is for a lot bought at $price per unit, the last price asked'
      '${when == null ? '' : ' ($when)'}, and held to the end.';
  static const underlyingNow = 'The market now';
  static const payoffLargestLoss = 'Largest loss';
  static String payoffLossHint(api.AssetClass kind) =>
      kind == api.AssetClass.FUTURE ? 'If the market falls to zero.' : 'All that was paid, if it ends worth nothing.';
  static const evenAt = 'Comes out even at';
  static const noEndPrice = 'No end price';
  static const neverEven = 'It costs more than it can ever pay.';
  static String endsAt(String price) => 'Ends at $price';
  static const payoffNow = 'now';
  static const payoffEven = 'comes out even';
  static String awayFromNow(String wire) {
    final text = percent(wire);
    return Decimal.isValid(wire) && !wire.startsWith('-') ? '+$text' : text;
  }

  static String payoffResult(String result, String worth) => 'Gained or lost $result. The lot is worth $worth.';
  static const payoffNote =
      'Before charges and tax, which make every result worse. The end prices are examples that lie closer together '
      'the less time is left. They are not a forecast. If you sell before the end, the price at that moment decides '
      'instead.';
  static String payoffChart(String symbol, String from, String to) =>
      'Gain or loss of one lot of $symbol at its end, for end prices from $from to $to. The list below has the figures.';
  static String payoffKey({required bool even}) =>
      'Upright line: the market now. Dashed line: no gain and no loss.${even ? ' Dot: comes out even.' : ''}';

  static const chargesTotal = 'Charges in total';
  static const brokerage = 'Brokerage';
  static const exchangeCharges = 'Exchange charges';
  static const taxes = 'Taxes';
  static const stampDuty = 'Stamp duty';
  static const regulatorFees = 'Regulator fees';
  static const depositoryCharges = 'Depository charges';
  static const spread = 'Spread';
  static const slippage = 'Slippage';
  static const sentAgain = 'Allowance for sending an order again';
  static const funding = 'Funding';
  static const currencyConversion = 'Currency conversion';
  static const riskCheckTitle = 'Risk check';
  static const wouldBeAccepted = 'Would be accepted';
  static const wouldBeRefused = 'Would be refused';
  static const notKnown = 'not known';
  static const priceOutOfDate = 'The price is out of date.';
  static const estimateOld = 'This estimate is more than 30 seconds old. Check it again before you place the order.';
  static const checkAgain = 'Check again';
  static const back = 'Back';
  static const orderNotConfirmed = 'Order not confirmed';
  static const noAnswer =
      'No answer came back for this order. It may or may not have been placed. Do not enter it again. Check it first.';
  static const checkOrder = 'Check this order';
  static const noRecord =
      'The order manager has no record of it. You can send it again: it carries the same order ID, so it can only be placed once.';
  static const sendAgain = 'Send it again';
  static const orders = 'Orders';
  static const order = 'Order';
  static const show = 'Show';
  static const allOrders = 'All orders';
  static const noOrders = 'No orders yet';
  static const noOrdersInState = 'No orders with this status';
  static const everyOrderAppears = 'Every order appears here, including the ones that were refused.';
  static const filled = 'Filled';
  static const stillOpen = 'Still open';
  static const averagePrice = 'Average price';
  static const noneYet = 'None yet';
  static const fills = 'Fills';
  static const placed = 'Placed';
  static const lastChanged = 'Last changed';
  static const orderUnknown =
      'The venue did not confirm this order. It is being checked with the venue and is never sent a second time. No order that adds exposure is accepted until this is settled.';
  static const orderCancelling = 'Cancelling. The order can still fill until the venue confirms.';
  static const orderChanging = 'The change is being made.';
  static const cancelOrder = 'Cancel order';
  static const cancelOrderQuestion =
      'Ask the venue to cancel what is still open? Anything that has already filled stays filled.';
  static const keepOrder = 'Keep the order';
  static const cancelThisOrder = 'Cancel this order';
  static const cancelNotConfirmed = 'The cancel is not confirmed. The status above is what the order manager says now.';
  static const changeOrder = 'Change order';
  static const changeOrderIntro =
      'The old order is cancelled and a new one takes its place, after a new risk check. If the new terms would be refused, the order stays as it is.';
  static const totalQuantity = 'Total quantity';
  static const changeNotConfirmed =
      'No answer came back, so the change may or may not have been made. Go back and look at your orders before changing anything again.';
  static const opportunities = 'Opportunities';
  static const opportunity = 'Opportunity';
  static const opportunitiesIntro =
      'Trades that strategies put forward and what the checks decided, including every one declined.';
  static const decisionLabel = 'Decision';
  static const allDecisions = 'All';
  static const noOpportunities = 'Nothing put forward yet';
  static const noOpportunitiesDetail = 'They appear here once a strategy runs on this account.';
  static const noOpportunitiesHere = 'Nothing with this decision';
  static const estimatesNote =
      'The amounts are estimates made before any trade. They are not results and not a promise.';
  static const sentToRisk = 'Sent to the risk check';
  static const whatWasDecided = 'What was decided';
  static const emptyFields = 'What this record does not have, and why';
  static String ideaField(String name) => switch (name) {
    'benchmark_ref' => 'What it is measured against',
    'calibration_ref' => 'Test behind the confidence',
    'fx_quote' => 'Conversion rate',
    'settlement_currency' => "The account's own currency",
    'feature_pipeline_hash' => 'Program that prepared the data',
    'model_version' => 'Version of the model',
    'original_model_output_ref' => "The model's own answer",
    'source_signal_id' => 'Number of the signal',
    _ => humanise(name),
  };
  static String ideaNeedsRate(String from, String to) =>
      'No rate from $from to $to was entered for this account, so the costs could not be worked out.';
  static String ideaRateOld(String from, String to) => 'The rate from $from to $to was out of date.';
  static const ideaRateHelp = 'Enter a rate and the next ideas use it. This one stays as it was recorded.';
  static const rateSavedOld =
      'The rate is saved, but the time it applies from is more than four days ago. The next ideas need a newer one.';
  static const decimalPoint = 'Write the decimals after a point, without commas.';
  static const rateSaved = 'The rate is saved. The next ideas use it.';

  // Conversion rates people enter for one account.

  static const fxIntro =
      'There is no currency feed here, so amounts are converted only at rates a person enters. '
      'A rate is used for this account alone.';
  static String fxRate(String from, String rate, String to) => '1 $from = $rate $to';
  static String fxFrom(String time) => 'From $time';
  static String fxOrigin(api.FxRateOrigin origin) => switch (origin) {
    api.FxRateOrigin.USER_PROVIDED => 'Entered by hand, not confirmed',
    api.FxRateOrigin.SIMULATED => 'Made up for simulation',
  };
  static String fxOriginChoice(api.FxRateOrigin origin) => switch (origin) {
    api.FxRateOrigin.USER_PROVIDED => 'My own source, such as my bank',
    api.FxRateOrigin.SIMULATED => 'Made up, to try things out',
  };
  static const fxOutOfDate = 'Out of date';
  static String fxMissing(String currencies, String base) =>
      'No rate for $currencies yet, so those amounts are left out of the totals in $base.';
  static const enterRate = 'Enter a rate';
  static const everyRate = 'Every rate entered';
  static const noRates = 'No rate has been entered.';
  static const onlyNewestRates = 'Only the newest 100 are shown.';
  static String unitsFor(String base, String from) => '$base for 1 $from';
  static const appliesFrom = 'Applies from';
  static const appliesFromHint = 'Enter the time of the oldest trade to convert it too.';
  static const rateNotYet = 'This time has not come yet.';
  static const whereItComesFrom = 'Where it comes from';
  static const rateNeverChanged = 'A rate is never changed. To correct one, enter another for the same time.';
  static const saveRate = 'Save rate';

  static const missingThen = 'Missing when it was decided';
  static const estimateBefore = 'Estimate before the trade';
  static const beforeCosts = 'Expected before costs';
  static const allCosts = 'All costs';
  static const afterCosts = 'Expected after costs';
  static const cautiousAfterCosts = 'Cautious estimate after costs';
  static const afterUncertainty = 'After allowing for uncertainty';
  static const leastAccepted = 'Least that is accepted';
  static const notWorkedOut = 'Not worked out';
  static const notGiven = 'Not given';
  static const dependingCosts = 'Costs that only some trades have';
  static String costComponent(api.CostCoverageComponentEnum component) => switch (component) {
    api.CostCoverageComponentEnum.FUNDING => 'Funding of a perpetual contract',
    api.CostCoverageComponentEnum.BORROW => 'Borrowing for a short sale',
    api.CostCoverageComponentEnum.CARRY => 'Interest on a financed position',
    api.CostCoverageComponentEnum.FX => currencyConversion,
    api.CostCoverageComponentEnum.EXECUTION_FAILURE => sentAgain,
  };
  static String doesNotApply(api.CostCoverageReasonEnum reason) => switch (reason) {
    api.CostCoverageReasonEnum.NOT_A_PERPETUAL_CONTRACT => 'None: not a perpetual contract',
    api.CostCoverageReasonEnum.NOT_A_SHORT_SALE => 'None: not a short sale',
    api.CostCoverageReasonEnum.NOT_FINANCED => 'None: not financed',
    api.CostCoverageReasonEnum.SETTLES_IN_THE_SAME_CURRENCY => 'None: settles in the same currency',
    _ => 'None',
  };
  static const sizeNotPlaceable = 'An order of this size could not be placed:';
  static String sizeBreach(api.OpportunityCandidateSizeBreachesEnum breach) => switch (breach) {
    api.OpportunityCandidateSizeBreachesEnum.LOT_SIZE => 'It is not a whole number of lots.',
    api.OpportunityCandidateSizeBreachesEnum.MIN_QUANTITY => 'It is below the smallest quantity the venue takes.',
    api.OpportunityCandidateSizeBreachesEnum.MIN_NOTIONAL => 'It is below the smallest order value the venue takes.',
    api.OpportunityCandidateSizeBreachesEnum.INVENTORY => 'The account does not hold that much to sell.',
  };
  static const comparedWithOthers = 'For comparing ideas';
  static const score = 'Score';
  static String scenario(api.OpportunityScenarioNameEnum name, String price) => switch (name) {
    api.OpportunityScenarioNameEnum.ADVERSE => 'After costs, at the worst forecast price ($price)',
    api.OpportunityScenarioNameEnum.EXPECTED => 'After costs, at the expected price ($price)',
    api.OpportunityScenarioNameEnum.FAVOURABLE => 'After costs, at the best forecast price ($price)',
  };
  static const liquidityHeadroom = 'Room in the quoted size, from 0 to 1';
  static const basedOn = 'What it was based on';
  static const middlePrice = 'Middle price';
  static const forecastPrice = 'Forecast price';
  static String forecastRange(String expected, String low, String high) => '$expected ($low to $high)';
  static const confidence = 'Confidence, from 0 to 1';
  static const seenAt = 'Seen at';
  static const validUntil = 'Valid until';
  static const strategyVersion = 'Strategy version';
  static const secondCheck = 'Second check';
  static const secondCheckAgreed = 'A separate check went through the same evidence and agreed with the decision.';
  static const secondCheckDisagreed = 'A separate check did not agree with the decision.';
  static const noSecondCheck = 'No second check was recorded.';
  static String secondCheckAt(String when) =>
      'Checked $when. This does not approve the trade; the risk check decides that.';

  static const costs = 'Costs';
  static const whatTradingCost = 'What trading cost';
  static const noCosts = 'No costs yet';
  static const noCostsDetail = 'They appear after the first trade of this account.';
  static String chargesIn(String currency) => 'Charges in $currency';
  static String partEstimated(String amount) => '$amount of this is an estimate, not confirmed.';
  static String leftOut(int count) => count == 1
      ? '1 order with unknown charges is not included.'
      : '$count orders with unknown charges are not included.';
  static const tradedValue = 'Traded value';
  static const chargesAgainstValue = 'Charges against traded value';
  static const bpsNote = '100 bps is 1%.';
  static String bps(String value) => '$value bps';
  static const ordersCounted = 'Orders counted';
  static const unknownAmount = 'Not known';
  static const scheduleNote = 'Estimated charges use these rates. Your contract note is the authority.';
  static const costOfEachOrder = 'Cost of each order';
  static const noOrderAnalysed = 'No order has been analysed yet';
  static const whatOrderCost = 'What this order cost';
  static const charges = 'Charges';
  static const chargesUnknown = 'The charges of this order are not known. They are not zero.';
  static const chargesSource = 'Source of the charges';
  static const againstMarket = 'Against the market price when the order was placed';
  static const againstMarketDetail = 'A positive amount is a cost to you. A negative amount is in your favour.';
  static const priceMoved = 'Price moved before filling';
  static const partNotFilled = 'Cost of the part not filled';
  static const totalShortfall = 'Total shortfall';
  static const whatWasAssumed = 'What was assumed';
  static String calculated(String coverage, String when, String model) => '$coverage. Calculated $when, model $model.';
  static const comparableGroups = 'Comparable groups';
  static String ordersInGroup(int count) => count == 1 ? '1 order' : '$count orders';
  static String averageShortfall(String value, int count) => 'Average shortfall $value over ${ordersInGroup(count)}';
  static const haveInvitation = 'I have an invitation';
  static const acceptTitle = 'Accept your invitation';
  static const invitationLink = 'Invitation link';
  static const invitationLinkHint = 'Paste the whole link you were sent.';
  static const invitationLinkIncomplete = 'This link is incomplete. Copy it from your invitation again.';
  static const yourName = 'Your name';
  static const choosePassword = 'Choose a password';
  static const passwordHint = 'At least 12 characters. A few unrelated words work well.';
  static const passwordTooShort = 'Use at least 12 characters.';
  static const passwordAgain = 'Type the password again';
  static const passwordsDiffer = 'The two passwords do not match.';
  static const noticeAgree = 'I have read this and agree';
  static const acceptNoticeChanged = 'The text has changed since you read it. Please read it again.';
  static const createMyAccount = 'Create my account';
  static const acceptUnknown =
      'No answer came back, so your account may already be there. Try to sign in before you use the link again.';
  static String accountReady(String name) => 'Your account is ready, $name. Sign in to set up two-step sign-in.';
  static const changePassword = 'Change password';
  static const changePasswordIntro = 'Your other phones and browsers are signed out when the password changes.';
  static const currentPassword = 'Current password';
  static const newPassword = 'New password';
  static const freshCode = 'Confirm it is you. This change needs a fresh code from your authenticator app.';
  static const passwordChanged = 'Your password is changed. Your other phones and browsers are signed out.';
  static const passwordUnknown =
      'No answer came back, so the password may or may not have changed. If the old one is refused next time, use the new one.';
  static const decision = 'Decision record';
  static const openDecision = 'See the signed decision record';
  static const why = 'Why';
  static const whatHappened = 'What happened, in order';
  static const moreMayFollow = 'More may follow.';
  static const aboutDecision = 'About this decision';
  static const decided = 'Decided';
  static const proposedBy = 'Proposed by';
  static const aPersonByHand = 'A person, by hand';
  static const model = 'Model';
  static const notRecorded = 'Not recorded';
  static const signedRecord = 'Signed record';
  static const signedNote =
      'Every event is signed and linked to the one before it, so a later change can be detected. You can keep a copy '
      'and have it checked without this app.';
  static const makeCopy = 'Make a copy';
  static const checkSignatures = 'Check the signatures';
  static const copyFailed = 'The copy could not be made. Try again.';
  static const copyExpired = 'This copy has expired. Make a new one.';
  static String recordFormat(api.PassportExportFormat format) => switch (format) {
    api.PassportExportFormat.JSON_MANIFEST => 'Signed record (JSON)',
    api.PassportExportFormat.PDF => 'PDF',
    api.PassportExportFormat.CSV => 'CSV',
  };
  static String verification(api.PassportVerificationStatusEnum status) => switch (status) {
    api.PassportVerificationStatusEnum.VALID => 'Every signature is valid and nothing is missing.',
    api.PassportVerificationStatusEnum.TAMPERED => 'An event was altered after it was signed.',
    api.PassportVerificationStatusEnum.EVENT_MISSING => 'An event is missing.',
    api.PassportVerificationStatusEnum.REORDERED => 'The events are not in their original order.',
    api.PassportVerificationStatusEnum.UNKNOWN_KEY => 'An event was signed with a key that is not known.',
    api.PassportVerificationStatusEnum.REVOKED_KEY => 'An event was signed with a key that was withdrawn.',
    api.PassportVerificationStatusEnum.BAD_SIGNATURE => 'A signature does not match.',
    api.PassportVerificationStatusEnum.UNSUPPORTED_VERSION => 'This record has a version that cannot be checked.',
  };
  static String eventsChecked(int count) => '$count ${count == 1 ? 'event' : 'events'} checked.';
  static const accepted = 'Accepted';
  static const refused = 'Refused';
  static const booksAgree = 'The books agree.';
  static const booksDiffer = 'A difference was found and needs review.';
  static String checksOf(int passed, int all) => '$passed of $all checks passed.';
  static String signedAs(String hash) => 'Signed, fingerprint $hash';
  static const newPaperAccount = 'New paper account';
  static const name = 'Name';
  static const currency = 'Currency';
  static const startingCash = 'Starting cash';
  static const startingCashDetail = 'Simulated money. It is not real and cannot be withdrawn.';
  static const createAccount = 'Create account';
  static const limitsNext = 'Orders are refused until the account has risk limits. Set them on the Risk screen.';
  static String decimalPlaces(String currency, int places) =>
      places == 0 ? '$currency has no decimal places.' : '$currency has at most $places decimal places.';
  static const noPaperAccount = 'You have no paper account yet';
  static const noPaperAccountDetail =
      'Orders are placed from a paper account, on a simulated venue with simulated money.';
  static const roleCannotTrade = 'Your role can see orders but not place them.';
  static const openRisk = 'Open the Risk screen';
  static const risk = 'Risk';
  static const riskIntro =
      'Every order is checked by an independent risk service. If it cannot answer, the answer is no.';
  static const emergencyStop = 'Emergency stop';
  static const emergencyStops = 'Emergency stops';
  static const stopIntro =
      'Stops new orders at once and, if you choose, asks for resting orders to be cancelled. It does not close positions. It stays in force until someone resumes it.';
  static const whatToStop = 'What to stop';
  static const stopEverything = 'Everything in this workspace';
  static const nothingToStop =
      'There is no account to stop. Only an administrator or risk officer can stop the whole workspace.';
  static const reason = 'Reason';
  static const recordedInAudit = 'Recorded in the audit trail.';
  static const cancelOpenOrders = 'Cancel open orders';
  static const cancelOpenOrdersDetail = 'Asks the venue to cancel every resting order in this scope.';
  static const keepTrading = 'Keep trading';
  static const stopNow = 'Stop trading now';
  static const stopNotConfirmed = 'The stop is not confirmed. Press again: it is safe to send twice.';
  static const stopped = 'Stopped. No new orders will be accepted in this scope.';
  static const openOrdersWhenStopped = 'Open orders when stopped';
  static const cancelRequestsSent = 'Cancel requests sent';
  static const exposureOpen =
      'Some orders are still open or their outcome is not known yet. Stopping does not close positions. Check the Risk screen.';
  static const stayStopped =
      'Trading stays stopped until someone resumes it on the Risk screen with a recorded reason.';
  static const done = 'Done';
  static const neverStopped = 'Trading has never been stopped';
  static const neverStoppedDetail =
      'Use Emergency stop to refuse new orders at once. Stops and resumes are listed here.';
  static const statusStopped = 'Stopped';
  static const statusResumed = 'Resumed';
  static const ordersStillOpen = 'Orders still open';
  static const resume = 'Resume';
  static const resumeTrading = 'Resume trading';
  static const resumeIntro =
      'Resuming lets new orders through again. It is never automatic and your approval is recorded.';
  static const resumeExposure =
      'Some orders from before the stop are still open or unknown. Reconcile them before you resume.';
  static const approvalNote = 'Approval note';
  static const approvalNoteHint = 'Why it is safe to resume. Recorded in the audit trail.';
  static const reconciledCheck = 'I have checked that orders and positions are reconciled';
  static const keepStopped = 'Keep stopped';
  static const supportMustResume = 'Platform support must resume';
  static const officerMustResume = 'An administrator or risk officer must resume';
  static const noLimits = 'No limits are set.';
  static const noLimitsDetail =
      'Every order for this account is refused until an administrator or risk officer sets them.';
  static const changeLimits = 'Change limits';
  static const setLimits = 'Set limits';
  static const saveLimits = 'Save limits';
  static const limitsIntro =
      'The risk service refuses any order that would break one of these. A change applies to the next order at once and is kept as a new version.';
  static const optionalLimits = 'Optional. Left empty, the platform default applies, never no limit.';
  static const sharesOfLimit = 'Shares of the largest total exposure';
  static const sharesIntro =
      'How much of the largest total exposure one part of the account may take. Left empty, only the total limit applies.';
  static const onlyTotalLimit = 'Only the total limit';
  static const shareNumber = 'Enter a number above zero, up to 100.';
  static String shareForOnly(String name) => 'Only $name (%)';
  static const namedSharesKept = 'Shares set for one market place or strategy stay as they are.';
  static const platformDefault = 'Platform default';
  static const wholeNumber = 'Enter a whole number above zero.';
  static const positiveNumber = 'Enter a number above zero.';
  static const noBot = 'No bot may trade this account';
  static const noBotDetail = 'A bot needs an approved mandate with a capital limit, a loss limit and an end date.';
  static const myLists = 'My lists';
  static const list = 'List';
  static const myListsIntro = 'Instruments you follow, in your own order. Only you see your lists.';
  static const newList = 'New list';
  static const noLists = 'No lists yet';
  static const emptyList = 'Nothing in this list yet';
  static const addInstrument = 'Add an instrument';
  static const addToList = 'Add to a list';
  static const removeFromList = 'Remove from this list';
  static const moveUp = 'Move up';
  static const moveDown = 'Move down';
  static const rename = 'Rename';
  static const deleteList = 'Delete list';
  static String deleteListDetail(String name) =>
      'The list “$name” is deleted for good. The instruments themselves are not affected.';
  static String instrumentCount(int count) => count == 1 ? '1 instrument' : '$count instruments';
  static String changeInList(String symbol) => 'Change $symbol in this list';
  static const priceAlerts = 'Price alerts';
  static const priceAlertsIntro =
      'The server watches the price, also when this app is closed, and marks the alert here once the price is reached. '
      'It never places an order.';
  static const noPriceAlerts = 'No price alerts yet';
  static const noPriceAlertsDetail = 'Open an instrument under Markets to set one.';
  static const newPriceAlert = 'New price alert';
  static const setPriceAlert = 'Set a price alert';
  static const risesTo = 'Rises to';
  static const fallsTo = 'Falls to';
  static const noteToSelf = 'Note to yourself (optional)';
  static const watchUntil = 'Watch until (optional)';
  static const watchAgain = 'Watch again';
  static const alertPrice = 'Price';
  static const save = 'Save';
  static const delete = 'Delete';
  static String onTheTick(String tick) => 'Prices move in steps of $tick.';
  static String priceAlertRule(api.PriceAlertCondition condition, String price) => switch (condition) {
    api.PriceAlertCondition.ABOVE => 'When it rises to $price or more',
    api.PriceAlertCondition.BELOW => 'When it falls to $price or less',
  };
  static String priceAlertStatus(api.PriceAlertStatus status) => switch (status) {
    api.PriceAlertStatus.ACTIVE => 'Watching',
    api.PriceAlertStatus.TRIGGERED => 'Reached',
    api.PriceAlertStatus.EXPIRED => 'Expired',
  };
  static String reachedAt(DateTime at, String price) => 'Reached ${moment(at)} at $price';
  static const alerts = 'Alerts';
  static const alertsUnknown = 'Alerts could not be read';
  static String alertsUnseen(int count) => count == 0 ? alerts : 'Alerts, $count not seen yet';
  static const alertsIntro =
      'Halts, orders whose outcome is not known, refused orders, accounts that reached a loss limit, and prices you '
      'asked to watch. A halt, an unknown order or a reached limit stays open until it ends, even after someone has '
      'seen it.';
  static const alertsOpen = 'Open';
  static const alertsAll = 'All';
  static const noOpenAlerts = 'Nothing needs attention';
  static const noAlertsAtAll = 'No alerts yet';
  static const critical = 'Critical';
  static const warning = 'Warning';
  static const alertOver = 'Over';
  static const seePriceAlerts = 'See your price alerts';
  static const pricesReached = 'Prices reached';
  static const noNewPriceReached = 'No new price reached.';
  static const noOpenAccountNotices = 'No account needs attention.';
  static const noAccountNotices = 'No account has needed attention yet.';
  static const moreAccountNotices = 'Only the newest are listed here.';
  static const noPriceReached = 'None of the prices you watch was reached yet.';
  static const markSeen = 'Mark as seen';
  static const seeRisk = 'See risk';
  static String alertRepeated(int times, DateTime first, DateTime last) =>
      '$times times, from ${moment(first)} to ${moment(last)}';
  static String alertEnded(DateTime at) => 'Ended ${moment(at)}';
  static String alertSeen(DateTime at) => 'Seen ${moment(at)}';
  static const seeTheOrder = 'See the order';
  static const bots = 'Bots';
  static const bot = 'Bot';
  static const botsIntro =
      'A bot follows one saved version of a strategy with simulated money. It runs on the server and keeps running '
      'when this app is closed.';
  static const noBots = 'No bots on this account';
  static const newBot = 'New bot';
  static const newBotIntro =
      'A bot works inside a permission: which rules, on which instruments, how much and until when.';
  static const noPermissionYet = 'No approved permission yet';
  static const noPermissionYetDetail = 'Propose one here. Once it is approved, the bot can be made.';
  static const botPermission = 'Bot permission';
  static const capitalAtMost = 'Capital, at most';
  static const botCapitalHint = 'The most the bot may have invested. It never uses anything else on the account.';
  static const capitalWithinPermission = 'Enter a number above zero, and not more than the permission allows.';
  static const makeBot = 'Make the bot';
  static const makeBotDetail = 'It does nothing until you start it.';
  static const whenItLooks = 'When it looks for new prices';
  static const marketHours = 'NSE and BSE hours';
  static const allTheTime = 'All the time';
  static const startBot = 'Start';
  static const startBotDetail =
      'It then places simulated orders inside its permission, without asking each time. Any result can be a loss.';
  static const resumeBot = 'Resume';
  static const resumeBotDetail = 'It carries on from the next prices. It stays as it is while trading is halted.';
  static const pauseBot = 'Pause';
  static const pauseBotDetail = 'It decides nothing new. Orders already waiting stay in the market.';
  static const stopBot = 'Stop';
  static const stopBotDetail = 'Its waiting orders are cancelled. What it holds is kept, not sold.';
  static const nextLook = 'Looks again';
  static const lastDecision = 'Last decision';
  static const botMoney = 'The bot’s own money';
  static const botMoneyDetail =
      'The realised result is after every cost charged on its trades. What the bot still holds is not in it.';
  static const costsPaid = 'Costs paid';
  static const botActivity = 'What it did, and why';
  static const noBotActivity = 'Nothing yet.';
  static const howItRuns = 'How it runs';
  static const stateTitle = 'State';
  static const waitingOrders = 'Orders waiting';
  static const madeAt = 'Made';
  static const botRunsOnServer = 'It runs on the server and keeps running when this app is closed.';
  static String holds(String symbol) => 'Holds $symbol';

  /// An average is a division and may never end, so past four decimals it is rounded and says so.
  static String holdingAt(String quantity, api.Money average) {
    final exact = Decimal.tryParse(average.amount);
    final rounded = exact?.quantizeToStep(Decimal.parse('0.0001'), Rounding.halfEven);
    final about = exact != rounded;
    return '${amount(quantity)} at ${about ? 'about ' : ''}'
        '${money(about ? api.Money(amount: '$rounded', currency: average.currency) : average)} each';
  }

  static String needsAttention(String summary) => 'Needs attention: $summary';
  static String botState(api.BotState state) => switch (state) {
    api.BotState.STOPPED => 'Stopped',
    api.BotState.STARTING => 'Starting',
    api.BotState.RUNNING => 'Running',
    api.BotState.PAUSED => 'Paused',
    api.BotState.HALTED => 'Halted',
    api.BotState.ERROR => 'Error',
  };
  static String botOutcome(api.BotActivityOutcomeEnum outcome) => switch (outcome) {
    api.BotActivityOutcomeEnum.ORDERED => 'Order placed',
    api.BotActivityOutcomeEnum.NO_ACTION => 'Nothing to do',
    api.BotActivityOutcomeEnum.SKIPPED => 'Skipped',
    api.BotActivityOutcomeEnum.HALTED => 'Halted',
    api.BotActivityOutcomeEnum.FAILED => 'Failed',
    api.BotActivityOutcomeEnum.CONTROL => 'State changed',
  };
  static String botSchedule(api.BotSchedule schedule) => switch (schedule.kind) {
    api.BotScheduleKindEnum.CONTINUOUS => allTheTime,
    api.BotScheduleKindEnum.MARKET_HOURS => marketHours,
    api.BotScheduleKindEnum.INTERVAL => 'Every ${schedule.intervalSeconds} seconds',
    api.BotScheduleKindEnum.CRON => 'At set times: ${schedule.cron} (${schedule.timezone})',
  };
  static const newBotPermission = 'New bot permission';
  static const botPermissionIntro =
      'This says what a bot may do on this account, and until when. It allows nothing until it is approved. '
      'Every order still passes the risk checks and is simulated.';
  static const noVersionForBot = 'No strategy has a saved version yet. Save one under Strategies first.';
  static const lossWithinCapital = 'Enter a number above zero, and not more than the capital.';
  static const proposePermission = 'Propose permission';
  static const capital = 'Capital';
  static const largestLoss = 'Largest loss';
  static const largestLeverage = 'Largest leverage';
  static const instruments = 'Instruments';
  static const strategies = 'Strategies';
  static const strategy = 'Strategy';
  static const onlyDuring = 'Only during';
  static const until = 'Until';
  static const review = 'Review';
  static const withdraw = 'Withdraw';
  static const approveMandate = 'Approve mandate';
  static const withdrawMandate = 'Withdraw mandate';
  static const approveIntro =
      'The bot may place simulated orders on this account inside these bounds, without asking each time. You can withdraw it at any moment.';
  static const withdrawIntro =
      'The bot can place no more orders under this mandate, not even to sell what it holds. This cannot be undone; a new mandate would have to be approved.';
  static const notNow = 'Not now';
  static const keepIt = 'Keep it';
  static const noDecisions = 'No risk decisions yet';
  static const approved = 'Approved';
  static const rejected = 'Rejected';
  static const reasonNotReadable = 'The reason could not be read by this version of the app.';
  static const checksFailed = 'Checks failed';
  static const importTrades = 'Import trades';
  static const importIntro =
      'Add your own trade history from a file of your broker. It is read-only history: nothing here places an order.';
  static const importAccountHint = 'Imported trades go to an imported account, apart from paper trading.';
  static const newImportedAccount = 'New imported account';
  static const newAccountName = 'Name of the new account';
  static const defaultImportAccountName = 'Zerodha history';
  static const defaultHistoryName = 'Trade history';
  static const broker = 'Broker';
  static const zerodha = 'Zerodha';
  static const anotherBroker = 'Another broker';
  static const tradeFile = 'Trade file';
  static const tradeFileHint =
      'A file with one row for each trade, often called trade history or trade book. CSV or XLSX, up to 10 MB, '
      'prices in rupees. You say which column is which in the next step.';
  static const whichColumn = 'Which column is which?';
  static String columnsFound(int row, int rows) =>
      'The headings were found in row $row, with $rows rows below. What could be told from them is filled in. '
      'Check it and choose the rest.';
  static const brokerName = 'Name of the broker';
  static const brokerNameHint = 'Shown with the import.';
  static String rowsKept(int rows) =>
      '${rows == 1 ? '1 row was' : '$rows rows were'} added before and cannot be read this way. '
      '${rows == 1 ? 'Its trade stays' : 'Their trades stay'} in the account as added.';
  static String importField(api.ImportField field) => switch (field) {
    api.ImportField.SYMBOL => 'Symbol or name',
    api.ImportField.SIDE => 'Buy or sell',
    api.ImportField.QUANTITY => 'Quantity',
    api.ImportField.PRICE => 'Price of one, in rupees',
    api.ImportField.EXECUTED_AT => 'Date and time in one column',
    api.ImportField.TRADE_DATE => 'Date',
    api.ImportField.TRADE_TIME => 'Time',
    api.ImportField.EXCHANGE => 'Exchange',
    api.ImportField.ISIN => 'ISIN',
    api.ImportField.TRADE_ID => 'Trade number',
    api.ImportField.ORDER_ID => 'Order number',
    api.ImportField.STATUS => 'Status of an order',
  };
  static const tradeNumberHint = 'Different for every trade. It finds a trade again in another file.';
  static const notInFile = 'Not in the file';
  static String inFile(String samples) => 'In the file: $samples';
  static const everyExchange = 'Exchange of every trade';
  static const everyExchangeHint = 'For example NSE or BSE.';
  static const dateOrder = 'How dates are written';
  static const clearFromFile = 'Clear from the file';
  static const choose = 'Choose';
  static const dayFirst = 'Day first, 31/12/2026';
  static const monthFirst = 'Month first, 12/31/2026';
  static const yearFirst = 'Year first, 26-12-31';
  static const timesAreIn = 'Times are in';
  static const indianTime = 'Indian time';
  static String stillNeeded(List<String> missing) => 'Still needed: ${missing.join(', ')}.';
  static const columnTwice = 'One column is chosen for two things.';
  static const readTheTrades = 'Read the trades';
  static const changeColumns = 'Change the columns';
  static const firstRows = 'The first rows as they were read';
  static const compareRows = 'Compare them with your file, above all the dates.';
  static String undatedRows(int rows) => rows == 1
      ? '1 row has no time of day and is dated at the start of the day.'
      : '$rows rows have no time of day and are dated at the start of the day.';
  static const isinIntro =
      'These names match no instrument. Give the ISIN of a share to include its trades. Your broker shows it with '
      'your holdings. Leave a field empty to leave those trades out.';
  static String isinOf(String symbol) => 'ISIN of $symbol';
  static const isinWrong = 'An ISIN has 12 characters, such as INE002A01018.';
  static const readAgain = 'Read the file again';
  static const tradebookFile = 'Tradebook file';
  static const tradebookHint =
      'In Zerodha Console, open Reports, then Tradebook, and download the file. CSV or XLSX, up to 10 MB.';
  static const chooseFile = 'Choose a file';
  static const chooseAnotherFile = 'Choose another file';
  static const importPreviewNote =
      'You will see what the file contains before anything is added. The file is not checked with your broker, so it is shown as coming from your files.';
  static const readTheFile = 'Read the file';
  static const wrongFileType = 'Choose a .csv or .xlsx tradebook file.';
  static const emptyFile = 'This file is empty.';
  static const fileTooLarge = 'This file is larger than 10 MB.';
  static const fileUnreadable = 'The phone could not open this file.';
  static const importCheck = 'Check before adding';
  static const importFinished = 'Import finished';
  static const importRejected = 'The file was rejected';
  static const nothingAdded = 'Nothing was added.';
  static const sameFile =
      'This exact file was sent for this account before. Trades already imported are not added again.';
  static const rowsInFile = 'Rows in the file';
  static const newTrades = 'New trades';
  static const newTradesAdded = 'New trades added';
  static const corrections = 'Corrections';
  static const alreadyImported = 'Already imported';
  static const notRecognised = 'Not recognised';
  static const notValid = 'Not valid';
  static const nothingNew = 'Nothing new to add';
  static const cancel = 'Cancel';
  static const importAnother = 'Import another file';
  static const seePortfolio = 'See the portfolio';
  static const rowsToCheck = 'Rows to check';
  static const signedInAs = 'Signed in as';
  static const server = 'Server';
  static const about = 'About';
  static const reference = 'Reference';

  static String modeName(api.ExecutionMode mode) => switch (mode) {
    api.ExecutionMode.RESEARCH => 'Research',
    api.ExecutionMode.PAPER => 'Paper',
    api.ExecutionMode.ASSISTED => 'Assisted',
    api.ExecutionMode.AUTONOMOUS => 'Autonomous',
  };

  static String role(api.Role role) => switch (role) {
    api.Role.RETAIL_TRADER => 'Trader',
    api.Role.RESEARCHER => 'Researcher',
    api.Role.PORTFOLIO_MANAGER => 'Portfolio manager',
    api.Role.TRADER_OPERATOR => 'Trading operator',
    api.Role.RISK_OFFICER => 'Risk officer',
    api.Role.COMPLIANCE_OFFICER => 'Compliance officer',
    api.Role.TENANT_ADMIN => 'Workspace admin',
    api.Role.PLATFORM_SUPPORT => 'Platform support',
    api.Role.STRATEGY_PUBLISHER => 'Strategy publisher',
  };

  static String assetClass(api.AssetClass assetClass) => switch (assetClass) {
    api.AssetClass.EQUITY => 'Share',
    api.AssetClass.ETF => 'ETF',
    api.AssetClass.FUTURE => 'Future',
    api.AssetClass.OPTION => 'Option',
    api.AssetClass.COMMODITY => 'Commodity',
    api.AssetClass.FOREX => 'Currency pair',
    api.AssetClass.CRYPTO_SPOT => 'Crypto',
    api.AssetClass.CRYPTO_DERIVATIVE => 'Crypto derivative',
    api.AssetClass.BOND => 'Bond',
    api.AssetClass.FUND => 'Fund',
  };

  static String importStatus(api.ImportStatus status) => switch (status) {
    api.ImportStatus.RECEIVED => 'Received',
    api.ImportStatus.PARSED => 'Ready to add',
    api.ImportStatus.NEEDS_MAPPING => 'Some rows not recognised',
    api.ImportStatus.CONFIRMED => 'Being added',
    api.ImportStatus.APPLIED => 'Added',
    api.ImportStatus.REJECTED => 'Rejected',
  };

  static String importIssue(api.ImportIssueKindEnum kind) => switch (kind) {
    api.ImportIssueKindEnum.UNMAPPED_INSTRUMENT => 'Instrument not recognised',
    api.ImportIssueKindEnum.INVALID_VALUE => 'Value not valid',
    api.ImportIssueKindEnum.MISSING_FIELD => 'Value missing',
    api.ImportIssueKindEnum.AMBIGUOUS_TIMESTAMP => 'Time not clear',
  };

  static String haltScope(api.HaltScope scope) => switch (scope) {
    api.HaltScope.PLATFORM => 'Whole platform',
    api.HaltScope.TENANT => 'Whole workspace',
    api.HaltScope.ACCOUNT => 'One account',
    api.HaltScope.STRATEGY => 'One strategy',
    api.HaltScope.BOT => 'One bot',
  };

  static String mandateStatus(api.MandateStatusEnum status) => switch (status) {
    api.MandateStatusEnum.PROPOSED => 'Waiting for approval',
    api.MandateStatusEnum.APPROVED => 'Approved',
    api.MandateStatusEnum.REVOKED => 'Withdrawn',
    api.MandateStatusEnum.EXPIRED => 'Expired',
  };

  static String side(api.Side side) => switch (side) {
    api.Side.BUY => 'Buy',
    api.Side.SELL => 'Sell',
  };

  static String orderType(api.OrderType type) => switch (type) {
    api.OrderType.MARKET => 'Market',
    api.OrderType.LIMIT => 'Limit',
    api.OrderType.STOP => 'Stop',
    api.OrderType.STOP_LIMIT => 'Stop limit',
  };

  /// What each order type does, in one sentence.
  static String orderTypeHelp(api.OrderType type) => switch (type) {
    api.OrderType.MARKET => 'Trades at once at the prices available. The final price is not known beforehand.',
    api.OrderType.LIMIT => 'Trades only at your price or a better one. It may not trade at all.',
    api.OrderType.STOP => 'Waits until the last price reaches your stop price, then trades like a market order.',
    api.OrderType.STOP_LIMIT => 'Waits until the last price reaches your stop price, then trades like a limit order.',
  };

  static String timeInForce(api.TimeInForce choice) => switch (choice) {
    api.TimeInForce.DAY => 'Today only',
    api.TimeInForce.GTC => 'Until cancelled',
    api.TimeInForce.IOC => 'At once, cancel the rest',
    api.TimeInForce.FOK => 'All at once, or not at all',
  };

  static String orderState(api.OrderState state) => switch (state) {
    api.OrderState.CREATED => 'Created',
    api.OrderState.RISK_REJECTED => 'Rejected by risk',
    api.OrderState.APPROVED => 'Approved',
    api.OrderState.SUBMITTING => 'Submitting',
    api.OrderState.ACKNOWLEDGED => 'Acknowledged',
    api.OrderState.WORKING => 'Working',
    api.OrderState.PARTIALLY_FILLED => 'Partly filled',
    api.OrderState.FILLED => 'Filled',
    api.OrderState.CANCEL_PENDING => 'Cancel pending',
    api.OrderState.REPLACE_PENDING => 'Change pending',
    api.OrderState.CANCELED => 'Cancelled',
    api.OrderState.REJECTED => 'Rejected',
    api.OrderState.EXPIRED => 'Expired',
    api.OrderState.UNKNOWN => 'Unknown, being reconciled',
  };

  static String decisionCode(api.DecisionCode value) => switch (value) {
    api.DecisionCode.RECEIVED => 'Received',
    api.DecisionCode.VALIDATING => 'Being checked',
    api.DecisionCode.ELIGIBILITY_CHECKED => 'Eligibility checked',
    api.DecisionCode.PROPOSED => 'Proposed',
    api.DecisionCode.APPROVED => 'Approved',
    api.DecisionCode.REVIEW => 'Waiting for a person',
    api.DecisionCode.NO_TRADE => 'No trade',
    api.DecisionCode.REJECTED => 'Rejected',
    api.DecisionCode.EXPIRED => 'Expired',
  };

  static String recordEvent(api.PassportEventType value) => switch (value) {
    api.PassportEventType.CANDIDATE_ADMITTED => 'Request received',
    api.PassportEventType.VALIDATION_ATTESTED => 'Validation recorded',
    api.PassportEventType.ELIGIBILITY_CHECKED => 'Eligibility checked',
    api.PassportEventType.PROPOSED => 'Proposal sent to risk',
    api.PassportEventType.RISK_DECIDED => 'Risk check done',
    api.PassportEventType.DECISION_MADE => 'Decision made',
    api.PassportEventType.ORDER_STATE => 'Order changed',
    api.PassportEventType.FILL => 'Order filled',
    api.PassportEventType.RECONCILED => 'Checked against the ledger',
    api.PassportEventType.CORRECTION => 'Correction added',
  };

  static String costSource(api.CostSource? source) => switch (source) {
    api.CostSource.RECORDED => 'Recorded with the fill',
    api.CostSource.SCHEDULE_ESTIMATE => 'Estimate, not confirmed',
    api.CostSource.NONE || null => 'Not known',
  };

  static String feeBasis(api.FeeScheduleBasis basis) => switch (basis) {
    api.FeeScheduleBasis.SOURCED => 'Read from a public page, not confirmed by you',
    api.FeeScheduleBasis.ASSUMED => 'Placeholder rates, not confirmed',
  };

  static const strategiesIntro =
      'Write trading rules and test them on past prices before they go anywhere near an account.';
  static const noStrategies = 'No strategies yet';
  static const noStrategiesDetail = 'Start from a template. Each one says when it makes sense and when it loses money.';
  static const theRules = 'The rules';
  static const noSummary = 'No summary was given.';
  static const noVersion = 'No version saved yet.';
  static const suspend = 'Suspend';
  static const suspendTitle = 'Suspend this strategy';
  static const suspendStrategy = 'Suspend strategy';
  static const testsSoFar = 'Tests so far';
  static const notTested = 'Not tested yet';
  static const notTestedDetail = 'Every test is kept, also the ones that went badly.';
  static const afterCostsResult = 'After costs';
  static const backtest = 'Backtest';
  static const testWaiting = 'Waiting to start. It continues on the server if you leave this page.';
  static const testRunning = 'Running. It continues on the server if you leave this page.';
  static const testNotFinished = 'The test did not finish';
  static const noReason = 'No reason was given.';
  static const evidenceTitle = 'What the evidence supports';
  static const valueOverTime = 'Account value over time';
  static const unseenParts = 'Only the parts it was not tuned on';
  static const tunedParts = 'Data it may have been tuned on';
  static const tooLittleData = 'Too little data for a chart';
  static const thisStrategy = 'This strategy';
  static const buyAndHold = 'Buy and hold';
  static const results = 'Results';
  static const onUnseen = 'On data it had not seen';
  static const onTuned = 'On data it was tuned on';
  static const wholePeriod = 'Whole period';
  static const resultAfterCosts = 'Profit or loss after costs';
  static const resultBeforeCosts = 'Before costs';
  static const returnLabel = 'Return';
  static const returnRange = 'Likely range of the return (90%)';
  static const doubledCosts = 'If costs were doubled';
  static const largestFall = 'Largest fall from a peak';
  static const tradesLabel = 'Trades';
  static const winningTrades = 'Winning trades';
  static const stepByStep = 'Step by step';
  static const tunedOn = 'Tuned on';
  static const judgedOn = 'Judged on';
  static const valuesChosen = 'Values chosen';
  static const asWritten = 'As written';
  static const returnTuned = 'Return tuned';
  static const returnUnseen = 'Return unseen';
  static const howTested = 'How it was tested';
  static const period = 'Period';
  static const rulesTested = 'Rules tested';
  static const startingMoney = 'Starting money';
  static const candleSize = 'Candle size';
  static const prices = 'Prices';
  static const costsAssumed = 'Costs assumed';
  static const chargesInTotal = 'Charges in total';
  static const syntheticWarning =
      'These prices are made up by the platform for practice. The result says nothing about a real market.';

  static String strategyKind(api.StrategyKind kind) => switch (kind) {
    api.StrategyKind.GRID => 'Grid',
    api.StrategyKind.DCA => 'Regular buying',
    api.StrategyKind.MOMENTUM => 'Momentum',
    api.StrategyKind.TREND_FOLLOWING => 'Trend following',
    api.StrategyKind.REBALANCING => 'Rebalancing',
    api.StrategyKind.MEAN_REVERSION => 'Mean reversion',
    api.StrategyKind.BREAKOUT => 'Breakout',
    api.StrategyKind.CUSTOM_RULES => 'Own rules',
    api.StrategyKind.ARBITRAGE => 'Price gap',
    _ => humanise(kind.toString()),
  };

  static String strategyStatus(api.StrategyStatus status) => switch (status) {
    api.StrategyStatus.DRAFT => 'No evidence yet',
    api.StrategyStatus.VALIDATED => 'Passed the research check',
    api.StrategyStatus.PAPER => 'In paper trading',
    api.StrategyStatus.SHADOW => 'Shadowing',
    api.StrategyStatus.APPROVED => 'Approved',
    api.StrategyStatus.SUSPENDED => 'Suspended',
    api.StrategyStatus.RETIRED => 'Retired',
  };

  static String backtestStatus(api.BacktestStatusEnum status) => switch (status) {
    api.BacktestStatusEnum.QUEUED => 'Waiting to start',
    api.BacktestStatusEnum.RUNNING => 'Running',
    api.BacktestStatusEnum.SUCCEEDED => 'Finished',
    api.BacktestStatusEnum.FAILED => 'Could not finish',
    api.BacktestStatusEnum.CANCELED => 'Cancelled',
  };

  /// What the evidence supports, never a forecast.
  static String verdict(api.BacktestVerdict verdict) => switch (verdict) {
    api.BacktestVerdict.PASSES_RESEARCH_GATE => 'Passes the research check',
    api.BacktestVerdict.NOT_ENOUGH_EVIDENCE => 'Not enough evidence',
    api.BacktestVerdict.NOT_PROFITABLE_AFTER_COSTS => 'Did not beat cash after costs',
    api.BacktestVerdict.BASELINE_STRONGER => 'Buy and hold did as well or better',
    api.BacktestVerdict.COST_FRAGILE => 'Fails when costs are higher',
    api.BacktestVerdict.LIKELY_OVERFIT => 'Probably fitted to the past',
  };

  static String versionSaved(int version, DateTime at) =>
      'Version $version, saved ${moment(at)}. A version never changes; new rules make a new version.';
  static String heldBack(DateTime from) =>
      'Prices from ${moment(from)} on are held back. No test of this strategy reads them.';
  static String suspendDetail(String name) =>
      'Bots that use “$name” stop opening new positions. This cannot be undone here.';
  static String version(int? version) => version == null ? 'Version not known' : 'Version $version';
  static String testKind(api.BacktestRequestModeEnum mode) =>
      mode == api.BacktestRequestModeEnum.WALK_FORWARD ? 'walk-forward' : 'single run';
  static String testedBefore(int times) =>
      'This strategy was tested $times ${times == 1 ? 'time' : 'times'} before. '
      'The more versions are tried, the more likely one looks good by luck.';
  static String step(int number) => 'Step $number';
  static String range(String from, String to) => '$from to $to';
  static String simulatedTrades(int count, {required bool cut}) =>
      'Show the simulated trades ($count${cut ? ', the first ones only' : ''})';
  static String fillCosts(String costs) => 'Costs $costs';
  static String fingerprint(String value) =>
      'The same rules, prices and settings always give this result. Fingerprint $value';
  static String chartLabel(String from, String to, String value) =>
      'Account value over the test, against buy and hold, $from to $to. It ended at $value.';

  /// A calendar day, as `2026-12-23`.
  ///
  /// A date without a time is read as midnight on the phone's own clock. Turned into UTC it would
  /// be the day before in India, so it keeps the day it says. Every moment arrives in UTC.
  static String day(DateTime time) => time.toIso8601String().substring(0, 10);

  /// `12.5%` or `−3%`, from the exact text sent, without zeros that say nothing.
  static String percent(String? wire) {
    if (wire == null || !Decimal.isValid(wire)) return unknownAmount;
    final text = wire.contains('.') ? wire.replaceFirst(RegExp(r'\.?0+$'), '') : wire;
    return '${text.replaceFirst('-', '\u2212')}%';
  }

  /// `params.indicators.fast.period` becomes `fast period`.
  static String parameterName(String path) =>
      path.replaceFirst(RegExp(r'^(params|risk)\.(indicators\.)?'), '').replaceAll(RegExp('[._]'), ' ');

  /// The server's summary with the paths of tunable values written as words.
  static String readableSummary(String text) =>
      text.replaceAllMapped(RegExp(r'\b(?:params|risk)(?:\.\w+)+'), (m) => parameterName(m[0]!));

  static const replayTitle = 'Check it again';
  static const checkAgainIntro =
      'Runs the decision once more on the inputs recorded at the time, and compares. It places no order.';
  static const checkDecision = 'Check this decision again';
  static const checking = 'Checking.';
  static const originalDecision = 'Decided then';
  static const replayedDecision = 'Came out now';
  static const differentValues = 'Values that differ';

  static String replayStatus(api.ScenarioJobStatusEnum status) => switch (status) {
    api.ScenarioJobStatusEnum.QUEUED || api.ScenarioJobStatusEnum.RUNNING => checking,
    api.ScenarioJobStatusEnum.MATCHED => 'It came out the same',
    api.ScenarioJobStatusEnum.MISMATCHED => 'It came out differently',
    api.ScenarioJobStatusEnum.UNVERIFIABLE => 'It cannot be checked',
    api.ScenarioJobStatusEnum.FAILED => 'The check did not finish',
  };

  static const whatIf = 'What if?';
  static const whatIfIntro =
      'Works out what the same rules would have decided on another choice, using only what was known at that moment. '
      'It places no order.';
  static const insteadOfDecided = 'Instead of what was decided';
  static const doNothing = 'Do nothing';
  static const anotherQuantity = 'Another quantity';
  static const halfTheMove = 'Count on half of the expected move';
  static const quantityAboveZero = 'Enter a quantity above zero.';
  static const workItOut = 'Work it out';
  static const wouldDecideOtherwise = 'The rules would have decided otherwise.';
  static const wouldDecideTheSame = 'The rules would have decided the same.';
  static const whatIfNotWorkedOut = 'This could not be worked out.';
  static const recordedThen = 'Recorded then';
  static const hypothetical = 'Hypothetical';
  static const rulesDecision = 'Decision of the rules';
  static const expectedAfterCosts = 'Expected after costs';
  static const marginForDoubt = 'With a margin for doubt';
  static const estimatedCosts = 'Estimated costs';
  static const couldBeFilled = 'Could have been filled';
  static String outOf(String part, String whole) => '$part of $whole';

  static const reports = 'Reports';
  static const reportsIntro = 'Files of your trades, gains and ledger, to keep or to give to an accountant.';
  static const makeReport = 'Make a report';
  static const makeTheReport = 'Make the report';
  static const report = 'Report';
  static const fileType = 'File type';
  static const csvFile = 'CSV, opens in a spreadsheet';
  static const jsonFile = 'JSON, for software';
  static const firstDay = 'First day';
  static const lastDay = 'Last day';
  static const anyDay = 'Any';
  static const clearDay = 'Clear';
  static const daysNote = 'Leave the days empty for everything. A day runs from midnight to midnight UTC.';
  static const daysWrong = 'The last day must not be before the first day.';
  static const yourReports = 'Your reports';
  static const noReports = 'No reports yet';
  static const noReportsDetail = 'Choose what you need and make the first one.';
  static const anotherAccount = 'Another account';
  static const everything = 'Everything';
  static const saveOrSend = 'Save or send';
  static const saveNote = 'A file you save or send is no longer protected by this app.';
  static const fileNotShared = 'The phone could not open the file for saving or sending.';
  static const expired = 'Expired';

  static String reportFor(String account) => 'For $account';
  static String reportLines(int? count) =>
      count == null ? 'Lines not known' : '$count ${count == 1 ? 'line' : 'lines'}';
  static String keptUntil(DateTime time) => 'Kept until ${moment(time)}';

  static String reportKind(api.ReportKind kind) => switch (kind) {
    api.ReportKind.PNL => 'Gains and losses',
    api.ReportKind.TRADES => 'Trades',
    api.ReportKind.JOURNAL => 'Accounting journal',
    api.ReportKind.LEDGER => 'Ledger',
    api.ReportKind.TCA_SUMMARY => 'Costs',
  };

  static String reportHint(api.ReportKind kind) => switch (kind) {
    api.ReportKind.PNL => 'Every closed quantity with what it cost, what it sold for and the gain or loss.',
    api.ReportKind.TRADES => 'Every trade with its price, quantity and charges.',
    api.ReportKind.LEDGER => 'Every movement of money and holdings, one line each.',
    api.ReportKind.JOURNAL => 'The same movements grouped the way an accountant books them.',
    api.ReportKind.TCA_SUMMARY => '',
  };

  static String reportStatus(api.ReportStatus status) => switch (status) {
    api.ReportStatus.QUEUED => 'Waiting to start',
    api.ReportStatus.RUNNING => 'Being made',
    api.ReportStatus.READY => 'Ready',
    api.ReportStatus.FAILED => 'Could not be made',
  };

  /// The end of a report is the midnight after its last day, so that day is named.
  static String reportPeriod(DateTime? from, DateTime? to) {
    final last = to == null ? null : day(to.subtract(const Duration(milliseconds: 1)));
    return switch ((from, last)) {
      (null, null) => everything,
      (null, final last?) => 'Up to $last',
      (final from?, null) => 'From ${day(from)}',
      (final from?, final last?) => range(day(from), last),
    };
  }

  static const people = 'People';
  static const peopleIntro =
      'Who can use this workspace and what each person may do. A workspace admin has no right to trade by that role alone.';
  static const personalWorkspace = 'This is a personal workspace: it has one person, whose roles are fixed.';
  static const members = 'Members';
  static const you = 'You';
  static const twoStepOn = 'Two-step sign-in is on';
  static const twoStepOff = 'Two-step sign-in is not set up';
  static const changeRoles = 'Roles';
  static const remove = 'Remove';
  static const accountsMayUse = 'Accounts they may use';
  static const noAccountsGiven = 'No accounts given yet';
  static const invitations = 'Invitations';
  static const noInvitations = 'No invitations';
  static const inviteSomeone = 'Invite someone';
  static const createInvitation = 'Create invitation';
  static const copyLink = 'Copy link';
  static const invitationLost =
      'The invitation was created, but its link did not reach this phone and is never shown twice. '
      'Create it again: the new link replaces the old one.';
  static const rolesNote =
      'Some roles cannot be held together, so that nobody approves their own work. The server checks this.';
  static const rolesSignOut = 'New roles take effect at once: the person signs in again.';
  static const accountsSignOut = 'The change takes effect at once: the person signs in again.';
  static const operatorRole = 'This person holds a role that only the platform operator can change.';
  static const saveRoles = 'Save roles';
  static const saveAccounts = 'Save accounts';
  static const removeTitle = 'Remove from workspace';
  static const keep = 'Keep';
  static const confirmAndContinue = 'Confirm and continue';
  static const codeRefused = 'That code was not accepted. Wait for the next one and try again.';

  static String rolesOf(String name) => 'Roles of $name';
  static String accountsOf(String name) => 'Accounts of $name';
  static String removePerson(String name) => 'Remove $name';
  static String removeDetail(String name) =>
      '$name will be signed out everywhere and lose access to this workspace. '
      'Bots and orders are not changed by this.';
  static String joined(DateTime time) => 'Joined ${moment(time)}';
  static String validUntilTime(DateTime time) => 'Valid until ${moment(time)}';
  static String invitationReady(String email, DateTime until) =>
      'Invitation created for $email. Send them this link privately. '
      'It is shown only now and works once, until ${moment(until)}.';

  static String invitationStatus(api.InvitationStatusEnum status) => switch (status) {
    api.InvitationStatusEnum.PENDING => 'Waiting',
    api.InvitationStatusEnum.ACCEPTED => 'Accepted',
    api.InvitationStatusEnum.REVOKED => 'Withdrawn',
    api.InvitationStatusEnum.EXPIRED => 'Expired',
  };

  static const audit = 'Audit';
  static const auditIntro =
      'Every change is recorded here and cannot be edited. Each record carries the hash of the one before it.';
  static const auditRecords = 'Audit records';
  static const checkIntegrity = 'Check integrity';
  static const filterByAction = 'Filter by action';
  static const apply = 'Apply';
  static const noRecords = 'No records yet';
  static const noRecordsHere = 'No records match this filter';

  static String actor(api.AuditEventActorTypeEnum type, String id) =>
      'By ${switch (type) {
        api.AuditEventActorTypeEnum.USER => 'person',
        api.AuditEventActorTypeEnum.SERVICE => 'service',
        api.AuditEventActorTypeEnum.SYSTEM => 'system',
      }} $id';
  static String auditTarget(String type, String? id) => 'On $type${id == null ? '' : ' $id'}';
  static String recordHash(String hash) => 'Record hash ${hash.substring(0, 8)}…${hash.substring(hash.length - 8)}';
  static String auditIntact(int count) => 'Intact. $count records were checked and the chain is unbroken.';
  static String auditBroken(String? at, int count) =>
      'Broken. The chain fails at record ${at ?? 'unknown'} after $count records. Tell your compliance officer.';

  static const newStrategy = 'New strategy';
  static const newStrategyIntro =
      'Start from a template or describe the rules in your own words. Saving a strategy places no order.';
  static const useThis = 'Use this';
  static const whenItLoses = 'When it loses money';
  static const ownWords = 'In your own words';
  static const ownWordsDetail =
      'Write when to buy and when to sell. You see how it was understood before anything is saved.';
  static const describeRules = 'Describe the rules';
  static const rulesHint =
      'For example: Trade Indian shares with a budget of 1,00,000 rupees, lose at most 5,000. '
      'Buy when the 20-day average crosses above the 50-day average, '
      'sell when it crosses below, stop loss 5%.';
  static const goalTitle = 'What it is for';
  static const goalFromWords = 'Fill in what your text does not say. The rest is read from it.';
  static const goalNote =
      'This is saved and approved with the rules. A bot of this strategy cannot be given more money, a larger loss '
      'or another market.';
  static const goalObjective = 'What it should do';
  static const goalMarket = 'Market';
  static const goalCurrency = 'Currency';
  static const goalCapital = 'Most money to use';
  static const goalLoss = 'Largest loss to allow';
  static const goalMissing = 'Fill in what it is for, then check the rules again to save them.';
  static const lossAboveMoney = 'Not more than the money it may use.';
  static const lookAtThis = 'Look at this before you save';
  static const checkRules = 'Check the rules';
  static const saveStrategy = 'Save strategy';
  static const saveNewVersion = 'Save as a new version';
  static const saveFirstVersion = 'Save version 1';
  static const saveFirstVersionDetail = 'A test runs on a saved version, so its result always belongs to exact rules.';
  static const rulesRead = 'This is how the rules read';
  static const rulesUnusable = 'These rules cannot be used yet';
  static const notUnderstood = 'Not understood, so left out';
  static const nameToSave = 'Give it a name to save it.';
  static const changeTheRules = 'Change the rules';
  static const changeRulesNote =
      'New rules have no evidence yet, whatever the old version showed. Earlier tests stay with the old version.';
  static const cannotChangeRules = 'These rules cannot be changed here. Create a new strategy instead.';
  static const targetShares = 'Target share of each instrument';
  static const share = 'Share (%)';
  static const restInCash = 'Whatever is left stays in cash.';
  static const enterValue = 'Enter a value.';
  static const aboveZero = 'Enter a number above zero.';
  static const testOnPast = 'Test on past prices';
  static const runTest = 'Run the test';
  static const testKindLabel = 'Kind of test';
  static const walkForward = 'Walk-forward';
  static const singleRun = 'Single run';
  static const walkForwardHint =
      'Tunes on one stretch and judges on the next, which it has not seen. Only this can count as evidence.';
  static const singleRunHint =
      'One run over the whole period. Quick, but it proves nothing about data it has not seen.';
  static const steps = 'Number of steps';
  static const stepsWrong = 'Enter a whole number from 2 to 50.';
  static const costsToAssume = 'Costs to assume';
  static const whatThisAssumes = 'What this assumes';
  static const noCostModel = 'No cost model covers this instrument, so it cannot be tested.';
  static const holdBack = 'Hold back prices from';
  static const holdBackHint =
      'Optional. Keeps the newest prices unseen for a final check. '
      'Once set, no test of this strategy can read them.';
  static const holdBackWrong = 'Must be between the first and the last day.';
  static const testDaysWrong = 'The last day must be after the first day.';

  static String startingMoneyIn(String? currency) => currency == null ? startingMoney : '$startingMoney ($currency)';
  static String atLeast(String limit) => 'At least $limit.';
  static String atMost(String limit) => 'At most $limit.';
  static String tries(List<String> values) =>
      'A walk-forward test tries several values and keeps the best on past data: ${values.join('. ')}.';

  static String multipleOf(String step) => 'Must be a multiple of $step.';
  static String placeSimulated(api.Side side) => 'Place simulated ${Strings.side(side).toLowerCase()} order';
  static String checkAgainstLimit(String limit, String observed) => 'Limit $limit, this order $observed';
  static String checksPassed(int count) =>
      '$count ${count == 1 ? 'check' : 'checks'} passed. Risk checks the order again when you place it.';
  static String filledOf(String filled, String quantity) => '$filled of $quantity filled';
  static String fillAt(String quantity, String price) => '$quantity at $price';
  static String includesFilled(String filled) => 'Includes the $filled already filled.';
  static String tradingStopped(String reason) => 'Trading is stopped, so new orders are refused. Reason given: $reason';

  /// A code from an error answer, which may be newer than this app.
  static String reasonCodeText(String code) {
    final known = api.ReasonCode.fromJson(code);
    return known == null ? humanise(code) : reasonCode(known);
  }

  static String reasonCode(api.ReasonCode code) => switch (code) {
    api.ReasonCode.OK => 'OK',
    api.ReasonCode.NO_TRADE => 'Not traded',
    api.ReasonCode.EXPIRED => 'The order ran out of time',
    api.ReasonCode.INELIGIBLE => 'The order does not meet the trading rules',
    api.ReasonCode.COST_EXCEEDS_EDGE => 'The costs are higher than the expected gain',
    api.ReasonCode.LOW_CONFIDENCE => 'Confidence is too low',
    api.ReasonCode.STALE_DATA => 'The price is out of date',
    api.ReasonCode.RISK_LIMIT => 'Over a risk limit',
    api.ReasonCode.UNKNOWN_ORDER => 'The outcome of an order is not known',
    api.ReasonCode.HALTED => 'Trading is stopped',
    api.ReasonCode.INCOMPLETE_EVIDENCE => 'Something needed for the decision was missing',
    api.ReasonCode.LIVE_TRADING_DISABLED => 'Live trading is off',
    api.ReasonCode.MANUAL_OVERRIDE => 'Decided by a person',
  };

  /// What a risk check looked at. The set is the risk service's, so an unknown one is shown as is.
  static String riskCheck(String check) => switch (check) {
    'account_state' => 'Account value is known',
    'asset_class_budget' => 'Share in one kind of market',
    'books_reconciled' => 'The books match statements and fills',
    'connector_in_force' => 'Connection to the market is in force',
    'contract_by_person' => 'Contract is ordered by a person or their bot',
    'contract_open' => 'Contract has not ended',
    'contract_positions' => 'Contracts held are known',
    'correlated_budget' => 'Share of positions that move together',
    'cover_kept' => 'Options sold stay covered',
    'currency_budget' => 'Share in one currency',
    'currency_supported' => 'Currency matches the account',
    'duplicate_order' => 'Not a repeat of another order',
    'external_trades_counted' => 'Trades made elsewhere are counted',
    'feeds_agree' => 'Price sources agree',
    'instrument_active' => 'Instrument can be traded',
    'intent_hash' => 'Order arrived unchanged',
    'intent_not_expired' => 'Order is not too old',
    'kill_switch' => 'Trading is not stopped',
    'legal_rule_in_force' => 'Rule for this kind of market is in force',
    'lot_size' => 'Quantity fits the lot size',
    'mandate_approved' => 'Bot permission is approved',
    'mandate_contracts_settled' => 'Ended contracts of the bot are settled',
    'mandate_max_capital' => 'Money the bot may use',
    'mandate_max_leverage' => 'Leverage the bot may use',
    'mandate_max_loss' => 'Loss the bot may make',
    'mandate_not_expired' => 'Bot permission has not ended',
    'mandate_only_buys' => 'Bot buys contracts only to open',
    'mandate_options_at_zero' => 'Loss if every option ends worthless',
    'mandate_scope' => 'Order is within the bot permission',
    'mandate_time_window' => 'Order is within the hours of the permission',
    'margin_available' => 'Free cash covers the margin',
    'margin_kept' => 'Margin of contracts stays in cash',
    'market_eligible' => 'Kind of market is allowed here',
    'max_concentration_pct' => 'Share in one instrument (%)',
    'max_daily_loss' => 'Loss in one day',
    'max_depth_participation_pct' => 'Share of the quantity on offer (%)',
    'max_drawdown_pct' => 'Fall from the peak (%)',
    'max_gross_exposure' => 'Total exposure',
    'max_leverage' => 'Leverage',
    'max_losing_streak' => 'Losing trades in a row',
    'max_order_notional' => 'Size of a single order',
    'max_position_notional' => 'Position in one instrument',
    'max_spread_pct' => 'Gap between buying and selling price (%)',
    'max_volatility_ratio' => 'Price movement against a usual day (times)',
    'max_volume_participation_pct' => "Share of the day's trading (%)",
    'min_depth' => 'Quantity on offer',
    'min_notional' => 'Smallest order value',
    'min_quantity' => 'Smallest quantity',
    'min_volume' => 'Trading today',
    'no_short_future' => 'No future is sold that is not held',
    'open_orders_per_instrument' => 'Open orders in one instrument',
    'option_sale_covered' => 'Option sold is covered by one held',
    'order_terms' => 'Order is complete',
    'orders_per_instrument_per_day' => 'Orders in one instrument in a day',
    'orders_per_minute' => 'Orders per minute',
    'price_collar' => 'Distance from the market price',
    'quote_fresh' => 'Price is current (milliseconds)',
    'reference_price' => 'A market price is known',
    'risk_policy' => 'Risk limits are set',
    'self_trade' => 'Order does not meet your own order',
    'simulated_mode' => 'Money is simulated',
    'strategy_budget' => 'Share of one strategy',
    'tick_size' => 'Price fits the tick size',
    'unfilled_orders_per_hour' => 'Orders without a trade in an hour',
    'unknown_orders' => 'No order with an unknown outcome',
    'venue_budget' => 'Share at one market place',
    _ => humanise(check),
  };

  /// What a failed check means for the person and what to do about it, in the words of the web app.
  static String? riskCheckHelp(String check) => switch (check) {
    'account_state' => 'The value of the account is not known right now, so nothing can be checked against it. Nothing is wrong with your order. Try again in a minute.',
    'asset_class_budget' => 'This part of the account is as large as your limits allow. Order less, or first sell something in the same part.',
    'books_reconciled' => 'The books of this account differ from a statement or a fill. Orders that add risk wait until the difference on the Portfolio screen is settled. Selling still works.',
    'connector_in_force' =>
      'The connection to this market is suspended or has ended. You can still cancel orders and reduce a position.',
    'contract_by_person' => 'Only an order you enter yourself or an order of a bot that a person started is taken here. AI ideas and rebalancing cannot trade futures and options.',
    'contract_open' => 'This contract has ended, or its terms are not known.',
    'contract_positions' => 'What the account holds in contracts could not be read, so no order is taken. Try again.',
    'correlated_budget' =>
      'You hold much that rises and falls together with this. Order less, or choose something that moves differently.',
    'cover_kept' => 'This option covers one you sold. Buy back the one you sold first, or sell less.',
    'currency_budget' => 'This part of the account is as large as your limits allow. Order less, or first sell something in the same part.',
    'currency_supported' => 'This account and its limits are in another currency than the instrument. Choose an instrument in the currency of the account, or use an account in the other currency.',
    'duplicate_order' => 'This order was already sent. Look at your orders before you place it again.',
    'external_trades_counted' => 'Trades you made elsewhere are not in the books yet, so the real risk is not known. This settles once they are booked. Selling still works.',
    'feeds_agree' => 'Two sources name different prices, so neither is trusted. Try again in a few minutes.',
    'instrument_active' =>
      'This instrument cannot be traded now, or its details could not be read. Try again, or choose another one.',
    'intent_hash' => 'The order was changed on its way and was not accepted. Place it again from the order form.',
    'intent_not_expired' => 'Too much time passed before the order was sent. Review it again and place it.',
    'kill_switch' => 'Trading is stopped. When the reason is settled, it can be resumed on the Risk screen. It never resumes by itself.',
    'legal_rule_in_force' => 'The rule that allows this kind of market is suspended or has ended. You can still cancel orders and reduce a position.',
    'lot_size' => 'Change the quantity to a multiple of the lot size.',
    'mandate_approved' => 'The bot does not place this order. Its permission is missing, not approved yet or withdrawn. Look at its permission on the Risk screen.',
    'mandate_contracts_settled' =>
      'The bot does not place this order. A contract it held has ended and is not settled yet. This settles by itself.',
    'mandate_max_capital' => 'The bot does not place this order. It would use more money than you allowed it. It can go on once it has sold something, or with a new permission.',
    'mandate_max_leverage' =>
      'The bot does not place this order. It would use more leverage than its permission allows.',
    'mandate_max_loss' => 'The bot does not place this order. It has lost as much as you allowed. It can still sell what it holds. A new permission is needed to go on buying.',
    'mandate_not_expired' => 'The bot does not place this order. The last day of its permission has passed. It can still sell what it holds. Make a new bot to go on.',
    'mandate_only_buys' =>
      'The bot does not place this order. A bot may not sell a future or an option that it does not hold.',
    'mandate_options_at_zero' =>
      'The bot does not place this order. If all its options ended worthless, it would lose more than you allowed.',
    'mandate_scope' =>
      'The bot does not place this order. Its permission does not name this instrument, strategy or account.',
    'mandate_time_window' => 'The bot does not place this order. Its permission does not allow orders at this hour. It tries again when it may.',
    'margin_available' => 'The account does not have enough free cash for this order, or it cannot be worked out now.',
    'margin_kept' => 'The account needs this cash as margin for the futures and options it holds.',
    'market_eligible' => 'This kind of market is not offered here.',
    'max_concentration_pct' =>
      'Too much of the account would be in one instrument. Order less, or choose another instrument.',
    'max_daily_loss' => 'The account has lost as much today as you allow in one day. Selling still works. Counting starts afresh at midnight in India.',
    'max_depth_participation_pct' =>
      'The order is large against what is on offer now, so it would move the price. Order less, or use a limit order.',
    'max_drawdown_pct' => 'The account has fallen as far from its highest value as you allow. Selling still works. Buying is possible again when the value recovers or the limit is changed on the Risk screen.',
    'max_gross_exposure' =>
      'With this order the account would hold more in total than you allow. Order less, or sell something first.',
    'max_leverage' => 'The account would hold more than its own money allows. Order less, or sell something first.',
    'max_losing_streak' =>
      'Several trades in a row lost, so buying is paused for 24 hours. Selling still works. There is nothing to do.',
    'max_order_notional' =>
      'The order is larger than one order may be. Order less, or change the limit on the Risk screen.',
    'max_position_notional' =>
      'You would hold more of this instrument than you allow. Order less, or change the limit on the Risk screen.',
    'max_spread_pct' => 'Buying and selling prices are far apart now, so the trade would cost much. Wait for a busier hour, or choose another instrument.',
    'max_volatility_ratio' => 'The price moves far more than on a usual day, or its past days are not known. Wait until it is calmer. Selling still works.',
    'max_volume_participation_pct' => 'The order is large against what was traded today. Order less.',
    'min_depth' => 'Nothing is on offer at this price now. Try again later, or choose another instrument.',
    'min_notional' => 'The order is too small for this market. Raise the quantity.',
    'min_quantity' => 'Raise the quantity to at least the smallest one.',
    'min_volume' => 'This instrument was not traded today. Choose another one, or try again later.',
    'no_short_future' => 'You can only sell as much of a future as you hold and have not already offered.',
    'open_orders_per_instrument' => 'You already have many open orders in this instrument. Cancel one first.',
    'option_sale_covered' =>
      'You can sell an option only against bought ones of the same kind and end that the account already holds.',
    'order_terms' => 'Something is missing in the order or does not fit together. Check its type, quantity and prices.',
    'orders_per_instrument_per_day' =>
      'There were many orders in this instrument in the last day. Try again later, or choose another one.',
    'orders_per_minute' => 'Many orders were sent in the last minute. Wait a minute and try again.',
    'price_collar' =>
      'Your price is far from the market price, which is often a typing mistake. Enter a price closer to the market.',
    'quote_fresh' =>
      'The newest price is too old, for example because the market is closed. Try again when it is open.',
    'reference_price' => 'There is no market price to check the order against. Try again in a minute.',
    'risk_policy' => 'No risk limits are set for this account. Careful limits are ready on the Risk screen.',
    'self_trade' => 'The order would trade with an open order of your own. Cancel that one first.',
    'simulated_mode' => 'Only simulated trading is possible here. No real order can be placed.',
    'strategy_budget' => 'This part of the account is as large as your limits allow. Order less, or first sell something in the same part.',
    'tick_size' => 'Change the price to a multiple of the price step of this instrument.',
    'unfilled_orders_per_hour' =>
      'Many orders were sent in the last hour without a trade. Wait, or use a price closer to the market.',
    'unknown_orders' => 'The outcome of an earlier order is not known. The platform is finding out by itself. Until then only selling is possible. Do not send that order again.',
    'venue_budget' => 'This part of the account is as large as your limits allow. Order less, or first sell something in the same part.',
    _ => null,
  };

  static String onlyAccount(String name) => 'Only the account “$name”';
  static String limitsFor(String name) => 'Limits for $name';
  static String botPermissionsFor(String name) => 'Bot permissions for $name';
  static String decisionsFor(String name) => 'Risk decisions for $name';
  static String policyVersion(int version, DateTime since) => 'Version $version, in force since ${moment(since)}.';

  static String trades(int count) => count == 1 ? '1 trade' : '$count trades';

  static String accountKind(api.AccountKind kind) => switch (kind) {
    api.AccountKind.PAPER => 'Paper account',
    api.AccountKind.IMPORTED => 'Imported account',
  };

  /// Where a price came from. Generated prices are always named as such.
  static String dataSource(api.DataSource source) => switch (source) {
    api.DataSource.SYNTHETIC => 'Simulated prices',
    api.DataSource.USER_HISTORY => 'From your files',
    api.DataSource.EXCHANGE_PUBLIC_INTERNAL => 'Exchange, internal use',
    api.DataSource.LICENSED => 'Licensed feed',
  };

  /// A price or quantity exactly as the server sent it, with its currency. The text is
  /// checked to be an exact decimal and is never converted to a floating-point number.
  static String amount(String? wire, [String? currency]) {
    if (wire == null || !Decimal.isValid(wire)) return noPrice;
    return currency == null ? wire : '$wire $currency';
  }

  /// The exact amount. Only zeros after the second decimal are left out: an average price
  /// arrives as `100.050000`.
  static String money(api.Money? money) => money == null
      ? noPrice
      : amount(money.amount.replaceFirstMapped(RegExp(r'(\.\d\d\d*?)0+$'), (m) => m[1]!), money.currency);

  /// Profit or loss always carries its sign, so it never depends on colour: `+120.50 INR`,
  /// `−80.00 INR`. Zero has no sign. Returns the text and -1, 0 or 1 for the direction.
  static (String, int) signedMoney(api.Money? money) {
    final value = money == null ? null : Decimal.tryParse(money.amount);
    if (money == null || value == null) return (noPrice, 0);
    if (value.isZero) return ('${money.amount} ${money.currency}', 0);
    return value.isNegative
        ? ('\u2212${money.amount.substring(1)} ${money.currency}', -1)
        : ('+${money.amount} ${money.currency}', 1);
  }

  static String sourceConfidence(api.SourceConfidence confidence) => switch (confidence) {
    api.SourceConfidence.SYNTHETIC => 'Simulated',
    api.SourceConfidence.USER_IMPORTED => 'From your files, not checked with the broker',
    api.SourceConfidence.SOURCE_ATTESTED => 'Stated by the source',
    api.SourceConfidence.VENUE_REPORTED => 'Reported by the venue',
    api.SourceConfidence.RECONCILED => 'Reconciled',
  };

  /// Why a figure has no value. A missing figure is explained, never shown as zero.
  static String absence(api.AbsenceReason reason) => switch (reason) {
    api.AbsenceReason.NOT_APPLICABLE => 'Does not apply',
    api.AbsenceReason.NOT_YET_AVAILABLE => 'Not available yet',
    api.AbsenceReason.NOT_LICENSED => noLicensedPrice,
    api.AbsenceReason.NOT_PROVIDED => 'Not in the source',
    api.AbsenceReason.REDACTED => 'Hidden',
    api.AbsenceReason.UNVERIFIABLE => 'Cannot be checked',
  };

  // Where an account stands against its loss limits.

  static String todayAgainstLimits(String account) => 'Today against the limits: $account';
  static const dayResult = 'Result of the day';
  static const dayLoss = 'Loss of the day';
  static const fallFromPeak = 'Fall from the peak';
  static const losingTrades = 'Losing trades in a row';
  static String pausedAfterLosses(DateTime until) =>
      'Paused after losing trades in a row. New positions are refused until ${moment(until)}.';
  static String ofLimit(String used, String limit) => '$used of $limit';
  static String riskDaySince(DateTime start, String zone) => 'The risk day began ${moment(start)} ($zone).';

  static String riskState(api.RiskStatusStateEnum state) => switch (state) {
    api.RiskStatusStateEnum.OK => 'Within the limits',
    api.RiskStatusStateEnum.NEAR_LIMIT => 'Near a limit',
    api.RiskStatusStateEnum.REACHED => 'Limit reached',
    _ => 'Not known',
  };

  static String riskStateDetail(api.RiskStatusStateEnum state) => switch (state) {
    api.RiskStatusStateEnum.NEAR_LIMIT => '80% or more of a loss limit is used.',
    api.RiskStatusStateEnum.REACHED => 'Orders that add risk are refused.',
    _ => 'Orders that add risk are refused until the figures are known.',
  };

  static String riskUnknown(api.RiskStatusUnknownReasonEnum reason) => switch (reason) {
    api.RiskStatusUnknownReasonEnum.ACCOUNT_VALUE_UNAVAILABLE => 'What the account is worth cannot be read now.',
    _ => 'The account holds a currency the limits cannot be measured in.',
  };

  // More about a test on past prices.

  static const volatility = 'Yearly swing of the results';
  static const sortino = 'Return for each unit of losing days (Sortino)';
  static const profitFactor = 'Won for each unit lost';
  static const turnover = 'Times the capital was traded';
  static const costBurden = 'Costs, of the starting money';
  static const againstHold = 'Difference from buy and hold';
  static const shareOfVolume = 'Largest share of a candle’s volume';
  static const capacity = 'Capital it could roughly carry';
  static const capacityNote =
      'The capital it could carry is a rough estimate from the tested period only, not a promise of what the market '
      'will take.';
  static const completedTrades = 'Completed simulated trades';
  static const completedTradesIntro =
      'Each purchase with the sale that closed it. Returns are of the value bought, after and before costs.';
  static const noCompletedTrades = 'No trade was completed in this test.';
  static const tradesCut = 'The list is cut short. The test made more trades than are shown.';
  static const showTrades = 'Show the trades';
  static String tradeSpan(DateTime from, DateTime to) => '${moment(from)} to ${moment(to)}';
  static String tradePrices(String quantity, String entry, String exit) => '$quantity, from $entry to $exit';
  static String tradeReturn(String net, String gross) =>
      '${signedFraction(net)} after costs, ${signedFraction(gross)} before';
  static String tradeSample(api.BacktestTradeSampleEnum sample, int? fold) => [
    sample == api.BacktestTradeSampleEnum.OUT ? 'On unseen data' : 'On data it was tuned on',
    if (fold != null) 'step $fold',
  ].join(', ');

  /// `0.0125` becomes `+1.25%`. Exact until four decimals of a percent.
  static String signedFraction(String wire) {
    final value = Decimal.tryParse(wire);
    if (value == null) return unknownAmount;
    final rounded = (value * Decimal.fromInt(100)).quantizeToStep(Decimal.parse('0.0001'), Rounding.halfEven);
    final text = percent('$rounded');
    return rounded.isNegative || rounded.isZero ? text : '+$text';
  }

  // The check-up of imported trades. It describes: no wording says what to do, gives a score or names a cause.

  static const checkup = 'Trade check-up';
  static const checkupPeriods = {0: 'Everything you imported', 365: 'The last 12 months', 90: 'The last 90 days'};
  static const checkupUnavailable = 'The server cannot work this out yet.';
  static const checkupNoTrades = 'No trades yet';
  static const checkupNoTradesDetail = 'Add the trade file of your broker to see what it shows.';
  static const checkupNothingInPeriod = 'No trades in this period';
  static const checkupLongerPeriod = 'Choose a longer period.';
  static const noClosedTrade = 'No closed trade yet';
  static const noClosedTradeDetail = 'A trade has a result once what was bought is sold, or the other way round.';
  static String _orders(int count) => count == 1 ? '1 order' : '$count orders';
  static String checkupOrders(int count, DateTime? first, DateTime? last) =>
      first == null || last == null ? _orders(count) : '${_orders(count)}, ${indianDay(first)} to ${indianDay(last)}';

  /// The Indian calendar day of a moment, wherever the reader is.
  static String indianDay(DateTime time) => day(time.toUtc().add(const Duration(hours: 5, minutes: 30)));

  static String resultsIn(String currency) => 'Results in $currency';
  static const afterCharges = 'After estimated charges';
  static const result = 'Result';
  static const chargesNotTakenOff = 'The charges of some trades are not known, so none are taken off.';
  static const beforeCharges = 'Before charges';
  static const chargesNotKnown = 'Not known';
  static const chargesEstimate = 'An estimate, for buying and selling.';
  static const closedTrades = 'Closed trades';
  static String gainedAndLost(int gains, int losses) => '$gains gained, $losses lost';
  static String turnedByCharges(int count) => '${trades(count)} gained before charges and did not after them.';
  static const sideBySide = 'Gains and losses side by side';
  static const gains = 'Gains';
  static const losses = 'Losses';
  static const tradesHead = 'Trades';
  static const average = 'Average';
  static const largest = 'Largest';
  static const checkupNone = 'None';
  static const typicalTimeHeld = 'Typical time held';
  static const typicalMeans = 'Typical means the middle one: half were held for longer and half for less.';

  /// `45 min`, `3 h 5 min` or `12 days`.
  static String held(int? seconds) {
    if (seconds == null) return 'Not known';
    if (seconds < 60) return 'under 1 min';
    final minutes = seconds ~/ 60;
    if (minutes < 60) return '$minutes min';
    if (seconds < Duration.secondsPerDay) {
      return minutes % 60 == 0 ? '${minutes ~/ 60} h' : '${minutes ~/ 60} h ${minutes % 60} min';
    }
    final days = (seconds + Duration.secondsPerDay ~/ 2) ~/ Duration.secondsPerDay;
    return days == 1 ? '1 day' : '$days days';
  }

  static const byTimeHeld = 'By how long you held';
  static String checkupGroup(api.CheckupGroupKind group) => switch (group) {
    api.CheckupGroupKind.SAME_DAY => 'The same day',
    api.CheckupGroupKind.UP_TO_7_DAYS => '1 to 7 days',
    api.CheckupGroupKind.UP_TO_30_DAYS => '8 to 30 days',
    api.CheckupGroupKind.OVER_30_DAYS => 'More than 30 days',
    api.CheckupGroupKind.OPENED_SOON_AFTER_LOSS => 'Opened within an hour after a loss',
  };
  static String tradesGained(int count, int gains) => '${trades(count)}, $gains gained';
  static const afterLossAndGain = 'After a loss and after a gain';
  static const afterLoss = 'After a loss';
  static const afterGain = 'After a gain';
  static String checkupHabit(api.CheckupHabit habit) => switch (habit) {
    api.CheckupHabit.QUICK_REENTRY => 'Bought or opened again within an hour',
    api.CheckupHabit.POSITION_SIZE => 'Typical size of the next order that opened or added',
    api.CheckupHabit.ORDERS_NEXT_DAY => 'Orders on the next day you traded, on average',
  };
  static String checkupFigure(api.CheckupUnit unit, String value, String currency) => switch (unit) {
    api.CheckupUnit.SHARE => percent(switch (Decimal.tryParse(value)) {
      final share? => '${share * Decimal.fromInt(100)}',
      null => null,
    }),
    api.CheckupUnit.AMOUNT => money(api.Money(amount: value, currency: currency)),
    api.CheckupUnit.ORDERS => value.contains('.') ? value.replaceFirst(RegExp(r'\.?0+$'), '') : value,
  };
  static const tooFew = 'Too few';
  static String cases(int count) => count == 1 ? '1 case' : '$count cases';
  static String openedSoonAfterLoss(int count, int gains, String result) =>
      '${trades(count)} opened within an hour after a loss: $gains gained. Together they came to $result.';
  static String casesNeeded(int minimum) =>
      'A figure is shown only with at least $minimum cases on both sides. A difference does not show that one thing '
      'caused the other.';
  static const largestResults = 'Largest results, gains and losses';
  static String largestOf(int shown, int all) => 'The $shown largest of $all.';
  static const notCounted = 'What is not counted';
  static String salesWithoutPurchase(int count) =>
      '${_orders(count)} sold shares that were not bought in the file. What they cost is not known, so that part has '
      'no result. Adding the earlier file completes it.';
  static String endedContracts(int count) =>
      '${count == 1 ? '1 future or option' : '$count futures or options'} ended with no closing trade in the file. An '
      'option that ended worthless is one of these, so some losses may be missing.';
  static String stillHeld(int count) =>
      '${count == 1 ? '1 position is' : '$count positions are'} still held and not counted.';
  static String ordersWithoutTime(int count) =>
      '${_orders(count)} ${count == 1 ? 'has' : 'have'} a date but no time. Those days are left out of what happened '
      'within an hour and of the size of the next order.';
  static const howWorkedOut = 'How this was worked out';
  static String ratesUsed(String version, String basis) => 'Rates used: $version. $basis.';

  // Splits, bonus issues and dividends.

  static const corporateActions = 'Splits, bonuses and dividends';
  static const corporateActionsScheduled = 'The schedule of the simulated market.';
  static const corporateActionsOwn =
      'Only what people of this workspace recorded from their own statements. It is not a list from the exchange and '
      'may be incomplete.';
  static const noCorporateActions = 'None are recorded.';
  static const recordCorporateAction = 'Record one';
  static const recordCorporateActionIntro =
      'Take it from your own broker or company statement. Everyone in this workspace sees it, and imported trades use '
      'it to carry holdings across a split.';
  static const removeRecord = 'Remove this record?';
  static const recordedByPerson = 'Recorded by a person of this workspace, not checked with the exchange';
  static const recordedBySchedule = 'Part of the simulated market';
  static const notYoursToRemove = 'It is still there. Only the person who recorded it can remove it.';
  static const cashPerShare = 'Cash for each share';
  static const sharesAfterSplit = 'Shares after the split';
  static const sharesBeforeSplit = 'Shares before the split';
  static const freeShares = 'Free shares given';
  static const forSharesHeld = 'For this many shares held';
  static const wholeSharesOnly = 'Enter a whole number from 1 to 10000.';
  static const exDateLabel = 'Ex-date';
  static const recordNote = 'Note (optional)';
  static String exDate(DateTime date) => 'Ex-date ${day(date)}';
  static String corporateActionType(api.CorporateActionType type) => switch (type) {
    api.CorporateActionType.SPLIT => 'Split',
    api.CorporateActionType.BONUS => 'Bonus',
    api.CorporateActionType.DIVIDEND => 'Dividend',
  };
  static String corporateAction(api.CorporateAction action) => switch (action.type) {
    api.CorporateActionType.SPLIT => 'Split: ${action.ratioOld} become ${action.ratioNew}',
    api.CorporateActionType.BONUS => 'Bonus: ${action.ratioNew} free for every ${action.ratioOld} held',
    api.CorporateActionType.DIVIDEND => 'Dividend: ${amount(action.cashPerShare, action.currency)} for each share',
  };

  // The assistant.

  static const assistant = 'Assistant';
  static const assistantAccount = 'An account';
  static const assistantInstrument = 'An instrument';
  static const assistantDecisions =
      'To have a decision explained, open it from an order or an opportunity and choose Explain this decision.';
  static const assistantExplain = 'Explain this decision';
  static const assistantRules =
      'No outside AI model is connected. Answers are written from the records by fixed rules.';
  static String assistantModel(String model) =>
      'Answers are written by an outside AI model, $model, from the records listed under each answer. '
      'It can be wrong. It cannot place an order or change a setting.';
  static const assistantNothing = 'The assistant has nothing to offer here.';
  static const assistantQuestion = 'Your question';
  static const assistantQuestionHelp = 'Optional. An outside AI model reads it, so leave out anything private.';
  static const assistantAsk = 'Ask';
  static const assistantReading = 'Reading the records…';
  static const assistantNoStatements = 'There was nothing to say from these records.';
  static const assistantSources = 'Records behind this answer';
  static const assistantOpenRecord = 'Open the record';
  static const assistantTextWithheld =
      'Some text in this record read like an instruction to the assistant and was left out.';
  static const assistantInjection =
      'The question or a record held text that read like an instruction to the assistant. It was not followed.';
  static const unverified = 'Unverified';
  static const unverifiedDetail = 'No record backs this. Do not treat it as a fact.';
  static const assistantUsage = 'Assistant use this month';
  static const month = 'Month';
  static const assistantAnswers = 'Answers';
  static const tokensUsed = 'Model tokens used';
  static const tokensLeft = 'Model tokens left';
  static const assistantCost = 'Cost of the model';

  static String assistantCites(List<String> sources) => 'From ${sources.join(', ')}';
  static String assistantReadAt(DateTime time) => 'Read ${moment(time)}';
  static String assistantAskNext(api.AssistantAgentId agent) => 'Ask: ${assistantAgent(agent)}';
  static String assistantAbsent(String operation, api.AbsenceReason reason) =>
      'Not read, so nothing is said about it: ${_assistantRecord(operation)}. ${absence(reason)}.';

  static String _assistantRecord(String operation) => switch (operation) {
    'getAccount' => 'the account',
    'getRiskPolicy' => 'the risk limits',
    'listHalts' => 'the stops',
    'listRiskEvents' => 'the risk decisions',
    'listOrders' => 'the orders',
    'getPortfolio' => 'the portfolio',
    'getDecisionTimeline' => 'the signed record of the decision',
    'getInstrument' => 'the instrument',
    'listOpportunities' => 'the opportunities',
    _ => operation,
  };

  static String assistantAgent(api.AssistantAgentId agent) => switch (agent) {
    api.AssistantAgentId.ORCHESTRATOR => 'Where to look first',
    api.AssistantAgentId.PRODUCT_SPECIALIST => 'What this instrument is',
    api.AssistantAgentId.RISK_ASSISTANT => 'Risk on this account',
    api.AssistantAgentId.EXECUTION_MONITOR => 'Orders and reconciliation',
    api.AssistantAgentId.SUPPORT_EXPLAINER => 'Why this was decided',
  };

  static String assistantKind(api.AssistantStatementKind kind) => switch (kind) {
    api.AssistantStatementKind.FACT => 'Fact',
    api.AssistantStatementKind.ASSUMPTION => 'Assumption',
    api.AssistantStatementKind.OBSERVATION => 'Observation',
    api.AssistantStatementKind.WARNING => 'Warning',
    api.AssistantStatementKind.ESCALATION_SUGGESTION => 'Ask a person',
    api.AssistantStatementKind.EXCEPTION_TICKET => 'Needs attention',
    api.AssistantStatementKind.PLAN_STEP => 'Next step',
    api.AssistantStatementKind.CANDIDATE_SUGGESTION => 'Candidate, not an order',
  };

  static String assistantStatus(api.AssistantRunStatus status) => switch (status) {
    api.AssistantRunStatus.COMPLETED => 'Answered.',
    api.AssistantRunStatus.MODEL_UNAVAILABLE => 'There is no answer: the model could not be reached.',
    api.AssistantRunStatus.TIMED_OUT => 'There is no answer: the model took too long.',
    api.AssistantRunStatus.REFUSED => 'There is no answer: the model declined.',
    api.AssistantRunStatus.OUTPUT_REJECTED => 'There is no answer: what the model wrote broke the rules for answers.',
    api.AssistantRunStatus.BUDGET_EXCEEDED => 'There is no answer: this month’s budget does not allow it.',
  };

  static String assistantWithheld(int count, api.AssistantWithheldReason reason) =>
      '${count == 1 ? '1 statement is' : '$count statements are'} not shown: ${switch (reason) {
        api.AssistantWithheldReason.UNKNOWN_SOURCE => 'cited a record that was not read',
        api.AssistantWithheldReason.UNSOURCED_NUMBER => 'gave a figure that is not in the records',
        api.AssistantWithheldReason.PROFIT_CLAIM => 'made a claim about returns',
        api.AssistantWithheldReason.CLAIMED_ACTION => 'claimed to have done something',
        api.AssistantWithheldReason.RULE_WAIVER => 'suggested going round a rule',
        api.AssistantWithheldReason.UNVALIDATED_CANDIDATE => 'named a candidate that was not validated',
        api.AssistantWithheldReason.UNKNOWN_AGENT => 'named a helper that does not exist',
        api.AssistantWithheldReason.TOO_MANY => 'more than one answer may hold',
      }}.';

  // What may be traded, and how much was used.

  static const eligibility = 'What may be traded';
  static const eligibilityIntro =
      'What this platform permits for each kind of market. Orders are refused by the same table.';
  static const notLegalAdvice =
      'No lawyer has confirmed this table. It says what the platform permits, not what the law allows, and it is '
      'not legal advice.';
  static const permitted = 'Permitted here';
  static const legallyUnconfirmed = 'Not legally confirmed';
  static const needsConfirming = 'Still to be confirmed or approved:';
  static String permittedWays(int allowed, int all) =>
      allowed == 0 ? 'Not permitted here' : 'Permitted here in $allowed of $all ways';
  static String tableVersion(int version) => 'Version $version of the table';
  static String priceKind(api.PriceKind kind) => switch (kind) {
    api.PriceKind.GENERATED => 'generated prices',
    api.PriceKind.REAL => 'real prices',
  };

  static const usage = 'Usage';
  static const usageIntro =
      'How much this workspace used. These are counts, not charges: there are no plans or prices.';
  static const nothingCounted = 'Nothing was counted in this period.';
  static String lastDays(int days) => 'Last $days days';
  static String usagePeriod(DateTime from, DateTime to) => '${day(from)} to ${day(to)}, days in UTC';
  static String usageMeter(api.UsageMeter meter) => switch (meter) {
    api.UsageMeter.ORDER_CHECKS => 'Orders checked by risk',
    api.UsageMeter.FILLS => 'Simulated fills',
    api.UsageMeter.BACKTESTS => 'Finished tests on past prices',
    api.UsageMeter.IMPORTS => 'Trade files booked',
  };

  // Notes on an account or an order.

  static const notes = 'Notes';
  static const note = 'Note';
  static const writeNote = 'Write a note';
  static const changeNote = 'Change the note';
  static const removeNote = 'Remove this note?';
  static const noNotes = 'No notes yet. Write down why you traded and what you learned.';
  static const noNotesOnOrder = 'No notes on this order.';
  static const noteReaders = 'Everyone with access to this account can read it. Only you can change or remove it.';
  static const allNotes = 'Show all';
  static const noteChanged = 'changed';
  static const bySomeoneElse = 'by someone else';
  static const seeOrder = 'See the order';
  static const tags = 'Tags (optional)';
  static const tagsHelp = 'Separate them with commas, for example: breakout, late entry.';
  static const tooManyTags = 'At most 10 tags.';
  static const noteChangedSince = 'The note has changed since you opened it. Go back to see how it stands now.';
  static String notesTagged(String tag) => 'Notes tagged $tag';
  static String notATag(String word) =>
      '“$word” cannot be a tag. Use up to 24 letters, digits, hyphens or underscores.';

  // A finished order against the ledger's books.

  static const books = 'Check against the books';
  static const ledgerAgrees = 'They agree';
  static const ledgerDiffers = 'A difference was found';
  static const booksNotCompared = 'The ledger has not compared this order yet.';
  static const booksNotAdjusted = 'Nothing was changed to make them agree.';
  static const agrees = 'Agrees';
  static const differs = 'Differs';
  static String bookCheck(api.ReconciliationCheckNameEnum check) => switch (check) {
    api.ReconciliationCheckNameEnum.FILL => 'Quantity filled',
    api.ReconciliationCheckNameEnum.POSITION => 'Position held',
    api.ReconciliationCheckNameEnum.CASH => 'Cash moved, with charges',
  };
  static String expectedAndFound(String? expected, String? found) =>
      'Expected ${amount(expected)}, found ${amount(found)}.';
  static String comparedAt(DateTime at) => 'Compared ${moment(at)}';

  // What splits, bonus shares and dividends did to an account.

  static const adjustmentsImported =
      'A trade file does not list these. Record them from your own statements on the instrument’s page in Markets, so '
      'that quantities are right. They are not checked with the exchange.';
  static const noAdjustments = 'None are counted in this account yet.';
  static const dividendsBeforeTax = 'Dividends before tax';

  /// `120.00 INR received` or `120.00 INR owed`. Null when nothing was paid or owed.
  static String? dividendCash(api.Money cash) {
    final value = Decimal.tryParse(cash.amount);
    if (value == null || value.isZero) return null;
    final size = api.Money(amount: cash.amount.replaceFirst('-', ''), currency: cash.currency);
    return '${money(size)} ${value.isNegative ? 'owed' : 'received'}';
  }

  static String adjustment(api.PositionAdjustment a) {
    final what = '${day(a.exDate)} ${corporateActionType(a.type)}';
    if (a.cash case final cash?) {
      return '$what: ${dividendCash(cash) ?? money(cash)} on ${amount(a.quantityBefore)} held';
    }
    final left = Decimal.tryParse(a.fractionNotCarried);
    return [
      '$what: quantity went from ${amount(a.quantityBefore)} to ${amount(a.quantityAfter)}.',
      if (left == null || !left.isZero)
        '${amount(a.fractionNotCarried)} of a share was left over. Companies pay cash for that, and the amount is not '
            'known here.',
    ].join(' ');
  }

  // Bringing an account to wanted shares.

  static const rebalance = 'Rebalance';
  static const rebalanceIntro =
      'Say what percentage of the capital each instrument should be, and see which orders would get there. Nothing is placed '
      'until you place each order yourself.';
  static const rebalanceNeedsPermission =
      'Rebalancing stays inside an approved bot permission. Propose one under Risk first.';
  static const toSpread = 'Capital to spread';
  static const sharesHelp =
      'Leave a percentage empty to leave that instrument alone. Zero sells what is held. They may add up to less than '
      '100%.';
  static const shareWrong = 'Enter a number from 0 to 100.';
  static const sharesOverHundred = 'The percentages add up to more than 100%.';
  static const seeProposal = 'See the proposal';
  static const proposal = 'Proposal';
  static const notAllocated = 'Not allocated';
  static const nothingToDo = 'nothing to do';
  static const notProposed = 'no order proposed';
  static const wantedShare = 'Wanted';
  static const heldNow = 'Held now';
  static const openInTicket = 'Open in the order ticket';
  static const orderWasPlaced = 'An order was placed from this line.';
  static const proposalNote =
      'Prices move, so ask again if this is no longer fresh. Place sales first if a purchase needs their money. Each '
      'order is checked again when you review it. This is arithmetic on your own percentages, not advice.';
  static String shareOf(String symbol) => '$symbol, part of the capital';

  static const evidenceCard = 'Evidence Card';
  static const evidenceFor = 'Evidence for';
  static const notJudged = 'Not judged';
  static const lookFurtherBack = 'Look further back';
  static const seeAllResults = 'See all its results';
  static const otherVersionsDoNotCount = 'Results of another version do not count for it.';
  static String noEvidence(int version) => 'Version $version has no finished test, so nothing supports it yet.';
  static String noRecentEvidence(int version) => 'The newest tests hold no finished result for version $version.';
  static String evidenceFrom(int version, {required bool check}) =>
      'From the newest ${check ? 'final check' : 'test'} of version $version, whether it went well or not.';
  static const testData = 'Test data';
  static const seenWhileTuning = 'Seen while tuning';
  static const no = 'No';
  static const possibly = 'Possibly';
  static const dataVersion = 'Data version';
  static const rulesVersion = 'Rules version';
  static const testEngine = 'Test engine';
  static const againstSimpler = 'Against doing something simpler';
  static const strategyAfterCosts = 'This strategy, after costs';
  static const likelyRange = 'Likely range (90%)';
  static const buyingAndHolding = 'Buying and holding';
  static const keepingCash = 'Keeping cash';
  static const hadToBeat = 'It had to beat';
  static const largestFallHolding = 'Same, buying and holding';
  static const yearlySwings = 'Yearly swings';
  static const timeAtRisk = 'Time with money at risk';
  static const limits = 'Limits';
  static const sellsAfterFall = 'Sells after a fall of';
  static const sellsAfterFallFromTop = 'Sells after a fall from the top of';
  static const movesStopToCost = 'Moves the stop up to the cost after a rise of';
  static const sellsPartAfterRise = 'Sells a part once after a rise of';
  static const partSoldThen = 'The part sold then';
  static const sellsAfterRise = 'Sells after a rise of';
  static const noStopLoss = 'The rules have no stop loss, so a position can keep falling until the rules sell it.';
  static const judgedOnTuned = 'It was judged on prices it may have been tuned to, which proves little.';
  static String unpaidPurchases(int count) =>
      '${count == 1 ? '1 time' : '$count times'} the rules wanted to buy and the money left did not pay for one lot. '
      'Those purchases are missing here, so this result says little about the rules.';
  static const pastIsPast = 'Past results do not tell what comes next.';
  static String restsOnTrades(int trades) =>
      'It rests on $trades ${trades == 1 ? 'trade' : 'trades'}. Fewer trades prove less.';
  static String triedBefore(int times, {required bool check}) =>
      '$times earlier ${check ? 'final check' : 'test'}${times == 1 ? '' : 's'} of this strategy. '
      'The more that are tried, the more likely one looks good by luck.';
  static String tooLargeBeyond(String amount) =>
      'Beyond about $amount its orders would be too large for the volume in the test.';
  static String evaluationStatus(api.ExperimentResultStatusEnum status) => switch (status) {
    api.ExperimentResultStatusEnum.REGISTERED => 'Waiting to start',
    api.ExperimentResultStatusEnum.RUNNING => 'Running',
    api.ExperimentResultStatusEnum.AWAITING_SIGN_OFF => 'Met its plan, not yet confirmed',
    api.ExperimentResultStatusEnum.PASSED => 'Passed and confirmed',
    api.ExperimentResultStatusEnum.FAILED => 'Did not pass',
  };
  static String evaluationBaseline(api.ExperimentProtocolBaselineEnum baseline) => switch (baseline) {
    api.ExperimentProtocolBaselineEnum.BUY_AND_HOLD => buyingAndHolding,
    api.ExperimentProtocolBaselineEnum.CASH => keepingCash,
    api.ExperimentProtocolBaselineEnum.NO_TRADE => 'Not trading',
  };

  /// A long hash shortened to its two ends.
  static String shorten(String value) =>
      value.length <= 17 ? value : '${value.substring(0, 10)}…${value.substring(value.length - 6)}';

  static const privacy = 'Privacy';
  static const countScreens = 'Count which screens I open';
  static const noticeChanged = 'The notice has changed, so your answer was not saved. Read it and choose again.';

  static const approval = 'Approval';
  static const approvalIntro =
      'A bot runs only an approved version. A decision is made once and covers exactly the rules of that version; '
      'changed rules are a new version and need their own.';
  static const versionInForce = 'In force';
  static const versionApproved = 'Approved';
  static const versionRejected = 'Rejected';
  static const versionUndecided = 'Not approved';
  static const secondPersonApproves =
      'A second person approves a version: a risk officer or workspace administrator who did not write it.';
  static const suspendedNoApproval = 'The strategy is suspended, so no version of it can be approved.';
  static const ownReview = 'Your own review, not an independent one';
  static const authorsReview = 'The author’s own review, not an independent one';
  static const reviewedByYou = 'Reviewed by you, who did not write it';
  static const reviewedBySecond = 'Reviewed by a second person';
  static const reviewingOwn =
      'You wrote this version, so this is your own review. It is not recorded as an independent one.';
  static const whatItDoes = 'What this version does';
  static const noVersionSummary = 'The server gave no description of this version. Read its saved rules below.';
  static const savedRules = 'Every rule as saved';
  static const rulesAsCode = 'Show the rules as code';
  static const reviewNote = 'Note (optional)';
  static const reject = 'Reject';
  static const decidedOnce = 'This cannot be changed afterwards. An approval says nothing about future results.';
  static const versionNotApproved = 'This version has not been approved, so no bot can be started on it.';
  static const goToApproval = 'Go to its approval';
  static String reviewVersion(int version) => 'Review version $version';
  static String approveVersion(int version) => 'Approve version $version';
  static String useVersion(int version) => 'Use version $version';

  static const guidedStart = 'Guided start';
  static const guidedStartIntro =
      'Say how much to use and how much you can accept to lose. The system tests strategies, sets the limits and can '
      'then run by itself with simulated money.';
  static const guidedQuestions = 'Two questions';
  static const guidedAmount = 'Amount the bot may use (INR)';
  static const guidedAmountHint = 'Simulated money. The bot cannot spend more than this.';
  static const guidedLoss = 'Loss you can accept';
  static const guidedLosses = {
    '5': 'Small: up to 5% of the amount',
    '10': 'Medium: up to 10% of the amount',
    '20': 'Larger: up to 20% of the amount',
  };
  static const guidedLossHint = 'The next page shows this as an amount in rupees before anything starts.';
  static const guidedPromises = [
    'The system tests a fixed list of strategies on past prices with your amount, after costs, in crypto and in shares. A strategy trades all the coins together.',
    'It suggests one only if it passed the checks. Often none does, and then it says so.',
    'No bot or strategy can promise a profit. Nothing starts before you confirm.',
  ];
  static const guidedTest = 'Test strategies for me';
  static const guidedFirstAccountName = 'My paper account';
  static String guidedRunsOn(String name) => 'It runs on your paper account “$name”.';
  static const guidedMakesAccount =
      'You have no paper account in rupees yet, so one named “$guidedFirstAccountName” with simulated money is made '
      'for you.';
  static const guidedNoAccountRole =
      'A guided start needs a paper account in rupees, and your role cannot make one. Ask a workspace administrator '
      'for one.';
  static const guidedFirstLimits =
      'This account has no risk limits yet. Your confirmation also sets these, so you do not have to work them out.';
  static const guidedLimitsYouApprove = 'The limits you approve';
  static const guidedNoLimits =
      'No risk limits are set for this account, so every order would be refused. A workspace administrator or risk '
      'officer has to set them first.';
  static const guidedGoOn = 'Go on where you left';
  static const guidedGoOnTesting = 'Your guided start is testing strategies now.';
  static String guidedGoOnReady(DateTime made) => 'Your guided start of ${moment(made)} is tested and ready to read.';
  static const guidedGoOnRunning = 'It runs by itself. Another guided start is only needed if you want other numbers.';
  static const guidedAutopilotOn = 'Your autopilot is on';
  static const guidedOpenAutopilot = 'Open the autopilot';
  static const guidedResume = 'Continue';

  // What to do next, in the words of the web app. The steps themselves come from the server.
  static const nextSteps = 'What to do next';
  static const nextStepsNone = 'Nothing is waiting for you. What runs by itself goes on when you close the app.';
  static const nextStepsNotComplete =
      'A part of the platform did not answer just now, so there may be more to do than is shown here. It is checked '
      'again every minute.';
  static String stepKind(api.NextStepKindEnum kind) => switch (kind) {
    api.NextStepKindEnum.ACT => 'Needs you',
    api.NextStepKindEnum.WAIT => 'Nothing to do',
    api.NextStepKindEnum.OFFER => 'You could do this',
  };

  /// What the button of a step says. One this version does not know gets no button.
  static String? stepAction(String? action) => switch (action) {
    'GUIDED_START' => startWithTwoQuestions,
    'OPEN_GUIDED_START' => 'Open the guided start',
    'SET_LIMITS' => seeCarefulLimits,
    'OPEN_RISK' => 'Open the Risk screen',
    'OPEN_BOT' => 'Open the bot',
    'OPEN_ORDER' => 'See why',
    'OPEN_ORDERS' => 'See orders',
    'OPEN_PORTFOLIO' => 'See portfolio',
    _ => null,
  };
  static const startWithTwoQuestions = 'Start with two questions';
  static const askAssistant = 'Ask the assistant';
  static const readGuide = 'Read the user guide';
  static const seeCarefulLimits = 'See careful limits';
  static const carefulLimits = 'Careful limits';
  static const useTheseLimits = 'Use these limits';
  static const chooseOwnLimits = 'Choose my own on the Risk screen';
  static const guidedToRisk = 'Set limits on the Risk screen';
  static const guidedOnlyRupees = 'A guided start needs a paper account in rupees.';
  static const guidedLimits = 'Your limits';
  static const guidedLossAccepted = 'Loss you accept';
  static const guidedInUse = 'In holdings at once, at most';
  static String guidedOfTheAmount(String percent) => '$percent of the amount';
  static const guidedStop = 'Each position is sold at';
  static String guidedBelowCost(String percent) => '$percent below its cost';
  static const guidedLossLimit = 'No more buying after closed losses of';
  static const guidedDecision = 'What the system decided';
  static String guidedTesting(int done, int count) =>
      'Testing $count strategies with your amount: $done of $count done. This usually takes a minute or two.';
  static const guidedSuggested = 'One strategy suggested';
  static const guidedNone = 'No strategy passed';
  static const guidedNoneDetail =
      'Not trading is a decision too. A strategy that fails its test on past prices has given no reason to be trusted '
      'with money.';
  static const guidedStopped = 'Stopped';
  static String guidedTried(int count) => 'Every strategy tested ($count)';
  static String guidedOn(String title, String symbol) => '$title on $symbol';
  static String guidedMarket(api.GuidedMarket market) => switch (market) {
    api.GuidedMarket.CRYPTO_SPOT => 'Crypto',
    api.GuidedMarket.SHARES => 'Shares and ETFs',
  };
  static const guidedWaiting = 'Waiting';
  static const guidedNowTesting = 'Testing';
  static const guidedNotTested = 'Could not be tested';
  static const guidedPassedSuggested = 'Passed, suggested';
  static const guidedPassed = 'Passed the checks';
  static const guidedNotPassed = 'Did not pass';
  static const guidedFigures = 'See the figures';
  static const guidedChecksAndFigures = 'Checks and figures';
  static const guidedEarlier = 'Earlier tests of these rules';
  static const guidedContinue = 'Read it and decide';
  static const guidedPractice = 'Practice run';
  static String guidedPracticeDetail(String title, String symbol) =>
      'No strategy passed, so none is suggested. If you want to see how a bot works, you can run “$title” on $symbol as '
      'practice. It did not pass its test. It is the one that fell least in the test, and it runs with simulated money '
      'inside your limits.';
  static const guidedPracticeAsk = 'Set up a practice run';
  static const guidedAgain = 'Start again with other numbers';
  static const guidedAgainDetail =
      'Each new start tests the same strategies again and is counted as a further attempt.';
  static const guidedPracticeWarning =
      'This is a practice run. These rules did not pass their test, so the system does not suggest them. The bot is '
      'named “Practice” wherever it appears.';
  static String _guidedPermission(int days, String capital, String loss) =>
      'allow the bot to place simulated orders by itself for $days days: at most $capital in use, and no more buying '
      'once closed trades have lost $loss. Every order still passes the risk check. You can pause or stop the bot, '
      'withdraw this, or use the emergency stop at any time.';
  static String guidedConfirmAlone(int days, String capital, String loss) =>
      'By confirming you approve exactly these rules as your own review, not an independent one, and '
      '${_guidedPermission(days, capital, loss)}';
  static String guidedConfirmTogether(int days, String capital, String loss) =>
      'By confirming you ask a second person to approve exactly these rules and to '
      '${_guidedPermission(days, capital, loss)}';
  static const guidedAgree =
      'I have read the rules and the evidence, and allow the bot to trade simulated money inside these limits';
  static const guidedAgreePractice =
      'I understand this is practice with rules that did not pass, and allow the bot to trade simulated money inside '
      'these limits';
  static const guidedAgreeHint =
      'It does not ask before each order. It can lose money, up to and beyond the loss you accept if a price jumps.';
  static const guidedStartBot = 'Start the bot';
  static const guidedStartPractice = 'Start the practice bot';
  static const guidedAskSecond = 'Ask for approval';

  /// The same name as on the web. The server takes at most 80 characters.
  static String guidedBotName(String title, String symbol, {required bool practice}) {
    final name = '${practice ? 'Practice' : 'Guided'}: ${title.split(':').first} on $symbol';
    return name.length > 80 ? name.substring(0, 80) : name;
  }

  static const guidedSecondPerson = 'Waiting for a second person';
  static const guidedSecondPersonDetail =
      'In a workspace with several people, a second person approves the rules and the bot’s limits: a risk officer or '
      'workspace administrator who did not write them. Nothing has been started. Check again here once they have, or '
      'create the bot later from the approved version.';
  static const guidedCheckAgain = 'Check again';
  static const guidedRejected =
      'The rules or the permission were rejected or withdrawn, so this bot cannot be started.';
  static const guidedChanged = 'These rules are no longer the ones that were tested. Start again.';
  static const guidedNote = 'Approved in the guided start.';
  static const guidedPracticeNote = 'Practice run: these rules did not pass the research gate.';
  static const guidedKept = 'Steps already done are kept. Press the button again to carry on from where it stopped.';
  static const guidedMadeNotStarted = 'The bot was created with its limits, but it could not be started.';

  // A guided start that runs by itself, in the words of the web app.
  static const autopilot = 'Autopilot';
  static const autopilotOffer = 'Let it run by itself';
  static String autopilotOnce(int days) =>
      'You confirm once. After that the platform does the rest for $days days, also when this app is closed:';
  static const autopilotDoes = [
    'Every day it repeats the tests on newer prices. Fixed rules name the one strategy that may buy, or none.',
    'The bot of that strategy buys and sells by its own rules. Every order still passes the risk check.',
    'When a strategy stops passing, its bot stops buying and only sells what it holds.',
    'When no strategy passes, or a daily check is overdue, nothing is bought and the money stays in cash. That is a '
        'normal outcome.',
  ];
  static String autopilotRules(int count) => 'The rules you approve ($count)';
  static const autopilotEvidence = 'See the evidence';
  static const autopilotPractice = 'Also trade while no strategy passes, as practice';
  static const autopilotPracticeHint =
      'Then the strategy that fell least trades simulated money although it did not pass its test. Its bots carry '
      '“practice allowed” in their name.';
  static String autopilotLimits(String capital, String loss) =>
      'All bots together may use at most $capital, and buy no more once closed trades have lost $loss. You can turn it '
      'off, stop a bot, withdraw the permission or use the emergency stop at any time.';
  static String autopilotOrderLimit(String limit, String order) =>
      'This account allows a single order of at most $limit. A bot of this plan can ask for an order of about $order, '
      'and the risk check would refuse it. Raise the largest single order to at least that, or make a guided start '
      'with a smaller amount. The guided start does not change limits that are already set.';
  static const guidedChangeLimits = 'Change limits on the Risk screen';
  static const autopilotAgree =
      'I approve these rules as my own review, not an independent one, and let the platform trade simulated money '
      'inside these limits by itself';
  static const autopilotTurnOn = 'Turn on the autopilot';
  static const autopilotNotLoaded = 'It cannot be started until this has loaded. Nothing has been started.';
  static const autopilotNote = 'Approved for the autopilot. It lets these rules buy only while they pass their test.';
  static const autopilotPracticeNote =
      'Approved for the autopilot, with practice allowed: these rules may also buy simulated money while they do not '
      'pass their test.';
  static const autopilotOneBot = 'Set up one bot myself instead';
  static const autopilotOneBotDetail = 'One strategy, which is not tested again each day. You decide when it stops.';

  /// The same name as on the web. The server takes at most 80 characters.
  static String autopilotBotName(String title, String symbol, {required bool practice}) {
    final name = 'Autopilot${practice ? ', practice allowed' : ''}: ${title.split(':').first} on $symbol';
    return name.length > 80 ? name.substring(0, 80) : name;
  }

  static const autopilotOn = 'On';
  static const autopilotOff = 'Off';
  static const autopilotPracticeChip = 'Practice';
  static const autopilotCash = 'Waiting in cash';
  static const autopilotEnded = 'It buys nothing more';
  static const autopilotUnfinished = 'The setup is not finished: not every strategy has a running bot yet.';
  static const autopilotFinish = 'Finish the setup';
  static const autopilotChecked = 'Last completed check';
  static const autopilotChecks = 'Daily checks so far';
  static const autopilotValid = 'Buying ends without a check by';
  static const autopilotEnds = 'Permission ends';
  static const autopilotTurnedOff = 'Turned off';
  static String autopilotLate(DateTime tried) =>
      'The last check, at ${moment(tried)}, could not be completed. It is tried again every six hours.';
  static const autopilotLuck =
      'The more often tests are repeated, the likelier one passes by luck. A pass is not a forecast of profit.';
  static const autopilotBots = 'Its bots';
  static const autopilotNoBots = 'None on this account.';
  static const autopilotLastCheck = 'The last daily check';
  static const autopilotPassed = 'Passed';
  static String autopilotFall(String percent) => 'Largest fall in the test: $percent.';
  static String autopilotTestedTo(String day) => 'Tested up to $day.';
  static const autopilotChanges = 'What it changed, newest first';
  static const autopilotTurnOff = 'Turn off the autopilot';
  static const autopilotOffDetail =
      'It cannot be turned on again for this guided start. Its bots buy nothing more and still sell what they hold by '
      'their own rules.';
  static const autopilotOffForGood = 'Turn it off for good';
  static const autopilotKeep = 'Keep it on';
  static const botWaiting = 'Waiting';
  static String botWaitingFor(String reason) => 'Waiting: $reason';
  static const botAutopilot = 'See the autopilot this bot belongs to';
  static const seeBots = 'See the bots';
  static const seePositions = 'See what this account holds';

  /// A moment in UTC, to the second: `2026-12-23 10:15:00 UTC`.
  static String moment(DateTime time) {
    final utc = time.toUtc().toIso8601String();
    return '${utc.substring(0, 10)} ${utc.substring(11, 19)} UTC';
  }

  /// `paper_trading` becomes `Paper trading`, `RISK_OFFICER` becomes `Risk officer`.
  static String humanise(String code) {
    final words = code.replaceAll(RegExp(r'[_\-.]+'), ' ').trim().toLowerCase();
    return words.isEmpty ? code : words[0].toUpperCase() + words.substring(1);
  }

  static String failureTitle(ApiFailure failure) => switch (failure.kind) {
    ApiFailureKind.offline => 'Cannot reach the server',
    ApiFailureKind.unauthenticated => sessionEnded,
    ApiFailureKind.rejected => failure.title ?? 'The server refused the request',
    ApiFailureKind.server => 'The server had a problem',
    ApiFailureKind.unexpected => 'Something unexpected happened',
  };

  /// During sign-in a refusal means a wrong password or code, and the server says which.
  static String signInFailure(ApiFailure failure) => switch (failure.kind) {
    ApiFailureKind.unauthenticated ||
    ApiFailureKind.rejected => failure.detail ?? failure.title ?? failureTitle(failure),
    _ => '${failureTitle(failure)}. ${failureDetail(failure)}'.trim(),
  };

  static String failureDetail(ApiFailure failure) => switch (failure.kind) {
    ApiFailureKind.offline => 'Check your connection and try again.',
    ApiFailureKind.server => 'Try again in a moment.',
    _ => failure.detail ?? '',
  };
}
