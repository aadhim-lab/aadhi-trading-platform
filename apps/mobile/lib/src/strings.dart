import 'package:aadhi_contracts/api.dart' as api;

import 'api/backend.dart';

/// Every word the app shows, in one place, so the phone apps and the web app can keep the
/// same wording. The product name is never written here; it comes from the brand.
abstract final class Strings {
  static const signIn = 'Sign in';
  static const signOut = 'Sign out';
  static const home = 'Home';
  static const accounts = 'Accounts';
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
  static const signedInAs = 'Signed in as';
  static const server = 'Server';
  static const about = 'About';
  static const reference = 'Reference';

  static String modeName(api.ExecutionMode mode) => switch (mode) {
    api.ExecutionMode.RESEARCH => 'Research',
    api.ExecutionMode.PAPER => 'Paper trading',
    api.ExecutionMode.ASSISTED => 'AI-assisted',
    api.ExecutionMode.AUTONOMOUS => 'Autonomous',
  };

  static String accountKind(api.AccountKind kind) => switch (kind) {
    api.AccountKind.PAPER => 'Paper account',
    api.AccountKind.IMPORTED => 'Imported account',
  };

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
