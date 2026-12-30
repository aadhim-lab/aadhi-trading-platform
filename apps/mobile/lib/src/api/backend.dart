import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';

import 'package:aadhi_contracts/api.dart' as api;
import 'package:crypto/crypto.dart' show sha256;
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;

import 'read_again.dart';
import 'screen_lag.dart';

/// Why a call to the backend failed, in a form a screen can show.
///
/// Screens switch on [code] (the contract's stable error code), never on the text.
class ApiFailure implements Exception {
  const ApiFailure({
    required this.kind,
    this.status,
    this.code,
    this.title,
    this.detail,
    this.traceId,
    this.fields = const [],
    this.reasonCodes = const [],
  });

  final ApiFailureKind kind;
  final int? status;
  final String? code;
  final String? title;
  final String? detail;

  /// Quote this to support; it finds the request in the server logs.
  final String? traceId;

  /// What was wrong with each field, as the server put it.
  final List<({String field, String message})> fields;

  /// Why it was refused, as the contract's reason codes.
  final List<String> reasonCodes;

  /// The session is not accepted any more. A missing fresh code is not that: see [needsStepUp].
  bool get isUnauthenticated => kind == ApiFailureKind.unauthenticated && !needsStepUp;
  bool get needsStepUp => code == 'MFA_REQUIRED';
  bool get isForbidden => code == 'FORBIDDEN';
  bool get isNotFound => code == 'NOT_FOUND';

  /// The change was made to an older version than the server holds now.
  bool get isOutdated => status == HttpStatus.preconditionFailed;

  /// True when the server may have acted although no usable answer arrived.
  bool get isOutcomeUnknown => switch (kind) {
    ApiFailureKind.offline || ApiFailureKind.server || ApiFailureKind.unexpected => true,
    ApiFailureKind.unauthenticated || ApiFailureKind.rejected => false,
  };

  @override
  String toString() => 'ApiFailure($kind, status: $status, code: $code, trace: $traceId)';
}

enum ApiFailureKind { offline, unauthenticated, rejected, server, unexpected }

/// The one way the app talks to the backend: the client generated from the contract, with
/// the access token attached and every failure turned into an [ApiFailure].
///
/// The app holds no trading logic. It sends requests and shows what the server decided.
class Backend {
  Backend({required String baseUrl, http.Client? httpClient, this.timeout = const Duration(seconds: 20)})
    : _bearer = api.HttpBearerAuth() {
    _bearer.accessToken = () => _accessToken ?? '';
    _client = api.ApiClient(basePath: baseUrl, authentication: _bearer);
    _client.client = ReadAgainClient(httpClient ?? http.Client());
    _client.addDefaultHeader('Accept', 'application/json, application/problem+json');
    _control = api.ControlApi(_client);
    _data = api.DataApi(_client);
    _ledger = api.LedgerApi(_client);
    _ingress = api.IngressApi(_client);
    _risk = api.RiskApi(_client);
    _oms = api.OmsApi(_client);
    _passport = api.PassportApi(_client);
    _research = api.ResearchApi(_client);
    _tca = api.TcaApi(_client);
    _replay = api.ReplayApi(_client);
    _assistant = api.AssistantApi(_client);
  }

  final api.HttpBearerAuth _bearer;
  late final api.ApiClient _client;
  late final api.ControlApi _control;
  late final api.DataApi _data;
  late final api.LedgerApi _ledger;
  late final api.IngressApi _ingress;
  late final api.RiskApi _risk;
  late final api.OmsApi _oms;
  late final api.PassportApi _passport;
  late final api.ResearchApi _research;
  late final api.TcaApi _tca;
  late final api.ReplayApi _replay;
  late final api.AssistantApi _assistant;
  final Duration timeout;
  late final _lag = ScreenLag();

  /// A 10 MB file on a slow connection needs longer than an ordinary call.
  static const uploadTimeout = Duration(minutes: 2);
  String? _accessToken;

  String get baseUrl => _client.basePath;

  /// Held in memory only. The session keeps the stored copy in the Keystore or Keychain.
  set accessToken(String? value) => _accessToken = value;

  /// Called when the server answers 401 to a signed-in call. Returns true when it obtained
  /// a new access token, and the call is then sent once more.
  Future<bool> Function()? onAccessExpired;
  Future<bool>? _renewal;

  // Sign-in. None of these send the access token, and a 401 from them means "wrong
  // password or code", never "session ended".

  Future<api.SignInResult> signIn({required String email, required String password, required String deviceName}) =>
      _call(() => _control.signIn(api.SignInRequest(email: email, password: password, deviceName: deviceName)));

  Future<api.TokenPair> verifyMfa({required String mfaToken, String? code, String? recoveryCode}) =>
      _call(() => _control.verifyMfa(api.MfaVerify(mfaToken: mfaToken, code: code, recoveryCode: recoveryCode)));

  Future<api.TotpEnrolment> startTotpEnrolment(String mfaToken) =>
      _call(() => _control.startTotpEnrolment(api.TotpEnrolmentStart(mfaToken: mfaToken)));

  Future<api.TotpEnrolmentResult> confirmTotpEnrolment({required String mfaToken, required String code}) =>
      _call(() => _control.confirmTotpEnrolment(api.TotpEnrolmentConfirm(mfaToken: mfaToken, code: code)));

  /// Opens one live connection, once, within 30 seconds.
  Future<api.StreamTicket> streamTicket() => _signedIn(_control.createStreamTicket);

  Future<api.TokenPair> refreshSession(String refreshToken) =>
      _call(() => _control.refreshSession(api.RefreshRequest(refreshToken: refreshToken)));

  Future<void> signOut(String refreshToken) async {
    await _call<bool>(() async {
      await _control.signOut(api.RefreshRequest(refreshToken: refreshToken));
      return true;
    });
  }

  /// What an invited person reads and agrees to first. Needs no sign-in.
  Future<api.BetaNotice> betaNotice() => _call(_control.getBetaNotice);

  /// Sets the name and password of an invited person, who agreed to this version of the
  /// notice. They sign in next.
  Future<api.User> acceptInvitation({
    required String token,
    required String name,
    required String password,
    required int noticeVersion,
  }) => _call(
    () => _control.acceptInvitation(
      api.InvitationAccept(invitationToken: token, displayName: name, password: password, noticeVersion: noticeVersion),
    ),
  );

  // Proving who is there. A 401 from these means a wrong code or password, which looks the
  // same as an expired token. So the token is checked, and renewed when needed, just before,
  // and the call itself is sent once: a second try would count as another wrong guess.

  /// Confirms a fresh authenticator code. The server then allows sensitive changes for a few
  /// minutes.
  Future<void> stepUp(String code) async {
    await me();
    await _call(() => _control.stepUp(api.StepUp(code: code)));
  }

  /// Signs out every other session. Needs [stepUp] first.
  Future<void> changePassword({required String current, required String next}) async {
    await me();
    await _call<bool>(() async {
      await _control.changePassword(api.PasswordChange(currentPassword: current, newPassword: next));
      return true;
    });
  }

  // Signed-in calls.

  Future<api.Me> me() => _signedIn(() => _control.getMe());

  /// Whether this person allowed counting which screens they open, and the notice to show.
  Future<api.ProductAnalytics> productAnalytics() => _signedIn(_control.getProductAnalytics);

  Future<api.ProductAnalytics> setProductAnalytics({
    required bool allowed,
    required int noticeVersion,
    required String key,
  }) => _signedIn(
    () => _control.setProductAnalytics(key, api.ProductAnalyticsChoice(allowed: allowed, noticeVersion: noticeVersion)),
  );

  /// Counts one opened screen. Only for a person who allowed it.
  Future<void> recordScreen(api.ProductClient client, api.ProductScreen screen) => _signedIn(
    () => _control.recordProductEvents(newIdempotencyKey(), api.ProductEvents(client: client, screens: [screen])),
  );

  Future<api.AccountPage> accounts({String? cursor}) => _signedIn(() => _control.listAccounts(cursor: cursor));

  Future<api.Account> account(String id) => _signedIn(() => _control.getAccount(id));

  /// Every account the caller may see, across pages.
  Future<List<api.Account>> allAccounts() async {
    final all = <api.Account>[];
    String? cursor;
    do {
      final page = await accounts(cursor: cursor);
      all.addAll(page.items);
      cursor = page.items.isEmpty ? null : page.nextCursor;
    } while (cursor != null);
    return all;
  }

  // The workspace's people and its record of changes, for administrators. A change to a person
  // answers [ApiFailure.needsStepUp] until a fresh code was confirmed with [stepUp].

  /// Everyone in the workspace, across pages.
  Future<List<api.Member>> allMembers() async {
    final all = <api.Member>[];
    String? cursor;
    do {
      final page = await _signedIn(() => _control.listMembers(cursor: cursor, limit: 100));
      all.addAll(page.items);
      cursor = page.items.isEmpty ? null : page.nextCursor;
    } while (cursor != null);
    return all;
  }

  Future<List<api.Invitation>> invitations() async => (await _signedIn(_control.listInvitations)).items;

  /// The answer holds the invitation's secret, once. A repeated request gets it back empty.
  Future<api.InvitationIssued> createInvitation(String email, Set<api.Role> roles, {required String key}) =>
      _signedIn(() => _control.createInvitation(key, api.InvitationCreate(email: email, roles: roles)));

  Future<bool> revokeInvitation(String invitationId, {required String key}) => _signedIn(() async {
    await _control.revokeInvitation(invitationId, key);
    return true;
  });

  Future<api.Member> replaceMemberRoles(String userId, Set<api.Role> roles, {required String key}) =>
      _signedIn(() => _control.replaceMemberRoles(userId, key, api.MemberRolesReplace(roles: roles)));

  Future<api.Member> replaceMemberAccounts(String userId, Set<String> accountIds, {required String key}) =>
      _signedIn(() => _control.replaceMemberAccounts(userId, key, api.MemberAccountsReplace(accountIds: accountIds)));

  Future<bool> removeMember(String userId, {required String key}) => _signedIn(() async {
    await _control.removeMember(userId, key);
    return true;
  });

  Future<api.AuditEventPage> auditEvents({String? action, int limit = 50}) =>
      _signedIn(() => _control.listAuditEvents(action: action, limit: limit));

  /// Counts per day, both days included. For administrators and oversight roles.
  Future<api.Usage> usage(DateTime from, DateTime to) => _signedIn(() => _control.getUsage(from, to));

  /// What the platform permits and why not: the table the risk engine refuses by.
  Future<api.EligibilityMatrix> eligibility() => _signedIn(_control.getEligibility);

  /// Checks every record's hash against the one before it.
  Future<api.AuditIntegrity> auditIntegrity() => _signedIn(_control.verifyAuditTrail, limit: uploadTimeout);

  // Changes. Each takes an idempotency key the caller keeps for as long as it is trying to
  // do the same thing, so a repeat after a lost answer returns the first result.

  Future<api.Account> createImportedAccount({required String name, required String? broker, required String key}) =>
      _signedIn(
        () => _control.createAccount(
          key,
          api.AccountCreate(name: name, kind: api.AccountKind.IMPORTED, broker: broker, baseCurrency: 'INR'),
        ),
      );

  /// Opens an account on the simulated venue, with simulated money.
  Future<api.Account> createPaperAccount({
    required String name,
    required api.Money startingCash,
    required String key,
  }) => _signedIn(
    () => _control.createAccount(
      key,
      api.AccountCreate(
        name: name,
        kind: api.AccountKind.PAPER,
        baseCurrency: startingCash.currency,
        startingCash: startingCash,
      ),
    ),
  );

  /// Reads the columns of a trade file of any broker. Nothing is stored.
  Future<api.ImportFileColumns> readImportColumns({
    required api.ImportSource source,
    required String fileName,
    required Uint8List bytes,
  }) => _signedIn(
    () => _ingress.readImportColumns(source, http.MultipartFile.fromBytes('file', bytes, filename: fileName)),
    limit: uploadTimeout,
  );

  /// Uploads a trade file to be read. Any other than a Zerodha tradebook comes with a [mapping]. Nothing is added to the account until [confirmImport].
  Future<api.ImportJob> createImport({
    required String accountId,
    required api.ImportSource source,
    required String fileName,
    required Uint8List bytes,
    required String key,
    api.ImportMapping? mapping,
  }) async {
    // Announced first, so that a file that is cut off or changed on the way is not read.
    final announced = await _signedIn(
      () => _ingress.createUploadSession(
        api.UploadAnnouncement(
          accountId: accountId,
          source_: source,
          fileSha256: sha256.convert(bytes).toString(),
          fileBytes: bytes.length,
        ),
      ),
    );
    return _signedIn(
      // The file part is built inside the call: a multipart body can be sent only once.
      () => _ingress.createImport(
        key,
        accountId,
        source,
        http.MultipartFile.fromBytes('file', bytes, filename: fileName),
        mapping: mapping == null ? null : jsonEncode(mapping),
        uploadToken: announced.uploadToken,
      ),
      limit: uploadTimeout,
    );
  }

  Future<api.ImportJob> confirmImport({required String importId, required String key}) =>
      _signedIn(() => _ingress.confirmImport(importId, key), limit: uploadTimeout);

  // Risk. The risk service decides; the app shows its answer.

  /// Counts attempts to stop or resume trading, so an open Risk screen reads the truth again
  /// after each one, whatever the answer was.
  final ValueNotifier<int> haltAttempts = ValueNotifier(0);

  /// Every stop the caller may see, newest first.
  Future<List<api.Halt>> allHalts() async {
    final all = <api.Halt>[];
    String? cursor;
    do {
      final page = await _signedIn(() => _risk.listHalts(cursor: cursor, limit: 100));
      all.addAll(page.items);
      cursor = page.items.isEmpty ? null : page.nextCursor;
    } while (cursor != null);
    return all;
  }

  Future<api.Halt> createHalt(api.HaltCreate halt, {required String key}) =>
      _signedIn(() => _risk.createHalt(key, halt)).whenComplete(() => haltAttempts.value++);

  Future<api.Halt> resumeHalt(String haltId, api.HaltResume resume, {required String key}) =>
      _signedIn(() => _risk.resumeHalt(haltId, key, resume)).whenComplete(() => haltAttempts.value++);

  /// The account's limits, or null when none were ever set.
  Future<api.RiskPolicy?> riskPolicy(String accountId) async {
    try {
      return await _signedIn(() => _risk.getRiskPolicy(accountId));
    } on ApiFailure catch (failure) {
      if (failure.isNotFound) return null;
      rethrow;
    }
  }

  /// Careful limits for an account that has none, worked out by the risk service. With an [amount]
  /// they leave room for one order of that size. Asking sets nothing.
  Future<api.RiskLimitsSuggestion> suggestedLimits(String accountId, {String? amount}) =>
      _signedIn(() => _risk.suggestRiskLimits(accountId, amount: amount));

  /// Today's loss and the fall from the peak against the limits, or null when none were ever set.
  Future<api.RiskStatus?> riskStatus(String accountId) async {
    try {
      return await _signedIn(() => _risk.getRiskStatus(accountId));
    } on ApiFailure catch (failure) {
      if (failure.isNotFound) return null;
      rethrow;
    }
  }

  /// Losing trades in a row and until when they pause the account, or null when no limits were
  /// ever set.
  Future<api.RiskPauses?> riskPauses(String accountId) async {
    try {
      return await _signedIn(() => _risk.getRiskPauses(accountId));
    } on ApiFailure catch (failure) {
      if (failure.isNotFound) return null;
      rethrow;
    }
  }

  /// [version] is the version being replaced, 0 for the first. The server refuses the change
  /// when someone else has changed the limits since.
  Future<api.RiskPolicy> updateRiskPolicy(
    String accountId,
    api.RiskLimits limits, {
    required int version,
    required String key,
  }) => _signedIn(() => _risk.updateRiskPolicy(accountId, '"$version"', key, limits));

  Future<List<api.Mandate>> mandates(String accountId) async =>
      (await _signedIn(() => _risk.listMandates(accountId: accountId, limit: 100))).items;

  /// Asks for a permission. It allows nothing until it is approved.
  Future<api.Mandate> proposeMandate(api.MandateCreate terms, {required String key}) =>
      _signedIn(() => _risk.createMandate(key, terms));

  Future<api.Mandate> approveMandate(String mandateId, {required String key}) =>
      _signedIn(() => _risk.approveMandate(mandateId, key));

  Future<api.Mandate> revokeMandate(String mandateId, {required String key}) =>
      _signedIn(() => _risk.revokeMandate(mandateId, key));

  Future<List<api.RiskDecision>> riskDecisions(String accountId) async =>
      (await _signedIn(() => _risk.listRiskEvents(accountId: accountId, limit: 20))).items;

  static final _random = Random.secure();

  /// A new idempotency key. Not an entity ID: those are only ever created by the server.
  static String newIdempotencyKey() =>
      'mobile-${List.generate(16, (_) => _random.nextInt(256).toRadixString(16).padLeft(2, '0')).join()}';

  Future<api.InstrumentPage> instruments({String? query, String? cursor}) => _signedIn(
    () => _data.listInstruments(q: query == null || query.isEmpty ? null : query, cursor: cursor, limit: 50),
  );

  Future<api.Instrument> instrument(String instrumentId) => _signedIn(() => _data.getInstrument(instrumentId));

  /// The latest quotes of any number of instruments, for one screen. The server marks a stale
  /// quote; it never hides one.
  Future<List<api.Quote>> quotes(List<String> instrumentIds) async {
    if (instrumentIds.isEmpty) return const [];
    final answers = await _lag.around([
      for (var at = 0; at < instrumentIds.length; at += _quotesAtOnce)
        (lag) =>
            _signedIn(() => _data.getQuotes(instrumentIds.skip(at).take(_quotesAtOnce).toList(), screenLagMs: lag)),
    ]);
    return [for (final answer in answers) ...answer.items];
  }

  /// The most instruments that one request may name.
  static const _quotesAtOnce = 100;

  /// How many candles a chart shows, however long the screen stays open.
  static const chartCandles = 120;

  /// The newest candles of one length, oldest first.
  Future<api.CandlePage> candles(String instrumentId, api.CandleInterval interval) async {
    final length = switch (interval) {
      api.CandleInterval.n1m => const Duration(minutes: 1),
      api.CandleInterval.n5m => const Duration(minutes: 5),
      api.CandleInterval.n15m => const Duration(minutes: 15),
      api.CandleInterval.n1h => const Duration(hours: 1),
      api.CandleInterval.n1d => const Duration(days: 1),
    };
    final to = DateTime.now().toUtc();
    // Markets close overnight and at weekends, so look back further than the candles wanted.
    final from = to.subtract(length * (chartCandles * 4));
    final page = await _signedIn(() => _data.getCandles(instrumentId, interval, from, to, limit: 500));
    if (page.items.length > chartCandles) page.items = page.items.sublist(page.items.length - chartCandles);
    return page;
  }

  final Map<String, api.Instrument> _known = {};

  /// An instrument's fixed facts (symbol, currency, tick and lot size), read once.
  Future<api.Instrument> knownInstrument(String instrumentId) async =>
      _known[instrumentId] ??= await instrument(instrumentId);

  // The person's own lists of instruments and price alerts.

  Future<List<api.Watchlist>> watchlists() async => (await _signedIn(_data.listWatchlists)).items;

  Future<api.Watchlist> watchlist(String watchlistId) => _signedIn(() => _data.getWatchlist(watchlistId));

  Future<api.Watchlist> createWatchlist(String name, List<String> instrumentIds, {required String key}) =>
      _signedIn(() => _data.createWatchlist(key, api.WatchlistInput(name: name, instrumentIds: instrumentIds)));

  /// Refused when the list changed since [list] was read, instead of losing that change.
  Future<api.Watchlist> replaceWatchlist(
    api.Watchlist list, {
    required String name,
    required List<String> instrumentIds,
    required String key,
  }) => _signedIn(
    () => _data.replaceWatchlist(
      list.watchlistId,
      '"${list.version}"',
      key,
      api.WatchlistInput(name: name, instrumentIds: instrumentIds),
    ),
  );

  Future<bool> deleteWatchlist(String watchlistId, {required String key}) =>
      _delete(() => _data.deleteWatchlist(watchlistId, key));

  Future<api.PriceAlertPage> priceAlerts({int limit = 50}) => _signedIn(() => _data.listPriceAlerts(limit: limit));

  /// It informs only, and never places an order.
  Future<api.PriceAlert> createPriceAlert(api.PriceAlertInput alert, {required String key}) =>
      _signedIn(() => _data.createPriceAlert(key, alert));

  Future<api.PriceAlert> rearmPriceAlert(String priceAlertId, {required String key}) =>
      _signedIn(() => _data.rearmPriceAlert(priceAlertId, key));

  Future<bool> deletePriceAlert(String priceAlertId, {required String key}) =>
      _delete(() => _data.deletePriceAlert(priceAlertId, key));

  /// The calls and puts on an instrument for one expiry, the nearest when no day is given. One
  /// without any has no expiries. A server from before futures and options has none either.
  Future<api.OptionChain?> optionChain(String instrumentId, {DateTime? expiry}) async {
    try {
      return await _signedIn(() => _data.getOptionChain(instrumentId, expiry: expiry));
    } on ApiFailure catch (failure) {
      if (failure.status == HttpStatus.notFound && expiry == null) return null;
      rethrow;
    }
  }

  /// What one bought lot of a future or an option comes to at its end. Null from a server that
  /// does not work it out.
  Future<api.ContractPayoff?> contractPayoff(String instrumentId) async {
    try {
      return await _signedIn(() => _data.getContractPayoff(instrumentId));
    } on ApiFailure catch (failure) {
      if (failure.status == HttpStatus.notFound) return null;
      rethrow;
    }
  }

  // Splits, bonus issues and dividends: the simulated schedule, or a person's own records.

  Future<List<api.CorporateAction>> corporateActions(String instrumentId) async =>
      (await _signedIn(() => _data.listCorporateActions(instrumentId))).items;

  Future<api.CorporateAction> recordCorporateAction(api.CorporateActionInput action, {required String key}) =>
      _signedIn(() => _data.recordCorporateAction(key, action));

  Future<bool> removeCorporateAction(String corporateActionId, {required String key}) =>
      _delete(() => _data.removeCorporateAction(corporateActionId, key));

  /// Something already gone is deleted: an earlier try whose answer was lost did it.
  Future<bool> _delete(Future<void> Function() request) => _signedIn(() async {
    try {
      await request();
    } on api.ApiException catch (error) {
      if (error.code != HttpStatus.notFound) rethrow;
    }
    return true;
  });

  // What needs a person's attention.

  /// An alert of a kind this build does not know must not hide the others, a halt least of
  /// all. It is shown in the server's own words, as a warning.
  Future<api.AlertPage> alerts({api.AlertStatus? status, int limit = 50}) => _signedIn(() async {
    final response = await _control.listAlertsWithHttpInfo(status: status, limit: limit);
    final text = utf8.decode(response.bodyBytes);
    if (response.statusCode != HttpStatus.ok) throw api.ApiException(response.statusCode, text);
    final page = jsonDecode(text);
    if (page case {'items': final List<Object?> items}) {
      String known(Object? value, List<Object> values, Object otherwise) =>
          '${values.any((v) => '$v' == value) ? value : otherwise}';
      for (final item in items.whereType<Map<String, dynamic>>()) {
        item['kind'] = known(item['kind'], api.AlertKind.values, api.AlertKind.RISK_REJECTED);
        item['severity'] = known(item['severity'], api.AlertSeverity.values, api.AlertSeverity.WARNING);
        item['subject_type'] = known(
          item['subject_type'],
          api.AlertSubjectTypeEnum.values,
          api.AlertSubjectTypeEnum.RISK_DECISION,
        );
      }
    }
    return api.AlertPage.fromJson(page);
  });

  /// Records that a person has seen it. A halt or an unknown order stays open until it ends.
  Future<bool> acknowledgeAlert(String alertId, {required String key}) => _signedIn(() async {
    final response = await _control.acknowledgeAlertWithHttpInfo(alertId, key);
    if (response.statusCode != HttpStatus.ok) {
      throw api.ApiException(response.statusCode, utf8.decode(response.bodyBytes));
    }
    return true;
  });

  /// Prices this person asked to watch that were reached. Nobody else sees them.
  Future<api.PriceNoticePage> priceNotices({api.AlertStatus? status, int limit = 50}) =>
      _signedIn(() => _control.listPriceNotices(status: status, limit: limit));

  Future<api.PriceNotice> acknowledgePriceNotice(String noticeId, {required String key}) =>
      _signedIn(() => _control.acknowledgePriceNotice(noticeId, key));

  /// What needs attention about the accounts this person may see, such as a reached loss limit.
  Future<api.AccountNoticePage> accountNotices({api.AlertStatus? status, int limit = 100}) =>
      _signedIn(() => _control.listAccountNotices(status: status, limit: limit));

  Future<api.AccountNotice> acknowledgeAccountNotice(String noticeId, {required String key}) =>
      _signedIn(() => _control.acknowledgeAccountNotice(noticeId, key));

  // Orders, on the simulated venue only.

  /// What an order would cost and whether risk would take it. Reserves and sends nothing.
  Future<api.OrderPreview> previewOrder(api.OrderRequest request) => _signedIn(() => _oms.previewOrder(request));

  /// The client order ID is also the idempotency key, so sending the same order again can
  /// only ever find the first one.
  Future<api.Order> submitOrder(api.OrderRequest request) =>
      _signedIn(() => _oms.submitOrder(request.clientOrderId, request));

  Future<api.OrderPage> orders(String accountId, {api.OrderState? state, int limit = 25}) =>
      _signedIn(() => _oms.listOrders(accountId: accountId, state: state, limit: limit));

  Future<api.Order> order(String orderId) => _signedIn(() => _oms.getOrder(orderId));

  Future<api.Order> cancelOrder(String orderId, {required String key}) =>
      _signedIn(() => _oms.cancelOrder(orderId, key));

  Future<api.Order> replaceOrder(String orderId, api.OrderReplace change, {required String key}) =>
      _signedIn(() => _oms.replaceOrder(orderId, key, change));

  // Bots. They run on the server; the app makes, watches and steers them.

  /// Every bot of the account, newest first, across pages: an old bot may still hold something.
  Future<List<api.Bot>> allBots(String accountId) async {
    final all = <api.Bot>[];
    String? cursor;
    do {
      final page = await _signedIn(() => _oms.listBots(accountId: accountId, cursor: cursor, limit: 200));
      all.addAll(page.items);
      cursor = page.items.isEmpty ? null : page.nextCursor;
    } while (cursor != null);
    return all;
  }

  Future<api.Bot> bot(String botId) => _signedIn(() => _oms.getBot(botId));

  /// The new bot is stopped until it is started.
  Future<api.Bot> createBot(api.BotCreate bot, {required String key}) => _signedIn(() => _oms.createBot(key, bot));

  Future<api.Bot> controlBot(String botId, String action, {required String key}) =>
      _signedIn(() => _oms.controlBot(botId, action, key));

  // What strategies put forward, and what trading cost. Read only.

  Future<api.OpportunityPage> opportunities(String accountId, {api.DecisionCode? decision, int limit = 50}) =>
      _signedIn(() => _research.listOpportunities(accountId: accountId, decisionCode: decision, limit: limit));

  Future<api.DecisionEvidence> opportunity(String candidateId) =>
      _signedIn(() => _research.getOpportunityEvidence(candidateId));

  Future<api.TcaSummary> costSummary(String accountId) => _signedIn(() => _tca.getTcaSummary(accountId));

  Future<api.TcaReportPage> costReports(String accountId, {int limit = 50}) =>
      _signedIn(() => _tca.listOrderTca(accountId, limit: limit));

  // Strategies and their tests on past prices. The research service reads and checks the rules
  // and runs the tests; the app sends what was typed and shows the answer.

  Future<api.StrategyPage> strategies({int limit = 50}) => _signedIn(() => _research.listStrategies(limit: limit));

  Future<api.Strategy> strategy(String strategyId) => _signedIn(() => _research.getStrategy(strategyId));

  Future<api.Strategy> suspendStrategy(String strategyId, {required String key}) =>
      _signedIn(() => _research.suspendStrategy(strategyId, key));

  /// The templates, with the markets and objectives a strategy's goal may name.
  Future<api.StrategyTemplateList> strategyTemplates() => _signedIn(_research.listStrategyTemplates);

  /// Reads the rules back as the server understands them. Saves nothing.
  Future<api.StrategyPreview> previewRules(api.StrategyKind kind, Map<String, Object> spec, {api.StrategyGoal? goal}) =>
      _signedIn(() => _research.previewStrategy(api.StrategyPreviewRequest(kind: kind, spec: spec, goal: goal)));

  Future<api.StrategyPreview> previewWords(String words, {api.StrategyGoal? goal}) =>
      _signedIn(() => _research.previewStrategy(_WordsPreview(words, goal)));

  Future<api.Strategy> createStrategy(api.StrategyCreate strategy, {required String key}) =>
      _signedIn(() => _research.createStrategy(key, strategy));

  /// Saves rules as a version, which never changes afterwards.
  Future<api.StrategyVersion> createStrategyVersion(
    String strategyId,
    Map<String, Object> spec, {
    required String key,
  }) => _signedIn(() => _research.createStrategyVersion(strategyId, key, api.StrategyVersionCreate(spec: spec)));

  /// One saved version with the strategy it belongs to.
  Future<api.StrategyVersionDetail> strategyVersion(String versionId) =>
      _signedIn(() => _research.getStrategyVersion(versionId));

  /// The one decision on a version. [specHash] is the hash of what the reviewer was shown.
  Future<api.Strategy> decideStrategyVersion(
    String versionId, {
    required String specHash,
    required bool approve,
    required String note,
    required String key,
  }) => _signedIn(
    () => _research.decideStrategyVersion(
      versionId,
      key,
      api.StrategyVersionDecision(
        specHash: specHash,
        decision: approve
            ? api.StrategyVersionDecisionDecisionEnum.APPROVE
            : api.StrategyVersionDecisionDecisionEnum.REJECT,
        note: note.isEmpty ? null : note,
      ),
    ),
  );

  /// Puts an earlier approved version in force again.
  Future<api.Strategy> rollBackStrategy(
    String strategyId, {
    required String versionId,
    required String specHash,
    required String key,
  }) => _signedIn(
    () => _research.rollBackStrategy(
      strategyId,
      key,
      api.StrategyRollback(strategyVersionId: versionId, specHash: specHash),
    ),
  );

  /// Has the server set limits from [amount] and the accepted loss, and test its fixed list of
  /// strategies with that amount. It approves and starts nothing.
  Future<api.GuidedStartPlan> planGuidedStart({
    required api.Money amount,
    required String maxLossPct,
    required String key,
  }) => _signedIn(() => _research.planGuidedStart(key, api.GuidedStartRequest(amount: amount, maxLossPct: maxLossPct)));

  Future<api.GuidedStartPlan> guidedStartPlan(String id) => _signedIn(() => _research.getGuidedStartPlan(id));

  /// The person's own guided starts, newest first.
  Future<List<api.GuidedStartSummary>> guidedStarts() async => (await _signedIn(_research.listGuidedStarts)).items;

  /// Lets the plan name, day by day, which of its approved strategies may buy. It makes no bot.
  Future<api.GuidedStartPlan> turnOnAutopilot(String planId, {required bool allowPractice, required String key}) =>
      _signedIn(
        () => _research.turnOnGuidedAutopilot(planId, key, api.GuidedAutopilotRequest(allowPractice: allowPractice)),
      );

  /// For good: no bot of the plan buys any more.
  Future<api.GuidedStartPlan> turnOffAutopilot(String planId, {required String key}) =>
      _signedIn(() => _research.turnOffGuidedAutopilot(planId, key));

  Future<List<api.CostModel>> costModels() async => (await _signedIn(_research.listCostModels)).items;

  Future<api.Backtest> createBacktest(api.BacktestRequest request, {required String key}) =>
      _signedIn(() => _research.createBacktest(key, request));

  Future<api.BacktestPage> backtests(String strategyId, {String? cursor, int limit = 25}) =>
      _signedIn(() => _research.listBacktests(strategyId: strategyId, cursor: cursor, limit: limit));

  /// The final checks of a strategy on prices held back from every test, newest first.
  Future<api.ExperimentResultPage> evaluations(String strategyId, {String? cursor, int limit = 25}) =>
      _signedIn(() => _research.listEvaluations(strategyId: strategyId, cursor: cursor, limit: limit));

  Future<api.Backtest> backtest(String backtestId) => _signedIn(() => _research.getBacktest(backtestId));

  Future<api.BacktestTrades> backtestTrades(String backtestId) =>
      _signedIn(() => _research.getBacktestTrades(backtestId));

  Future<api.BacktestEquityCurve> equityCurve(String backtestId) =>
      _signedIn(() => _research.getBacktestEquityCurve(backtestId));

  // The signed record of why something was accepted or refused.

  Future<api.DecisionPassport> decision(String decisionId) =>
      _signedIn(() => _passport.getDecisionPassport(decisionId));

  Future<api.DecisionTimeline> decisionTimeline(String decisionId) =>
      _signedIn(() => _passport.getDecisionTimeline(decisionId));

  /// Asks for a signed copy of the record: the manifest, and a PDF and CSV of the same events.
  Future<api.PassportExport> exportDecision(String decisionId, {required String key}) => _signedIn(
    () => _passport.createPassportExport(
      decisionId,
      key,
      api.PassportExportRequest(formats: api.PassportExportFormat.values),
    ),
  );

  Future<api.PassportExport> decisionExport(String exportId) => _signedIn(() => _passport.getPassportExport(exportId));

  /// One file of the copy exactly as the server made it, byte for byte.
  Future<Uint8List> decisionExportFile(String exportId, api.PassportExportFormat format) => _signedIn(() async {
    final response = await _passport.downloadPassportExportFileWithHttpInfo(exportId, format);
    if (response.statusCode != HttpStatus.ok) throw api.ApiException(response.statusCode, response.body);
    return response.bodyBytes;
  }, limit: uploadTimeout);

  /// Has a signed manifest's hashes, order and signatures checked. It is sent as it was received:
  /// the generated model would write times differently, and what is signed is the exact text.
  Future<api.PassportVerification> verifyManifest(Uint8List manifest) => _signedIn(() async {
    final sent = jsonDecode(utf8.decode(manifest));
    final response = await _client.invokeAPI('/v1/passport/verify', 'POST', [], sent, {}, {}, 'application/json');
    final body = utf8.decode(response.bodyBytes);
    if (response.statusCode != HttpStatus.ok) throw api.ApiException(response.statusCode, body);
    return api.PassportVerification.fromJson(jsonDecode(body));
  }, limit: uploadTimeout);

  /// Runs a recorded decision again on its recorded inputs and compares. Places nothing.
  Future<api.ScenarioJob> replayDecision(String decisionId, {required String key}) => _signedIn(
    () => _replay.createReplay(key, api.ReplayRequest(decisionId: decisionId, replayType: api.ReplayType.EVIDENCE)),
  );

  /// What another choice would have decided, from what was known then. It places no order.
  Future<api.ScenarioJob> whatIf(String decisionId, api.ReplayAlternative alternative, {required String key}) =>
      _signedIn(
        () => _replay.createReplay(
          key,
          api.ReplayRequest(
            decisionId: decisionId,
            replayType: api.ReplayType.COUNTERFACTUAL,
            alternative: alternative,
          ),
        ),
      );

  Future<api.ScenarioJob> replay(String replayId) => _signedIn(() => _replay.getReplay(replayId));

  /// What holds the person up on an account and what to do about it. Without one the server takes
  /// the first, or names the first step when there is none.
  Future<api.NextStepList> nextSteps([String? accountId]) =>
      _signedIn(() => _assistant.getNextSteps(accountId: accountId));

  // The assistant: statements about records, each with its sources. It changes nothing.

  /// Reading the records and writing the answer can take half a minute.
  static const assistantTimeout = Duration(minutes: 1);

  Future<api.AssistantAgentList> assistantAgents() => _signedIn(_assistant.listAssistantAgents);

  Future<api.AssistantRun> askAssistant(api.AssistantRunRequest request, {required String key}) =>
      _signedIn(() => _assistant.createAssistantRun(key, request), limit: assistantTimeout);

  Future<api.AssistantUsage> assistantUsage() => _signedIn(_assistant.getAssistantUsage);

  // Reports: files of trades, gains and the ledger.

  /// A description of an imported account's past trades, all of them or from a moment on. Null
  /// from a server that does not work it out.
  Future<api.TradeCheckup?> tradeCheckup(String accountId, {DateTime? from}) async {
    try {
      return await _signedIn(() => _ledger.getTradeCheckup(accountId, from: from));
    } on ApiFailure catch (failure) {
      if (failure.status == HttpStatus.notFound) return null;
      rethrow;
    }
  }

  Future<api.ReportPage> reports({int limit = 25}) => _signedIn(() => _ledger.listReports(limit: limit));

  Future<api.Report> createReport(api.ReportRequest request, {required String key}) =>
      _signedIn(() => _ledger.createReport(key, request), limit: uploadTimeout);

  /// The file exactly as the server made it, byte for byte.
  Future<Uint8List> reportFile(String reportId) => _signedIn(() async {
    final response = await _ledger.downloadReportWithHttpInfo(reportId);
    if (response.statusCode != HttpStatus.ok) throw api.ApiException(response.statusCode, response.body);
    return response.bodyBytes;
  }, limit: uploadTimeout);

  /// The orders that would bring the account to the wanted shares. Places nothing.
  Future<api.RebalanceProposal> proposeRebalance(api.RebalanceRequest request, {required String key}) =>
      _signedIn(() => _oms.proposeRebalance(key, request));

  Future<api.Portfolio> portfolio(String accountId) => _signedIn(() => _ledger.getPortfolio(accountId));

  /// The conversion rates entered for an account, newest first.
  Future<api.FxRatePage> fxRates(String accountId, {int limit = 100}) =>
      _signedIn(() => _ledger.listFxRates(accountId, limit: limit));

  Future<api.FxRate> recordFxRate(String accountId, api.FxRateDraft rate, {required String key}) =>
      _signedIn(() => _ledger.recordFxRate(accountId, key, rate));

  Future<api.PositionPage> positions(String accountId, {String? cursor}) =>
      _signedIn(() => _ledger.listPositions(accountId, cursor: cursor, limit: 100));

  /// Everything the account holds or once held, across pages.
  Future<List<api.Position>> everyPosition(String accountId) async {
    final all = <api.Position>[];
    String? cursor;
    do {
      final page = await _signedIn(
        () => _ledger.listPositions(accountId, cursor: cursor, limit: 100, includeClosed: true),
      );
      all.addAll(page.items);
      cursor = page.items.isEmpty ? null : page.nextCursor;
    } while (cursor != null);
    return all;
  }

  /// The ledger's newest comparison of a finished order with its books, or null when it made none.
  Future<api.OrderReconciliation?> orderReconciliation(String accountId, String orderId) async =>
      (await _signedIn(() => _ledger.listOrderReconciliations(accountId, orderId: orderId, limit: 1)))
          .items
          .firstOrNull;

  // Notes people write about an account and its orders. Only the author changes one, and a
  // change names the version it replaces, so nobody overwrites what they have not seen.

  Future<api.JournalNotePage> journalNotes(String accountId, {String? orderId, String? tag, int limit = 20}) =>
      _signedIn(() => _ledger.listJournalNotes(accountId, orderId: orderId, tag: tag, limit: limit));

  Future<api.JournalNote> writeJournalNote(api.JournalNoteDraft draft, {required String key}) =>
      _signedIn(() => _ledger.createJournalNote(key, draft));

  Future<api.JournalNote> changeJournalNote(
    api.JournalNote note, {
    required String text,
    required List<String> tags,
    required String key,
  }) => _signedIn(
    () =>
        _ledger.updateJournalNote(note.noteId, '"${note.version}"', key, api.JournalNoteChange(text: text, tags: tags)),
  );

  Future<bool> removeJournalNote(api.JournalNote note, {required String key}) =>
      _delete(() => _ledger.deleteJournalNote(note.noteId, '"${note.version}"', key));

  /// A signed-in call. When the access token has expired it is renewed once and the call
  /// is repeated. Only reads and idempotent requests go through here, so a repeat is safe.
  Future<T> _signedIn<T>(Future<T?> Function() request, {Duration? limit}) async {
    try {
      return await _call(request, limit: limit);
    } on ApiFailure catch (failure) {
      if (!failure.isUnauthenticated || !await renewAccess()) rethrow;
      return _call(request, limit: limit);
    }
  }

  /// The only way to renew the access token. Refresh tokens are single use, and the server
  /// revokes the session when one is used twice, so everyone who needs a renewal shares one.
  Future<bool> renewAccess() {
    final renew = onAccessExpired;
    if (renew == null) return Future.value(false);
    return _renewal ??= renew().whenComplete(() => _renewal = null);
  }

  Future<T> _call<T>(Future<T?> Function() request, {Duration? limit}) async {
    try {
      final result = await request().timeout(limit ?? timeout);
      if (result == null) {
        throw const ApiFailure(kind: ApiFailureKind.unexpected, detail: 'The server sent an empty answer.');
      }
      return result;
    } on api.ApiException catch (error) {
      throw failureFrom(error);
    } on SocketException {
      throw const ApiFailure(kind: ApiFailureKind.offline);
    } on TimeoutException {
      throw const ApiFailure(kind: ApiFailureKind.offline);
    } on http.ClientException {
      throw const ApiFailure(kind: ApiFailureKind.offline);
    } on FormatException catch (error) {
      throw ApiFailure(kind: ApiFailureKind.unexpected, detail: error.message);
      // The generated parser throws a TypeError, not an Exception, when a required field is
      // missing or an enum has a value this build does not know. Say so; never crash a screen.
      // ignore: avoid_catching_errors
    } on TypeError {
      throw const ApiFailure(kind: ApiFailureKind.unexpected, detail: _unreadable);
    }
  }

  static const _unreadable = 'The server sent an answer this version of the app could not read.';

  /// Reads the `application/problem+json` body the contract promises for every error.
  static ApiFailure failureFrom(api.ApiException error) {
    // The generated client reports a failed connection as status 400 with the cause inside.
    // An answer it could not read comes back as status 500 with the cause inside.
    if (error.innerException != null) {
      return error.code == HttpStatus.badRequest
          ? const ApiFailure(kind: ApiFailureKind.offline)
          : const ApiFailure(kind: ApiFailureKind.unexpected, detail: _unreadable);
    }
    Map<String, dynamic>? problem;
    try {
      final body = jsonDecode(error.message ?? '');
      if (body is Map<String, dynamic>) problem = body;
    } on FormatException {
      problem = null;
    }
    String? text(String key) => problem?[key] is String ? problem![key] as String : null;
    final status = error.code;
    final ApiFailureKind kind;
    if (status == 401) {
      kind = ApiFailureKind.unauthenticated;
    } else if (status >= 500) {
      kind = ApiFailureKind.server;
    } else {
      kind = ApiFailureKind.rejected;
    }
    return ApiFailure(
      kind: kind,
      status: status,
      code: text('code'),
      title: text('title'),
      detail: text('detail'),
      traceId: text('trace_id'),
      reasonCodes: [if (problem?['reason_codes'] case final List<dynamic> codes) ...codes.whereType<String>()],
      fields: [
        if (problem?['errors'] case final List<dynamic> errors)
          for (final error in errors)
            if (error case {'field': final String field, 'message': final String message})
              (field: field, message: message),
      ],
    );
  }
}

/// A description on its own. The generated request always sends a specification as well, and an
/// empty one would be read in place of the words.
class _WordsPreview extends api.StrategyPreviewRequest {
  _WordsPreview(this.words, api.StrategyGoal? goal) : super(goal: goal);

  final String words;

  @override
  Map<String, dynamic> toJson() => {'natural_language': words, if (goal != null) 'goal': goal};
}
