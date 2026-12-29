// V3-02.04, client side: the option chain. Generated prices are named as such, a figure the
// server could not work out is never a zero, and an expiry is the same day in every time zone.
import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:aadhi_mobile/src/widgets/brand_widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

const path = '/v1/markets/instruments/$relianceId/option-chain';
const callId = 'ins_01jg2m4t6y8a0c2e4g6j8m0c1l';
const futureId = 'ins_01jg2m4t6y8a0c2e4g6j8m0f1t';

Map<String, dynamic> leg(String id, String symbol, String bid, {String? delta}) => {
  'instrument_id': id,
  'symbol': symbol,
  'bid': bid,
  'ask': '${bid}5',
  'delta': delta,
  'gamma': '0.0021',
  'theta': '-1.35',
  'vega': '2.4',
};

Map<String, dynamic> chain(Map<String, String> query) {
  final day = query['expiry']?.substring(0, 10) ?? '2026-12-31';
  return {
    'underlying_instrument_id': relianceId,
    'underlying_price': '2456.70',
    'currency': 'INR',
    'as_of': '2026-12-28T10:00:00Z',
    'expiry': '${day}T10:00:00Z',
    'expiries': [
      {'day': '2026-12-31', 'expires_at': '2026-12-31T10:00:00Z'},
      {'day': '2027-01-28', 'expires_at': '2027-01-28T10:00:00Z'},
    ],
    'lot_size': '250',
    'future_instrument_id': futureId,
    'future_price': '2461.05',
    'interest_rate': '0.06',
    'volatility': '0.24',
    'rows': [
      {
        'strike': day == '2026-12-31' ? '2400' : '2500',
        'call': leg(callId, 'RELIANCE CE', '71.2', delta: '0.71'),
        'put': leg('ins_01jg2m4t6y8a0c2e4g6j8m0p1t', 'RELIANCE PE', '12.4'),
      },
      {'strike': '2600', 'call': null, 'put': null},
    ],
    'data_source': 'SYNTHETIC',
    'simulated': true,
  };
}

void main() {
  Future<FakeServer> open(WidgetTester tester, void Function(FakeServer) arrange) async {
    tester.view.physicalSize = const Size(400, 3000);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    arrange(t.server);
    await tester.pumpWidget(AadhiApp(brand: loadBrand(), session: t.session, picker: FakePicker()));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    await openSection(tester, Strings.markets);
    await tester.tap(find.text('RELIANCE'));
    await settle(tester);
    await tester.pumpAndSettle();
    return t.server;
  }

  Future<void> tap(WidgetTester tester, Finder finder) async {
    await tester.tap(finder);
    await settle(tester);
    await tester.pumpAndSettle();
  }

  testWidgets('V3-02.04: calls and puts of each expiry, with what moves their price', (tester) async {
    final server = await open(tester, (s) => s.answers[path] = chain);
    await tap(tester, find.text(Strings.futuresAndOptions));
    expect(find.text(Strings.formulaPrices), findsOneWidget);
    expect(find.byType(SimulatedBadge), findsWidgets);
    expect(find.text('Strike 2400 INR'), findsOneWidget);
    expect(find.textContaining('71.2 ·'), findsOneWidget);
    expect(find.text('Strike 2600 INR'), findsNothing, reason: 'no contract is open there');
    await tap(tester, find.text('Strike 2400 INR'));
    for (final figure in ['0.71', '0.0021', '-1.35', '2.4']) {
      expect(find.text(figure), findsOneWidget);
    }

    await tap(tester, find.text(Strings.optionTypes(api.OptionType.PUT)));
    expect(find.textContaining('Delta ${Strings.noPrice}'), findsOneWidget, reason: 'unknown is not zero');
    expect(find.text(Strings.optionMeaning(api.OptionType.PUT)), findsOneWidget);

    await tap(tester, find.text('2026-12-31'));
    await tap(tester, find.text('2027-01-28').last);
    expect(server.calls(path).last.url.queryParameters['expiry'], startsWith('2027-01-28'));
    expect(find.text('Strike 2500 INR'), findsOneWidget);
    expect(find.text('Strike 2400 INR'), findsNothing);
  });

  testWidgets('an expiry that cannot be read never shows the rows of another one', (tester) async {
    final server = await open(tester, (s) => s.answers[path] = chain);
    await tap(tester, find.text(Strings.futuresAndOptions));
    server.failing = {path};
    await tap(tester, find.text('2026-12-31'));
    await tap(tester, find.text('2027-01-28').last);
    expect(find.text('The server had a problem'), findsOneWidget);
    expect(find.textContaining('Strike '), findsNothing);
  });

  testWidgets('a contract states its end, its strike and what it is written on', (tester) async {
    await open(tester, (s) {
      s.answers[path] = chain;
      s.answers['/v1/markets/instruments/$callId'] = (_) => {
        ...instrumentJson(id: callId, symbol: 'RELIANCE CE', assetClass: 'OPTION'),
        'expiry': '2026-12-31T10:00:00Z',
        'underlying_instrument_id': relianceId,
        'option_type': 'CALL',
        'strike': '2400',
        'settlement_type': 'CASH',
      };
    });
    await tap(tester, find.text(Strings.futuresAndOptions));
    await tap(tester, find.text('Strike 2400 INR'));
    await tap(tester, find.text(Strings.openContract('RELIANCE CE')));
    expect(find.text(Strings.aboutContract), findsOneWidget);
    expect(find.text('2400 INR'), findsOneWidget);
    expect(find.text('2026-12-31 10:00:00 UTC'), findsOneWidget);
    expect(find.text(Strings.optionMeaning(api.OptionType.CALL)), findsOneWidget);
    expect(find.text('${Strings.writtenOn}: RELIANCE'), findsOneWidget);
    expect(find.text(Strings.trade), findsWidgets);
    expect(find.text(Strings.futuresAndOptions), findsNothing, reason: 'nothing is written on an option');
  });

  group('V3-29.03: what one lot comes to at its end', () {
    Map<String, dynamic> inr(String amount) => {'amount': amount, 'currency': 'INR'};
    Map<String, dynamic> point(String price, String change, String worth, String result) => {
      'underlying_price': price,
      'change_pct': change,
      'worth': inr(worth),
      'result': inr(result),
    };
    final payoff = <String, dynamic>{
      'instrument_id': callId,
      'currency': 'INR',
      'units': '250',
      'price': '71.25',
      'price_as_of': '2026-12-28T10:00:00Z',
      'underlying_price': '2456.70',
      'largest_loss': inr('17812.50'),
      'break_even': '2471.25',
      'points': [
        point('2400', '-2.3', '0.00', '-17812.50'),
        point('2456.70', '0.0', '14175.00', '-3637.50'),
        point('2471.25', '0.6', '17812.50', '0.00'),
        point('2600', '5.8', '50000.00', '32187.50'),
      ],
      'data_source': 'SYNTHETIC',
      'simulated': true,
    };
    const at = '/v1/markets/instruments/$callId/payoff';

    Future<FakeServer> openCall(WidgetTester tester, Map<String, dynamic>? answer) async {
      final server = await open(tester, (s) {
        s.answers[path] = chain;
        if (answer != null) s.answers[at] = (_) => answer;
        s.answers['/v1/markets/instruments/$callId'] = (_) => {
          ...instrumentJson(id: callId, symbol: 'RELIANCE CE', assetClass: 'OPTION'),
          'underlying_instrument_id': relianceId,
        };
      });
      await tap(tester, find.text(Strings.futuresAndOptions));
      await tap(tester, find.text('Strike 2400 INR'));
      await tap(tester, find.text(Strings.openContract('RELIANCE CE')));
      return server;
    }

    testWidgets('every figure is the server\'s, with a sign, the price now and the break-even', (tester) async {
      await openCall(tester, payoff);
      expect(find.text('17812.50 INR'), findsOneWidget);
      expect(find.text('2471.25 INR'), findsOneWidget);
      expect(find.text('Ends at 2400 · \u22122.3%'), findsOneWidget);
      expect(find.text('Ends at 2456.70 · now'), findsOneWidget);
      expect(find.text('Ends at 2471.25 · +0.6% · comes out even'), findsOneWidget);
      expect(find.text(Strings.payoffResult('+32187.50 INR', '50000.00 INR')), findsOneWidget);
      expect(find.text(Strings.payoffNote), findsOneWidget);
      expect(find.bySemanticsLabel(Strings.payoffChart('RELIANCE CE', '2400', '2600')), findsOneWidget);
    });

    testWidgets('an option that can never come out even says so', (tester) async {
      await openCall(tester, {...payoff, 'break_even': null});
      expect(find.text(Strings.noEndPrice), findsOneWidget);
      expect(find.text(Strings.neverEven), findsOneWidget);
    });

    testWidgets('without a price there is a reason and no figure', (tester) async {
      await openCall(tester, {
        ...payoff,
        for (final field in ['price', 'price_as_of', 'underlying_price', 'largest_loss', 'break_even']) field: null,
        'points': <Object>[],
      });
      expect(find.text(Strings.payoffNoPrice), findsOneWidget);
      expect(find.text(Strings.payoffLargestLoss), findsNothing);
    });

    testWidgets('a server from before this shows nothing about it', (tester) async {
      await openCall(tester, null);
      expect(find.text(Strings.aboutContract), findsOneWidget);
      expect(find.text(Strings.payoffTitle), findsNothing);
    });
  });

  testWidgets('an instrument without options, or an older server, shows no way to them', (tester) async {
    await open(tester, (_) {});
    expect(find.text(Strings.futuresAndOptions), findsNothing);
    expect(find.text(Strings.aboutContract), findsNothing);
  });
}
