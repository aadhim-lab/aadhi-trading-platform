import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_sdk/aadhi_sdk.dart' show Decimal;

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
  static const importTrades = 'Import trades';
  static const importIntro =
      'Add your own trade history from a Zerodha tradebook file. It is read-only history: nothing here places an order.';
  static const importAccountHint = 'Imported trades go to an imported account, apart from paper trading.';
  static const newImportedAccount = 'New imported account';
  static const newAccountName = 'Name of the new account';
  static const defaultImportAccountName = 'Zerodha history';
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
  static const rowsLeftOut = 'Rows left out';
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

  static String money(api.Money? money) => money == null ? noPrice : amount(money.amount, money.currency);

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
    api.AbsenceReason.NOT_YET_AVAILABLE => noPriceYet,
    api.AbsenceReason.NOT_LICENSED => noLicensedPrice,
    api.AbsenceReason.NOT_PROVIDED => 'Not provided',
    api.AbsenceReason.REDACTED => 'Hidden',
    api.AbsenceReason.UNVERIFIABLE => 'Cannot be verified',
  };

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
    ApiFailureKind.server => 'Nothing was changed. Try again in a moment.',
    _ => failure.detail ?? '',
  };
}
