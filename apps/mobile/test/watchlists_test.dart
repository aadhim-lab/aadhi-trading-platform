// V3-04.02, client side: the person's own lists and price alerts. A change made elsewhere is
// never overwritten, and an alert informs only.
import 'dart:convert';

import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/screens/markets.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

const listId = 'wl_01jg2m4t6y8a0c2e4g6j8m0p2r';
const listPath = '/v1/markets/watchlists/$listId';
const alertId = 'pal_01jg2m4t6y8a0c2e4g6j8m0p2r';
const alertPath = '/v1/markets/price-alerts/$alertId';

Map<String, dynamic> listJson(List<String> ids, {String name = 'Morning', int version = 3}) => {
  'watchlist_id': listId,
  'name': name,
  'instrument_ids': ids,
  'version': version,
  'created_at': '2026-12-23T09:00:00Z',
  'updated_at': '2026-12-23T09:00:00Z',
};

Map<String, dynamic> priceAlertJson({String status = 'ACTIVE', String? note}) => {
  'price_alert_id': alertId,
  'user_id': 'usr_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'instrument_id': relianceId,
  'symbol': 'RELIANCE',
  'venue': 'NSE',
  'condition': 'ABOVE',
  'price': '2500.05',
  'currency': 'INR',
  'note': note,
  'expires_at': null,
  'status': status,
  'created_at': '2026-12-23T09:00:00Z',
  'triggered_at': status == 'TRIGGERED' ? '2026-12-23T10:00:00Z' : null,
  'triggered_price': status == 'TRIGGERED' ? '2500.10' : null,
  'data_source': 'SYNTHETIC',
  'simulated': true,
};

void main() {
  Future<FakeServer> open(WidgetTester tester, void Function(FakeServer) arrange) async {
    tester.view.physicalSize = const Size(900, 4000);
    tester.view.devicePixelRatio = 2;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    t.server.instruments = [instrumentJson(), instrumentJson(id: bitcoinId, symbol: 'TCS', name: 'Tata Consultancy')];
    t.server.quotes = [quoteJson(), quoteJson(id: bitcoinId, last: '4100.00')];
    arrange(t.server);
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session, picker: FakePicker()));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    await openSection(tester, Strings.markets);
    return t.server;
  }

  Future<void> tap(WidgetTester tester, Finder finder) async {
    await tester.tap(finder);
    await settle(tester);
  }

  /// The one list, kept as the data service keeps it.
  void keepList(FakeServer server, List<String> ids) {
    var list = listJson(ids);
    server.answers['GET /v1/markets/watchlists'] = (_) => {
      'items': [list],
    };
    server.answers['GET $listPath'] = (_) => list;
    server.answers['PUT $listPath'] = (_) {
      final sent = jsonDecode(server.requests.last.body) as Map<String, dynamic>;
      return list = listJson(
        (sent['instrument_ids'] as List).cast(),
        name: sent['name'] as String,
        version: (list['version'] as int) + 1,
      );
    };
  }

  List<http.Request> sent(FakeServer server, String method, String path) => [
    for (final r in server.requests)
      if (r.method == method && r.url.path.endsWith(path)) r,
  ];

  Future<void> openList(WidgetTester tester) async {
    await tap(tester, find.text(Strings.myLists));
    await tap(tester, find.text('Morning'));
  }

  List<String> shown(WidgetTester tester) => [
    for (final card in tester.widgetList<InstrumentCard>(find.byType(InstrumentCard))) card.instrument.symbol,
  ];

  testWidgets('V3-04.02: a list shows its instruments in its own order with their prices', (tester) async {
    await open(tester, (server) => keepList(server, [bitcoinId, relianceId]));
    await openList(tester);
    expect(shown(tester), ['TCS', 'RELIANCE']);
    expect(find.text('4100.00 INR'), findsOneWidget);
  });

  testWidgets('V3-04.02: moving and removing send the whole list with the version it was read at', (tester) async {
    final server = await open(tester, (server) => keepList(server, [bitcoinId, relianceId]));
    await openList(tester);
    await tap(tester, find.byTooltip(Strings.changeInList('RELIANCE')));
    expect(find.text(Strings.moveDown), findsNothing);
    await tap(tester, find.text(Strings.moveUp));
    final moved = sent(server, 'PUT', listPath).single;
    expect(moved.headers['if-match'], '"3"');
    expect(jsonDecode(moved.body), {
      'name': 'Morning',
      'instrument_ids': [relianceId, bitcoinId],
    });
    expect(shown(tester), ['RELIANCE', 'TCS']);

    await tap(tester, find.byTooltip(Strings.changeInList('RELIANCE')));
    await tap(tester, find.text(Strings.removeFromList));
    expect(sent(server, 'PUT', listPath).last.headers['if-match'], '"4"');
    expect(shown(tester), ['TCS']);
  });

  testWidgets('a change that did not go through is not shown as made', (tester) async {
    final server = await open(tester, (server) => keepList(server, [bitcoinId, relianceId]));
    await openList(tester);
    server.dropOnce.add('PUT $listPath');
    await tap(tester, find.byTooltip(Strings.changeInList('RELIANCE')));
    await tap(tester, find.text(Strings.removeFromList));
    expect(shown(tester), ['TCS', 'RELIANCE']);
  });

  testWidgets('an instrument is added to a list from its own screen', (tester) async {
    final server = await open(tester, (server) => keepList(server, [bitcoinId]));
    await tap(tester, find.text('RELIANCE'));
    await tap(tester, find.text(Strings.addToList));
    CheckboxListTile box() => tester.widget(find.widgetWithText(CheckboxListTile, 'Morning'));
    expect(box().value, isFalse);
    await tap(tester, find.text('Morning'));
    expect((jsonDecode(sent(server, 'PUT', listPath).single.body) as Map)['instrument_ids'], [bitcoinId, relianceId]);
    expect(box().value, isTrue);
  });

  testWidgets('a list is deleted only after it was confirmed', (tester) async {
    final server = await open(tester, (server) {
      keepList(server, []);
      server.answers['DELETE $listPath'] = (_) => {};
    });
    await openList(tester);
    await tap(tester, find.text(Strings.deleteList));
    expect(sent(server, 'DELETE', listPath), isEmpty);
    await tap(tester, find.widgetWithText(FilledButton, Strings.deleteList));
    expect(sent(server, 'DELETE', listPath), hasLength(1));
    expect(find.text(Strings.myListsIntro), findsOneWidget);
  });

  testWidgets('V3-04.02: a price alert is sent exactly as typed, on the tick, and never as an order', (tester) async {
    final server = await open(tester, (server) {
      server.answers['POST /v1/markets/price-alerts'] = (_) => priceAlertJson();
      server.answers['GET /v1/markets/price-alerts'] = (_) => {
        'items': [priceAlertJson()],
        'next_cursor': null,
      };
    });
    await tap(tester, find.text('RELIANCE'));
    await tap(tester, find.text(Strings.setPriceAlert));
    final price = find.widgetWithText(TextField, '${Strings.alertPrice} (INR)');
    final set = find.widgetWithText(FilledButton, Strings.setPriceAlert);
    await tester.enterText(price, '2500.03');
    await tester.pump();
    expect(find.text(Strings.onTheTick('0.05')), findsOneWidget);
    expect(tester.widget<FilledButton>(set).onPressed, isNull);
    await tap(tester, find.text(Strings.fallsTo));
    await tester.enterText(price, '2,500.05');
    await tester.pump();
    await tap(tester, set);
    final body = jsonDecode(sent(server, 'POST', '/v1/markets/price-alerts').single.body) as Map;
    expect(body['instrument_id'], relianceId);
    expect(body['condition'], 'BELOW');
    expect(body['price'], '2500.05');
    expect(server.calls('/v1/orders').where((r) => r.method == 'POST'), isEmpty);
    expect(find.text('Watching'), findsOneWidget);
    expect(find.text('When it rises to 2500.05 INR or more'), findsOneWidget);
  });

  testWidgets('a reached alert says when and at what price, and can be watched again or deleted', (tester) async {
    var status = 'TRIGGERED';
    var gone = false;
    final server = await open(tester, (server) {
      server.answers['GET /v1/markets/price-alerts'] = (_) => {
        'items': [if (!gone) priceAlertJson(status: status, note: 'Look at results')],
        'next_cursor': null,
      };
      server.answers['POST $alertPath/rearm'] = (_) => priceAlertJson(status: status = 'ACTIVE');
      server.answers['DELETE $alertPath'] = (_) {
        gone = true;
        return {};
      };
    });
    await tap(tester, find.text(Strings.priceAlerts));
    expect(find.text('Reached 2026-12-23 10:00:00 UTC at 2500.10 INR'), findsOneWidget);
    expect(find.text('Look at results'), findsOneWidget);
    await tap(tester, find.text(Strings.watchAgain));
    expect(find.text('Watching'), findsOneWidget);
    expect(find.text(Strings.watchAgain), findsNothing);
    await tap(tester, find.text(Strings.delete));
    expect(find.text(Strings.noPriceAlerts), findsOneWidget);
    expect(server.calls('/rearm'), hasLength(1));
  });
}
