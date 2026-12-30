import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:aadhi_mobile/src/api/backend.dart';
import 'package:aadhi_mobile/src/api/live_feed.dart';
import 'package:aadhi_mobile/src/brand/brand.dart';
import 'package:aadhi_mobile/src/imports/tradebook_picker.dart';
import 'package:aadhi_mobile/src/reports/file_sharer.dart';
import 'package:aadhi_mobile/src/session/session_controller.dart';
import 'package:aadhi_mobile/src/session/stores.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:http/http.dart' as http;
import 'package:flutter_test/flutter_test.dart';
import 'package:http/testing.dart';
import 'package:material_ui/material_ui.dart';

/// Lets the requests a screen started finish, then draws the result. Requests run on real
/// time while the widget test clock is fake, so a plain pumpAndSettle would wait on a spinner
/// that can never stop.
Future<void> settle(WidgetTester tester) async {
  for (var round = 0; round < 40; round++) {
    await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 15)));
    await tester.pump(const Duration(milliseconds: 400));
    if (find.byWidgetPredicate((w) => w is ProgressIndicator).evaluate().isEmpty) break;
  }
  await tester.pumpAndSettle();
}

/// Opens a section from the navigation bar, or from More when it is listed there.
Future<void> openSection(WidgetTester tester, String section) async {
  final tab = find.widgetWithText(NavigationDestination, section);
  if (tab.evaluate().isEmpty) {
    await tester.tap(find.widgetWithText(NavigationDestination, Strings.more));
    await settle(tester);
    // The list under More is longer than a small screen.
    final entry = find.widgetWithText(ListTile, section);
    final list = find.ancestor(of: find.byType(ListTile), matching: find.byType(Scrollable)).first;
    await tester.scrollUntilVisible(entry, 100, scrollable: list);
    // The last entry may be only half in sight, where a tap would miss it.
    await tester.ensureVisible(entry);
    await tester.pump();
    await tester.tap(entry);
  } else {
    await tester.tap(tab);
  }
  await settle(tester);
}

/// The real brand file, so the tests fail if the app and packages/brand ever disagree.
Brand loadBrand() =>
    Brand.fromJson(jsonDecode(File('../../packages/brand/brand.json').readAsStringSync()) as Map<String, dynamic>);

class MemorySessionStore implements SessionStore {
  MemorySessionStore({this.session, this.appLock = false});

  StoredSession? session;
  bool appLock;

  @override
  Future<StoredSession?> read() async => session;
  @override
  Future<void> write(StoredSession session) async => this.session = session;
  @override
  Future<void> clear() async => session = null;
  @override
  Future<bool> readAppLock() async => appLock;
  @override
  Future<void> writeAppLock(bool enabled) async => appLock = enabled;
}

class FakeDeviceAuth implements DeviceAuth {
  FakeDeviceAuth({this.available = true, this.ownerPresent = true});

  bool available;
  bool ownerPresent;
  int prompts = 0;

  @override
  Future<bool> isAvailable() async => available;

  @override
  Future<bool> confirmOwner(String reason) async {
    prompts++;
    return ownerPresent;
  }
}

/// Hands over [next]: a file, a failure, or null for "changed their mind".
class FakePicker implements TradebookPicker {
  Object? next = tradebook();

  @override
  Future<PickedTradebook?> pick() async {
    final result = next;
    if (result is PickFailure) throw result;
    return result as PickedTradebook?;
  }
}

PickedTradebook tradebook({String name = 'tradebook-EQ.csv', String text = 'symbol,isin\nRELIANCE,INE002A01018\n'}) =>
    PickedTradebook(name: name, bytes: Uint8List.fromList(utf8.encode(text)));

/// What the signed-in person answered about counting the screens they open.
class Consent {
  bool allowed = false;
  int version = 1;
  bool eventsFail = false;
}

/// A stand-in control service that behaves as the contract and the real service do:
/// password, then a second factor, single-use refresh tokens, 401 for anything refused.
class FakeServer {
  final requests = <http.Request>[];
  int meStatus = 200;
  bool offline = false;
  Map<String, dynamic> me = meJson();
  List<Map<String, dynamic>> accounts = [accountJson()];
  List<Map<String, dynamic>> instruments = [instrumentJson()];
  List<Map<String, dynamic>> quotes = [quoteJson()];
  Map<String, List<Map<String, dynamic>>> candles = {};
  String? candlesSharingNotice;
  List<Map<String, dynamic>> alerts = [];
  List<Map<String, dynamic>> priceNotices = [];
  List<Map<String, dynamic>> accountNotices = [];
  List<Map<String, dynamic>> reconciliations = [reconciliationJson()];
  List<Map<String, dynamic>> notes = [];
  final consent = Consent();
  Map<String, dynamic> portfolio = portfolioJson();
  List<Map<String, dynamic>> positions = [positionJson()];

  /// The answer to reading a file, and to confirming it.
  Map<String, dynamic> importJob = importJobJson();
  Map<String, dynamic> confirmedJob = importJobJson(status: 'APPLIED');

  /// The risk service: stops in the order made, limits, mandates and decisions.
  List<Map<String, dynamic>> halts = [];
  Map<String, dynamic>? riskPolicy = riskPolicyJson();
  Map<String, dynamic> riskStatus = riskStatusJson();
  Map<String, dynamic> riskPauses = riskPausesJson();
  Map<String, String>? refusedLimit;
  List<Map<String, dynamic>> mandates = [];
  List<Map<String, dynamic>> decisions = [];
  final _haltByKey = <String, Map<String, dynamic>>{};

  /// What the assistant service says to do next. Its rules are tested in the service.
  List<Map<String, dynamic>> nextSteps = [];
  bool nextStepsComplete = true;

  /// The person's earlier guided starts, newest first.
  List<Map<String, dynamic>> guidedStarts = [];

  /// The order manager: orders newest first, one per client order ID.
  List<Map<String, dynamic>> orders = [];
  Map<String, dynamic> preview = previewJson();

  /// The signed record behind every order.
  Map<String, dynamic> passport = passportJson();
  Map<String, dynamic> timeline = timelineJson([]);

  /// The next order sent is refused by risk; the next request never reaches the server.
  bool riskRefuses = false;
  final dropOnce = <String>{};

  /// Changes refused until a fresh code was confirmed, as `PUT /v1/...`.
  final needsCode = <String>{};

  /// Fixed answers by path, or by method and path. A function is given the query.
  final answers = <String, Map<String, dynamic> Function(Map<String, String> query)>{};

  /// Paths that answer 503.
  Set<String> failing = {};

  /// Changes the rules do not allow, as `POST /v1/...`: they are answered with a refusal.
  Set<String> refusing = {};

  /// What an invited person agrees to.
  Map<String, dynamic> betaNotice = {
    'version': 3,
    'title': 'Before you join',
    'points': ['All money is simulated.', 'No result is promised.'],
  };
  bool emailTaken = false;

  /// Paths whose next answer is lost after the server has done the work.
  final loseAnswerOnce = <String>{};

  /// The columns of a trade file of a broker other than Zerodha.
  Map<String, dynamic> importColumns = {
    'header_row': 3,
    'rows_total': 12,
    'columns': [
      for (final (at, (name, sample)) in [
        ('Date', '03/11/2026'),
        ('Scrip', 'RELIANCE'),
        ('Buy/Sell', 'B'),
        ('Qty', '10'),
        ('Net rate', '2331.50'),
      ].indexed)
        {
          'column': at + 1,
          'name': name,
          'samples': [sample],
        },
    ],
    'suggested': [
      {'field': 'TRADE_DATE', 'column': 1, 'name': 'Date'},
      {'field': 'SYMBOL', 'column': 2, 'name': 'Scrip'},
      {'field': 'SIDE', 'column': 3, 'name': 'Buy/Sell'},
      {'field': 'QUANTITY', 'column': 4, 'name': 'Qty'},
    ],
    'date_order': null,
    'date_order_unclear': true,
  };

  /// Accounts opened and imports read, by idempotency key: a repeated key changes nothing.
  final opened = <String, Map<String, dynamic>>{};
  final uploads = <String>{};

  /// Access tokens that do not yet list a newly opened account, as the real services refuse them.
  final tokensWithoutAccount = <String>{};

  static const email = 'asha@example.test';
  static const password = 'correct horse battery';
  static const totpCode = '123456';
  static const recoveryCode = 'rc-aaaa-bbbb';
  static const invitation = 'inv.ten_01jg2m4t6y8a0c2e4g6j8m0p2r.inv_1.secret';
  bool enrolled = true;
  bool steppedUp = false;
  String? newPassword;

  /// The access token the server currently accepts, and the refresh token that renews it.
  String validAccess = 'access-1';
  String validRefresh = 'refresh-1';
  int _issued = 1;
  final revoked = <String>[];

  List<http.Request> calls(String path) => requests.where((r) => r.url.path.endsWith(path)).toList();

  /// Makes the current access token stop working, as time does.
  void expireAccess() => validAccess = 'none';

  Map<String, dynamic> _issue() {
    _issued++;
    validAccess = 'access-$_issued';
    validRefresh = 'refresh-$_issued';
    return {
      'access_token': validAccess,
      'token_type': 'Bearer',
      'expires_in': 600,
      'refresh_token': validRefresh,
      'refresh_expires_in': 86400,
      'session_id': 'ses_01jg2m4t6y8a0c2e4g6j8m0p2r',
    };
  }

  http.Client get client => MockClient((request) async {
    requests.add(request);
    if (offline) throw http.ClientException('no route to host');
    final path = request.url.path.replaceFirst('/api', '');
    if (dropOnce.remove('${request.method} $path')) throw http.ClientException('no route to host');
    if (failing.contains(path)) return _problem(503, code: 'DEPENDENCY_UNAVAILABLE');
    if (refusing.contains('${request.method} $path')) return _problem(409, code: 'CONFLICT', detail: 'Not allowed.');
    final isJson = request.headers['content-type']?.startsWith('application/json') ?? false;
    final body = isJson && request.body.isNotEmpty
        ? jsonDecode(request.body) as Map<String, dynamic>
        : <String, dynamic>{};
    final key = request.headers['Idempotency-Key'];
    final authorised = request.headers['Authorization'] == 'Bearer $validAccess';
    switch (path) {
      case '/v1/auth/sign-in':
        if (body['email'] != email || body['password'] != password) {
          return _problem(401, detail: 'Email or password is not correct.');
        }
        return _json(200, {
          'status': enrolled ? 'MFA_REQUIRED' : 'MFA_ENROLMENT_REQUIRED',
          'mfa_token': 'mfa-step-token',
          'mfa_token_expires_in': 300,
          'methods': enrolled ? ['TOTP', 'RECOVERY_CODE'] : ['TOTP'],
        });
      case '/v1/auth/mfa/verify':
        final ok = body['code'] == totpCode || body['recovery_code'] == recoveryCode;
        if (body['mfa_token'] != 'mfa-step-token' || !ok) return _problem(401, detail: 'That code is not correct.');
        return _json(200, _issue());
      case '/v1/auth/mfa/totp':
        return _json(200, {
          'secret': 'JBSWY3DPEHPK3PXP',
          'otpauth_uri': 'otpauth://totp/test?secret=JBSWY3DPEHPK3PXP',
          'digits': 6,
          'period_seconds': 30,
        });
      case '/v1/auth/mfa/totp/confirm':
        if (body['code'] != totpCode) return _problem(401, detail: 'That code is not correct.');
        enrolled = true;
        return _json(200, {
          'tokens': _issue(),
          'recovery_codes': ['rc-aaaa-bbbb', 'rc-cccc-dddd'],
        });
      case '/v1/auth/invitations/notice':
        return _json(200, betaNotice);
      case '/v1/auth/invitations/accept':
        if (body['notice_version'] != betaNotice['version']) {
          return _problem(409, code: 'CONFLICT', detail: 'The notice has changed.', reasons: ['NOTICE_CHANGED']);
        }
        if (emailTaken) return _problem(409, code: 'CONFLICT', detail: 'This email already has an account.');
        if (body['invitation_token'] != invitation) {
          return _problem(
            422,
            code: 'VALIDATION_FAILED',
            detail: 'This invitation is not valid any more. Ask for a new one.',
          );
        }
        if (loseAnswerOnce.remove(path)) throw http.ClientException('connection closed');
        return _json(201, {
          'user_id': 'usr_01jg2m4t6y8a0c2e4g6j8m0p2r',
          'display_name': body['display_name'],
          'mfa_enrolled': false,
        });
      case '/v1/auth/step-up':
        if (!authorised) return _problem(401);
        if (body['code'] != totpCode) return _problem(401, detail: 'That code is not correct.');
        steppedUp = true;
        return _json(200, {'step_up_expires_in': 300});
      case '/v1/auth/password':
        if (!authorised) return _problem(401);
        if (!steppedUp) return _problem(401, code: 'MFA_REQUIRED');
        if (body['current_password'] != password) {
          return _problem(401, detail: 'Your current password is not correct.');
        }
        newPassword = body['new_password'] as String;
        if (loseAnswerOnce.remove(path)) throw http.ClientException('connection closed');
        return http.Response('', 204);
      case '/v1/auth/refresh':
        if (body['refresh_token'] != validRefresh) {
          // Reuse of a single-use token: the real service revokes the whole session.
          validAccess = validRefresh = 'revoked';
          return _problem(401);
        }
        return _json(200, _issue());
      case '/v1/auth/sign-out':
        revoked.add(body['refresh_token'] as String);
        return http.Response('', 204);
      case '/v1/me':
        if (!authorised) return _problem(401);
        return meStatus == 200 ? _json(200, me) : _problem(meStatus);
      case '/v1/accounts':
        if (!authorised) return _problem(401);
        if (request.method == 'POST') {
          final account = opened.putIfAbsent(key!, () {
            final name = body['name'] as String;
            final created = body['kind'] == 'PAPER'
                ? {...accountJson(name: name), 'account_id': 'acc_01jg2m4t6y8a0c2e4g6j8m0p2t'}
                : importedAccountJson(name: name);
            accounts = [...accounts, created];
            tokensWithoutAccount.add(validAccess);
            return created;
          });
          if (loseAnswerOnce.remove(path)) throw http.ClientException('connection closed');
          return _json(201, account);
        }
        // Two accounts to a page, so the app has to follow the cursor.
        final start = int.parse(request.url.queryParameters['cursor'] ?? '0');
        final end = start + 2 < accounts.length ? start + 2 : accounts.length;
        return _json(200, {
          'items': accounts.sublist(start, end),
          'next_cursor': end < accounts.length ? '$end' : null,
        });
      case '/v1/imports/columns':
        if (!authorised) return _problem(401);
        return _json(200, importColumns);
      case '/v1/imports/upload-sessions':
        if (!authorised) return _problem(401);
        if (tokensWithoutAccount.contains(validAccess)) return _problem(403, code: 'FORBIDDEN');
        return _json(201, {'upload_token': 'one-upload', 'expires_at': '2026-12-23T10:30:00Z'});
      case '/v1/imports':
        if (!authorised) return _problem(401);
        if (tokensWithoutAccount.contains(validAccess)) return _problem(403, code: 'FORBIDDEN');
        uploads.add(key!);
        if (loseAnswerOnce.remove(path)) throw http.ClientException('connection closed');
        return _json(201, importJob);
      case '/v1/markets/instruments':
        if (!authorised) return _problem(401);
        final q = (request.url.queryParameters['q'] ?? '').toLowerCase();
        return _json(200, {
          'items': [
            for (final i in instruments)
              if ('${i['symbol']} ${i['name']}'.toLowerCase().contains(q)) i,
          ],
          'next_cursor': null,
        });
      case '/v1/markets/quotes':
        if (!authorised) return _problem(401);
        final ids = request.url.queryParameters['instrument_ids']!.split(',');
        return _json(200, {
          'items': [
            for (final quote in quotes)
              if (ids.contains(quote['instrument_id'])) quote,
          ],
          'served_at': '2026-12-23T10:15:01.500Z',
        });
      case '/v1/account-notices':
        if (!authorised) return _problem(401);
        final open = [
          for (final n in accountNotices)
            if (n['status'] == 'OPEN') n,
        ];
        return _json(200, {
          'items': request.url.queryParameters['status'] == 'OPEN' ? open : accountNotices,
          'next_cursor': null,
          'unacknowledged_count': open.where((n) => n['acknowledged_at'] == null).length,
        });
      case '/v1/price-notices':
        if (!authorised) return _problem(401);
        final unseen = [
          for (final n in priceNotices)
            if (n['status'] == 'OPEN') n,
        ];
        return _json(200, {
          'items': request.url.queryParameters['status'] == 'OPEN' ? unseen : priceNotices,
          'next_cursor': null,
          'unacknowledged_count': unseen.length,
        });
      case '/v1/alerts':
        if (!authorised) return _problem(401);
        final open = [
          for (final a in alerts)
            if (a['status'] == 'OPEN') a,
        ];
        return _json(200, {
          'items': request.url.queryParameters['status'] == 'OPEN' ? open : alerts,
          'next_cursor': null,
          'open_count': open.length,
          'unacknowledged_count': open.where((a) => a['acknowledged_at'] == null).length,
        });
      case '/v1/markets/candles':
        if (!authorised) return _problem(401);
        final interval = request.url.queryParameters['interval']!;
        return _json(200, {
          'instrument_id': request.url.queryParameters['instrument_id'],
          'interval': interval,
          'data_source': 'SYNTHETIC',
          'sharing_notice': candlesSharingNotice,
          'items': candles[interval] ?? const <Object>[],
          'next_cursor': null,
        });
    }
    if (path.startsWith('/v1/accounts/') && (path.endsWith('/portfolio') || path.endsWith('/positions'))) {
      if (!authorised) return _problem(401);
      if (tokensWithoutAccount.contains(validAccess)) return _problem(403, code: 'FORBIDDEN');
      return _json(200, path.endsWith('/portfolio') ? portfolio : {'items': positions, 'next_cursor': null});
    }
    if (path.startsWith('/v1/accounts/') && path.endsWith('/reconciliations')) {
      if (!authorised) return _problem(401);
      final id = request.url.queryParameters['order_id'];
      return _json(200, {
        'items': [
          for (final r in reconciliations)
            if (r['order_id'] == id) r,
        ],
        'next_cursor': null,
      });
    }
    if (path.startsWith('/v1/journal/notes')) return authorised ? _journal(request, path, body) : _problem(401);
    if (path == '/v1/me/product-analytics') {
      if (!authorised) return _problem(401);
      if (request.method == 'PUT') {
        if (body['notice_version'] != consent.version) return _problem(409, code: 'CONFLICT');
        consent.allowed = body['allowed'] as bool;
      }
      return _json(200, {
        'allowed': consent.allowed,
        'notice_version': consent.version,
        'notice': 'Notice ${consent.version}',
        'decided_at': null,
      });
    }
    if (path == '/v1/product-events') {
      if (!authorised) return _problem(401);
      return consent.eventsFail ? _problem(500) : _json(200, {'counted': consent.allowed ? 1 : 0});
    }
    if (path.startsWith('/v1/risk/policies/') && path.endsWith('/suggestion')) {
      if (!authorised) return _problem(401);
      return _json(200, {
        'account_id': path.split('/')[4],
        'limits': {
          'max_order_notional': _inr(request.url.queryParameters['amount'] ?? '100000'),
          'max_position_notional': _inr('200000'),
          'max_gross_exposure': _inr('1000000'),
          'max_daily_loss': _inr('20000'),
          'max_drawdown_pct': '10',
          'max_leverage': '1',
        },
        'equity': _inr('1000000'),
        'rules_version': 'careful-limits@1',
        'statement': 'They limit a loss and do not rule one out.',
        'simulated': true,
      });
    }
    if (path.startsWith('/v1/risk/') || path.startsWith('/v1/mandates')) {
      if (!authorised) return _problem(401);
      final posted = request.method == 'POST';
      if (path == '/v1/risk/halts' && posted) {
        final halt = _haltByKey.putIfAbsent(key!, () {
          final created = haltJson(scope: body['scope'] as String, scopeId: body['scope_id'] as String?);
          created['reason'] = body['reason'];
          halts = [created, ...halts];
          return created;
        });
        if (loseAnswerOnce.remove(path)) throw http.ClientException('connection closed');
        return _json(201, halt);
      }
      if (path == '/v1/risk/halts') return _json(200, {'items': halts, 'next_cursor': null});
      if (path.endsWith('/resume')) {
        halts = [
          for (final h in halts)
            path.contains(h['halt_id'] as String)
                ? {
                    ...h,
                    'status': 'RESUMED',
                    'resumed_at': '2026-12-23T11:00:00Z',
                    'resume_note': body['approval_note'],
                  }
                : h,
        ];
        return _json(200, halts.first);
      }
      if (path.startsWith('/v1/risk/status/')) {
        return riskPolicy == null ? _problem(404, code: 'NOT_FOUND') : _json(200, riskStatus);
      }
      if (path.startsWith('/v1/risk/pauses/')) {
        return riskPolicy == null ? _problem(404, code: 'NOT_FOUND') : _json(200, riskPauses);
      }
      if (path == '/v1/risk/events') return _json(200, {'items': decisions, 'next_cursor': null});
      if (path == '/v1/mandates' && posted) {
        final proposer = (me['user'] as Map)['user_id'] as String;
        final made = {...mandateJson(proposedBy: proposer), 'terms': body};
        mandates = [made, ...mandates];
        return _json(201, made);
      }
      if (path == '/v1/mandates') return _json(200, {'items': mandates, 'next_cursor': null});
      if (path.startsWith('/v1/mandates/')) {
        final status = path.endsWith('/approve') ? 'APPROVED' : 'REVOKED';
        mandates = [
          for (final m in mandates) {...m, 'status': status},
        ];
        return _json(200, mandates.first);
      }
      if (request.method == 'PUT') {
        final version = riskPolicy?['version'] as int? ?? 0;
        if (request.headers['If-Match'] != '"$version"') {
          return _problem(412, code: 'CONFLICT', detail: 'Changed since.');
        }
        if (refusedLimit != null) {
          return _problem(
            422,
            code: 'VALIDATION_FAILED',
            detail: 'The risk limits are not valid.',
            errors: [refusedLimit!],
          );
        }
        const beside = {'max_losing_streak', 'max_volatility_ratio'};
        final sent = body.entries.where((e) => e.value != null);
        riskPolicy = {
          ...riskPolicyJson(),
          'version': version + 1,
          'limits': Map.fromEntries(sent.where((e) => !beside.contains(e.key))),
          'pauses': Map.fromEntries(sent.where((e) => beside.contains(e.key))),
        };
      }
      return riskPolicy == null ? _problem(404, code: 'NOT_FOUND') : _json(200, riskPolicy!);
    }
    if (needsCode.contains('${request.method} $path') && authorised && !steppedUp) {
      return _problem(401, code: 'MFA_REQUIRED');
    }
    if (answers['${request.method} $path'] ?? answers[path] case final answer?) {
      return authorised ? _json(200, answer(request.url.queryParameters)) : _problem(401);
    }
    if (path == '/v1/assistant/next-steps') {
      if (!authorised) return _problem(401);
      return _json(200, {
        'account_id': accounts.isEmpty ? null : accounts.first['account_id'],
        'items': nextSteps,
        'complete': nextStepsComplete,
        'checked_at': '2026-12-23T10:00:00Z',
        'simulated': true,
      });
    }
    if (path == '/v1/guided-start/plans') return authorised ? _json(200, {'items': guidedStarts}) : _problem(401);
    if (path == '/v1/markets/corporate-actions') return authorised ? _json(200, {'items': <Object>[]}) : _problem(401);
    if (path.startsWith('/v1/decisions/')) {
      if (!authorised) return _problem(401);
      return _json(200, path.endsWith('/timeline') ? timeline : passport);
    }
    if (path.startsWith('/v1/orders')) {
      if (!authorised) return _problem(401);
      if (path == '/v1/orders/preview') return _json(200, preview);
      if (path == '/v1/orders' && request.method == 'POST') {
        if (key != body['client_order_id']) return _problem(422, code: 'VALIDATION_FAILED');
        var order = orders.where((o) => (o['intent'] as Map)['client_order_id'] == key).firstOrNull;
        if (order == null) {
          order = orderJson(
            id: 'ord_01jg2m4t6y8a0c2e4g6j8m0p${orders.length + 10}',
            state: riskRefuses ? 'RISK_REJECTED' : 'WORKING',
            reasons: riskRefuses ? ['RISK_LIMIT'] : [],
            terms: body,
          );
          orders = [order, ...orders];
        }
        if (loseAnswerOnce.remove(path)) throw http.ClientException('connection closed');
        return _json(202, order);
      }
      if (path == '/v1/orders') {
        final state = request.url.queryParameters['state'];
        final limit = int.parse(request.url.queryParameters['limit']!);
        final all = [
          for (final o in orders)
            if (state == null || o['state'] == state) o,
        ];
        return _json(200, {'items': all.take(limit).toList(), 'next_cursor': all.length > limit ? 'more' : null});
      }
      final id = path.split('/')[3];
      final order = orders.where((o) => o['order_id'] == id).firstOrNull;
      if (order == null) return _problem(404, code: 'NOT_FOUND');
      if (path.endsWith('/cancel')) {
        order['state'] = 'CANCEL_PENDING';
      } else if (path.endsWith('/replace')) {
        final next = orderJson(
          id: 'ord_01jg2m4t6y8a0c2e4g6j8m0p${orders.length + 10}',
          state: 'WORKING',
          terms: {
            ...order['intent'] as Map<String, dynamic>,
            for (final MapEntry(:key, :value) in body.entries) key: ?value,
          },
        );
        order['state'] = 'CANCELED';
        orders = [next, ...orders];
        if (loseAnswerOnce.remove('replace')) throw http.ClientException('connection closed');
        return _json(202, next);
      }
      return _json(path.endsWith('/cancel') ? 202 : 200, order);
    }
    if (path.startsWith('/v1/imports/') && path.endsWith('/confirm')) {
      return authorised ? _json(200, confirmedJob) : _problem(401);
    }
    if (path.startsWith('/v1/markets/instruments/')) {
      if (!authorised) return _problem(401);
      final found = instruments.where((i) => path.endsWith(i['instrument_id'] as String));
      return found.isEmpty ? _problem(404) : _json(200, found.first);
    }
    return _problem(404);
  });

  /// The ledger's rules for notes: only the author changes one, and only its current version.
  http.Response _journal(http.Request request, String path, Map<String, dynamic> body) {
    final query = request.url.queryParameters;
    if (path == '/v1/journal/notes') {
      if (request.method == 'POST') {
        final note = noteJson(id: 'jnl_${notes.length + 1}', text: body['text'] as String);
        for (final field in ['account_id', 'order_id', 'instrument_id', 'tags']) {
          note[field] = body[field];
        }
        notes = [note, ...notes];
        return _json(201, note);
      }
      final found = [
        for (final n in notes)
          if ((query['order_id'] == null || n['order_id'] == query['order_id']) &&
              (query['tag'] == null || (n['tags'] as List).contains(query['tag'])))
            n,
      ];
      final limit = int.parse(query['limit']!);
      return _json(200, {'items': found.take(limit).toList(), 'next_cursor': found.length > limit ? 'more' : null});
    }
    final note = notes.where((n) => path.endsWith(n['note_id'] as String)).firstOrNull;
    if (note == null) return _problem(404, code: 'NOT_FOUND');
    if (note['author_id'] != (me['user'] as Map)['user_id']) return _problem(403, code: 'FORBIDDEN');
    if (request.headers['If-Match'] != '"${note['version']}"') return _problem(412, code: 'CONFLICT');
    if (request.method == 'DELETE') {
      notes = [
        for (final n in notes)
          if (n != note) n,
      ];
      return http.Response('', 204);
    }
    final changed = {...note, ...body, 'version': (note['version'] as int) + 1};
    notes = [for (final n in notes) n == note ? changed : n];
    if (loseAnswerOnce.remove(path)) throw http.ClientException('connection closed');
    return _json(200, changed);
  }

  static http.Response _json(int status, Object body) =>
      http.Response(jsonEncode(body), status, headers: {'content-type': 'application/json'});

  static http.Response _problem(
    int status, {
    String? detail,
    String? code,
    List<Map<String, String>>? errors,
    List<String>? reasons,
  }) => http.Response(
    jsonEncode({
      'type': 'about:blank',
      'title': status == 401 ? 'Sign in again' : 'Request failed',
      'status': status,
      'detail': ?detail,
      'code': code ?? (status == 401 ? 'UNAUTHENTICATED' : 'INTERNAL'),
      'trace_id': 'trace-123',
      'errors': ?errors,
      'reason_codes': ?reasons,
    }),
    status,
    headers: {'content-type': 'application/problem+json'},
  );
}

const testBaseUrl = 'https://api.test';

({SessionController session, FakeServer server, MemorySessionStore store, FakeDeviceAuth auth}) buildSession({
  bool signedIn = false,
  bool appLock = false,
  DateTime Function()? clock,
  LiveConnector? live,
}) {
  final server = FakeServer();
  final store = MemorySessionStore(
    session: signedIn ? StoredSession(access: server.validAccess, refresh: server.validRefresh) : null,
    appLock: appLock,
  );
  final auth = FakeDeviceAuth();
  final session = SessionController(
    store: store,
    deviceAuth: auth,
    backend: Backend(baseUrl: testBaseUrl, httpClient: server.client),
    clock: clock,
    liveConnector: live,
  );
  return (session: session, server: server, store: store, auth: auth);
}

Map<String, dynamic> riskStatusJson({
  String state = 'OK',
  String? unknown,
  String result = '-1200.00',
  String loss = '1200.00',
}) {
  Map<String, dynamic>? inr(String amount) => unknown == null ? {'amount': amount, 'currency': 'INR'} : null;
  return {
    'account_id': 'acc_01jg2m4t6y8a0c2e4g6j8m0p2r',
    'state': state,
    'unknown_reason': unknown,
    'policy_version': 3,
    'day_start': '2026-12-22T18:30:00Z',
    'time_zone': 'Asia/Kolkata',
    'day_start_equity': inr('500000.00'),
    'equity': inr('498800.00'),
    'day_pnl': inr(result),
    'daily_loss': inr(loss),
    'max_daily_loss': {'amount': '15000.00', 'currency': 'INR'},
    'drawdown_pct': unknown == null ? '0.24' : null,
    'max_drawdown_pct': '10',
    'as_of': '2026-12-23T10:00:00Z',
    'simulated': true,
  };
}

Map<String, dynamic> riskPausesJson({int losses = 1, String? until}) => {
  'account_id': 'acc_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'losing_streak': losses,
  'max_losing_streak': 5,
  'max_volatility_ratio': '4',
  'paused_until': until,
  'as_of': '2026-12-23T10:00:00Z',
  'simulated': true,
};

Map<String, dynamic> meJson({bool liveTradingEnabled = false}) => {
  'user': {
    'user_id': 'usr_01jg2m4t6y8a0c2e4g6j8m0p2r',
    'display_name': 'Asha Rao',
    'email': 'asha@example.test',
    'mfa_enrolled': true,
  },
  'tenant': {
    'tenant_id': 'ten_01jg2m4t6y8a0c2e4g6j8m0p2r',
    'name': 'Rao Family Office',
    'kind': 'ORGANIZATION',
    'created_at': '2026-12-23T00:00:00Z',
  },
  'membership': {
    'tenant_id': 'ten_01jg2m4t6y8a0c2e4g6j8m0p2r',
    'user_id': 'usr_01jg2m4t6y8a0c2e4g6j8m0p2r',
    'roles': ['RETAIL_TRADER', 'RISK_OFFICER'],
  },
  'mode_ceiling': 'PAPER',
  'live_trading_enabled': liveTradingEnabled,
  'surfaces': [
    {'surface': 'paper_trading', 'enabled': true},
    {'surface': 'live_trading', 'enabled': false, 'reason_code': 'LIVE_TRADING_DISABLED'},
  ],
};

Map<String, dynamic> accountJson({String name = 'Practice account'}) => {
  'account_id': 'acc_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'tenant_id': 'ten_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'name': name,
  'kind': 'PAPER',
  'broker': null,
  'base_currency': 'INR',
  'mode': 'PAPER',
  'simulated': true,
  'status': 'ACTIVE',
  'created_at': '2026-12-23T00:00:00Z',
};

Map<String, dynamic> haltJson({
  String scope = 'TENANT',
  String? scopeId,
  String status = 'ACTIVE',
  bool exposure = false,
}) => {
  'halt_id': 'hlt_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'tenant_id': 'ten_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'scope': scope,
  'scope_id': scopeId,
  'status': status,
  'reason': 'Prices look wrong',
  'kill_epoch': 7,
  'created_by': 'usr_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'created_at': '2026-12-23T10:30:00Z',
  'cancel_open_orders': true,
  'open_orders_at_halt': 2,
  'cancel_requests_sent': 1,
  'unresolved_exposure': exposure,
};

Map<String, dynamic> riskPolicyJson() => {
  'policy_id': 'pol_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'account_id': 'acc_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'version': 3,
  'limits': {
    'max_order_notional': _inr('50000.00'),
    'max_position_notional': _inr('100000.00'),
    'max_gross_exposure': _inr('200000.00'),
    'max_daily_loss': _inr('5000.00'),
    'max_drawdown_pct': '12.5',
    'max_leverage': '1',
    'max_orders_per_minute': 30,
  },
  'effective_from': '2026-12-23T00:00:00Z',
  'created_by': 'usr_01jg2m4t6y8a0c2e4g6j8m0p2r',
};

Map<String, dynamic> mandateJson({String proposedBy = 'usr_01jg2m4t6y8a0c2e4g6j8m0p2s'}) => {
  'mandate_id': 'mnd_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'account_id': 'acc_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'version': 1,
  'status': 'PROPOSED',
  'proposed_by': proposedBy,
  'created_at': '2026-12-23T00:00:00Z',
  'terms': {
    'account_id': 'acc_01jg2m4t6y8a0c2e4g6j8m0p2r',
    'strategy_version_ids': ['stv_01jg2m4t6y8a0c2e4g6j8m0p2r'],
    'instrument_ids': [relianceId],
    'mode': 'PAPER',
    'max_capital': _inr('25000.00'),
    'max_loss': _inr('1000.00'),
    'expires_at': '2027-01-23T00:00:00Z',
  },
};

Map<String, dynamic> riskDecisionJson() => {
  'risk_decision_id': 'rsk_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'account_id': 'acc_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'intent_id': 'int_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'intent_hash': 'a' * 64,
  'outcome': 'REJECTED',
  'reason_codes': ['RISK_LIMIT'],
  'checks': [
    {'check': 'max_daily_loss', 'passed': false, 'limit': '5000', 'observed': '5200'},
    {'check': 'max_leverage', 'passed': true},
  ],
  'policy_version': 3,
  'kill_epoch': 0,
  'decided_at': '2026-12-23T10:20:00Z',
  'mode': 'PAPER',
  'simulated': true,
};

Map<String, dynamic> _costs() => {
  'currency': 'INR',
  'brokerage': '3.69',
  'exchange_fees': '0.73',
  'taxes': '0.00',
  'total': '4.42',
};

Map<String, dynamic> previewJson({
  bool accepted = true,
  List<Map<String, dynamic>> failed = const [],
  List<String> reasons = const [],
  bool stale = false,
}) => {
  'estimated_notional': _inr('24500.00'),
  'estimated_costs': _costs(),
  'margin': {
    'required_by_order': _inr('12250.00'),
    'required_in_total': _inr('32250.00'),
    'equity': _inr('100000.00'),
    'left': _inr('67750.00'),
    'leverage_after': '0.645',
    'max_leverage': '2',
    'simulated': true,
  },
  'risk_checks': [
    ...failed,
    {'check': 'max_leverage', 'passed': true},
    {'check': 'max_daily_loss', 'passed': true},
  ],
  'would_be_accepted': accepted,
  'reason_codes': reasons,
  'quote_stale': stale,
  'mode': 'PAPER',
  'simulated': true,
};

const decisionId = 'dec_01jg2m4t6y8a0c2e4g6j8m0p2r';

Map<String, dynamic> passportJson({
  String code = 'REJECTED',
  List<String> reasons = const ['RISK_LIMIT'],
  String? plainReason,
  String? strategy = 'manual-order@1',
}) => {
  'decision_id': decisionId,
  'tenant_id': 'ten_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'account_ref': 'acct-ref',
  'candidate_hash': 'a' * 64,
  'instrument_id': relianceId,
  'decision_time_utc': '2026-12-23T10:15:00Z',
  'sequence': 3,
  'strategy_version': strategy,
  'decision_code': code,
  'reason_codes': reasons,
  'reconciliation_status': 'NOT_APPLICABLE',
  'previous_hash': 'b' * 64,
  'schema_version': 1,
  'signing_key_id': 'key-1',
  'signature': 'sig',
  'absences': <Object>[],
  'plain_reason': plainReason,
  'mode': 'PAPER',
  'simulated': true,
};

/// Signed events in order, from their type and payload.
Map<String, dynamic> timelineJson(List<(String, Map<String, Object?>)> events, {bool complete = true}) => {
  'decision_id': decisionId,
  'events': [
    for (final (index, (type, payload)) in events.indexed)
      {
        'decision_id': decisionId,
        'tenant_id': 'ten_01jg2m4t6y8a0c2e4g6j8m0p2r',
        'sequence': index,
        'event_type': type,
        'event_time': '2026-12-23T10:15:00Z',
        'knowledge_time': '2026-12-23T10:15:01Z',
        'payload': payload,
        'payload_hash': 'c' * 64,
        'previous_hash': index == 0 ? null : 'b' * 64,
        'event_hash': '12345678${'0' * 50}abcdef',
        'schema_version': 1,
        'signing_key_id': 'key-1',
        'signature': 'sig',
        'simulated': true,
      },
  ],
  'complete': complete,
  'simulated': true,
};

Map<String, dynamic> orderJson({
  String id = 'ord_01jg2m4t6y8a0c2e4g6j8m0p2r',
  String state = 'WORKING',
  List<String> reasons = const [],
  Map<String, dynamic>? terms,
  String filled = '0',
}) {
  final quantity = terms?['quantity'] as String? ?? '10';
  return {
    'order_id': id,
    'account_id': 'acc_01jg2m4t6y8a0c2e4g6j8m0p2r',
    'intent': {
      'intent_id': 'int_01jg2m4t6y8a0c2e4g6j8m0p2r',
      'tenant_id': 'ten_01jg2m4t6y8a0c2e4g6j8m0p2r',
      'account_id': 'acc_01jg2m4t6y8a0c2e4g6j8m0p2r',
      'instrument_id': terms?['instrument_id'] ?? relianceId,
      'side': terms?['side'] ?? 'BUY',
      'type': terms?['type'] ?? 'LIMIT',
      'quantity': quantity,
      'limit_price': terms == null ? '2450.00' : terms['limit_price'],
      'stop_price': terms?['stop_price'],
      'time_in_force': terms?['time_in_force'] ?? 'DAY',
      'client_order_id': terms?['client_order_id'] ?? 'earlier-order-1',
      'source': 'MANUAL',
      'mode': 'PAPER',
      'decision_time': '2026-12-23T10:15:00Z',
      'expires_at': '2026-12-23T10:16:00Z',
      'decision_id': decisionId,
      'intent_hash': 'a' * 64,
    },
    'state': state,
    'reason_codes': reasons,
    'filled_quantity': filled,
    'remaining_quantity': '${int.parse(quantity) - int.parse(filled)}',
    'average_fill_price': filled == '0' ? null : _inr('2449.95'),
    'venue': 'PAPER',
    'fills': [
      if (filled != '0')
        {
          'fill_id': 'fil_01jg2m4t6y8a0c2e4g6j8m0p2r',
          'order_id': id,
          'account_id': 'acc_01jg2m4t6y8a0c2e4g6j8m0p2r',
          'instrument_id': relianceId,
          'venue': 'PAPER',
          'venue_execution_id': 'x-1',
          'side': 'BUY',
          'quantity': filled,
          'price': _inr('2449.95'),
          'fees': _costs(),
          'executed_at': '2026-12-23T10:15:02Z',
          'simulated': true,
        },
    ],
    'created_at': '2026-12-23T10:15:00Z',
    'updated_at': '2026-12-23T10:15:02Z',
    'state_sequence': 3,
    'mode': 'PAPER',
    'simulated': true,
  };
}

const importedAccountId = 'acc_01jg2m4t6y8a0c2e4g6j8m0p2s';

Map<String, dynamic> importedAccountJson({String name = 'Zerodha history'}) => {
  ...accountJson(name: name),
  'account_id': importedAccountId,
  'kind': 'IMPORTED',
  'broker': 'zerodha',
  'mode': 'RESEARCH',
  'simulated': false,
};

Map<String, dynamic> importJobJson({
  String status = 'PARSED',
  int added = 3,
  List<Map<String, dynamic>> issues = const [],
  String? duplicateOf,
}) => {
  'import_id': 'imp_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'account_id': importedAccountId,
  'source': 'ZERODHA_TRADEBOOK_CSV',
  'status': status,
  'counts': {
    'rows_total': 5,
    'rows_new': added,
    'rows_duplicate': 1,
    'rows_amended': 0,
    'rows_unmapped': 1,
    'rows_invalid': 0,
  },
  'issues': issues,
  'duplicate_of': duplicateOf,
  'source_sha256': 'a' * 64,
  'source_confidence': 'USER_IMPORTED',
  'created_at': '2026-12-23T10:15:00Z',
  'applied_at': status == 'APPLIED' ? '2026-12-23T10:16:00Z' : null,
};

const relianceId = 'ins_01jg2m4t6y8a0c2e4g6j8m0p2r';
const bitcoinId = 'ins_01jg2m4t6y8a0c2e4g6j8m0p2s';

Map<String, dynamic> instrumentJson({
  String id = relianceId,
  String symbol = 'RELIANCE',
  String name = 'Reliance Industries',
  String venue = 'NSE',
  String assetClass = 'EQUITY',
  String tickSize = '0.05',
}) => {
  'instrument_id': id,
  'symbol': symbol,
  'name': name,
  'venue': venue,
  'asset_class': assetClass,
  'quote_currency': 'INR',
  'tick_size': tickSize,
  'lot_size': '1',
  'min_quantity': '1',
  'calendar': 'XNSE',
  'status': 'ACTIVE',
  'data_source': 'SYNTHETIC',
};

Map<String, dynamic> quoteJson({String id = relianceId, String? last = '2456.70', bool stale = false}) => {
  'instrument_id': id,
  'bid': '2456.65',
  'ask': '2456.75',
  'last': last,
  'volume': '1204500',
  'currency': 'INR',
  'as_of': '2026-12-23T10:15:00Z',
  'received_at': '2026-12-23T10:15:00Z',
  'stale': stale,
  'data_source': 'SYNTHETIC',
  'sequence': 42,
};

Map<String, dynamic> _inr(String amount) => {'amount': amount, 'currency': 'INR'};

/// A paper account the ledger could value in full.
Map<String, dynamic> portfolioJson() => {
  'account_id': 'acc_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'base_currency': 'INR',
  'cash': [_inr('75432.10')],
  'cash_tracked': true,
  'equity': _inr('100000.00'),
  'gross_exposure': _inr('24567.00'),
  'net_exposure': _inr('24567.00'),
  'positions_cost': _inr('24000.00'),
  'positions_value': _inr('24567.00'),
  'realized_pnl': _inr('-320.50'),
  'unrealized_pnl': _inr('567.00'),
  'net_pnl': _inr('246.50'),
  'fees_paid': _inr('12.40'),
  'open_positions': 1,
  'valuation_complete': true,
  'reconciliation_status': 'NOT_APPLICABLE',
  'source_confidence': 'SYNTHETIC',
  'absences': <Object>[],
  'as_of': '2026-12-23T10:15:00Z',
  'mode': 'PAPER',
  'simulated': true,
};

/// Imported history: no licensed price, so the ledger cannot value it.
Map<String, dynamic> importedPortfolioJson() => {
  ...portfolioJson(),
  'cash': <Object>[],
  'cash_tracked': false,
  'equity': _inr('999999.99'),
  'positions_value': null,
  'unrealized_pnl': _inr('888888.88'),
  'net_pnl': null,
  'realized_pnl': _inr('1500.00'),
  'fees_paid': _inr('0.00'),
  'valuation_complete': false,
  'source_confidence': 'USER_IMPORTED',
  'absences': [
    {'field': 'positions_value', 'reason': 'NOT_LICENSED'},
    {'field': 'cash', 'reason': 'NOT_PROVIDED'},
  ],
  'mode': 'RESEARCH',
  'simulated': false,
};

Map<String, dynamic> positionJson({bool valued = true, bool simulated = true}) => {
  'account_id': 'acc_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'instrument_id': relianceId,
  'quantity': '10',
  'average_cost': _inr('2400.00'),
  'cost_basis': _inr('24000.00'),
  'market_price': valued ? _inr('2456.70') : null,
  'market_value': valued ? _inr('24567.00') : null,
  'unrealized_pnl': valued ? _inr('567.00') : null,
  'realized_pnl': _inr('0.00'),
  'price_stale': false,
  'absences': valued
      ? <Object>[]
      : [
          {'field': 'market_price', 'reason': 'NOT_LICENSED'},
        ],
  'as_of': '2026-12-23T10:15:00Z',
  'simulated': simulated,
};

Map<String, dynamic> noteJson({
  String id = 'jnl_1',
  String text = 'Bought the breakout.',
  String author = 'usr_01jg2m4t6y8a0c2e4g6j8m0p2r',
  String? orderId,
  List<String> tags = const [],
}) => {
  'note_id': id,
  'account_id': 'acc_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'trade_id': null,
  'order_id': orderId,
  'instrument_id': orderId == null ? null : relianceId,
  'text': text,
  'tags': tags,
  'author_id': author,
  'created_at': '2026-12-23T10:15:00Z',
  'updated_at': '2026-12-23T10:15:00Z',
  'version': 1,
  'simulated': true,
};

Map<String, dynamic> reconciliationJson({String? cashFound}) => {
  'reconciliation_id': 'rec_1',
  'account_id': 'acc_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'order_id': 'ord_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'decision_id': decisionId,
  'instrument_id': relianceId,
  'status': cashFound == null ? 'RECONCILED' : 'EXCEPTION',
  'order_state': 'FILLED',
  'checks': [
    {'name': 'FILL', 'agrees': true, 'expected': '10', 'found': '10', 'detail': null},
    {'name': 'POSITION', 'agrees': true, 'expected': '10', 'found': '10', 'detail': null},
    {
      'name': 'CASH',
      'agrees': cashFound == null,
      'expected': '-24531.90',
      'found': cashFound ?? '-24531.90',
      'detail': cashFound == null ? null : 'A charge is missing.',
    },
  ],
  'reconciled_at': '2026-12-23T10:15:02Z',
  'simulated': true,
};

/// Keeps what was handed to the phone's share panel, or fails as a phone without one does.
class FakeSharer implements FileSharer {
  final shared = <({String name, String type, Uint8List bytes})>[];
  bool broken = false;

  @override
  Future<void> share({required String name, required String type, required Uint8List bytes, Rect? origin}) async {
    if (broken) throw const FormatException('no share panel');
    shared.add((name: name, type: type, bytes: bytes));
  }
}
