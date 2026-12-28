// V3-13.15 and V3-13.16, client side: opportunities and trading costs. What is unknown is
// said to be unknown, never shown as zero, and an estimate is never shown as a result.
import 'dart:convert';

import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:aadhi_mobile/src/widgets/brand_widgets.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

const paperId = 'acc_01jg2m4t6y8a0c2e4g6j8m0p2r';
const candidateId = 'cnd_01jg2m4t6y8a0c2e4g6j8m0p2r';

Map<String, dynamic> inr(String amount) => {'amount': amount, 'currency': 'INR'};

Map<String, dynamic> costs(String total, {String? brokerage}) => {
  'currency': 'INR',
  'brokerage': brokerage,
  'exchange_fees': '0.00',
  'spread': null,
  'total': total,
};

Map<String, dynamic> candidate({
  String code = 'PROPOSED',
  String reason = 'OK',
  bool priced = true,
  List<Map<String, String>> absences = const [],
}) => {
  'candidate_id': candidateId,
  'decision_id': decisionId,
  'tenant_id': 'ten_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'account_scope': paperId,
  'strategy_version': 'momentum@3',
  'instrument_ids': [relianceId],
  'venue_ids': ['PAPER'],
  'side': 'BUY',
  'observation_time': '2026-12-23T09:30:00Z',
  'expiry_time': '2026-12-23T09:35:00Z',
  'gross_edge': priced ? inr('3000.00') : null,
  'cost_breakdown': priced ? costs('402.96', brokerage: '100.00') : null,
  'net_edge': priced ? inr('2597.04') : null,
  'conservative_net_edge': priced ? inr('847.04') : null,
  'threshold': inr('50.00'),
  'quantity': '100',
  'policy_version': 'voro-policy@1',
  'eligibility_status': 'ELIGIBLE',
  'decision_code': code,
  'decision_reason': reason,
  'reason_codes': [reason],
  'absences': absences,
  'candidate_hash': 'a' * 64,
  'trace_id': 't',
  'mode': 'PAPER',
  'simulated': true,
};

Map<String, dynamic> report({String source = 'RECORDED', String total = '4.42', bool measured = true}) => {
  'tca_id': 'tca_01jg2m4t6y8a0c2e4g6j8m0p2r',
  'subject_id': 'ord_1',
  'account_id': paperId,
  'instrument_id': relianceId,
  'stage': 'EXECUTION_OBSERVED',
  'coverage': measured ? 'FULL_SHORTFALL' : 'FILL_ONLY',
  'side': 'BUY',
  'intended_quantity': '10',
  'executed_quantity': '10',
  'explicit_costs': costs(total, brokerage: source == 'NONE' ? null : '3.69'),
  'cost_source': source,
  'implementation_shortfall': measured ? inr('-12.50') : null,
  'absences': [
    if (!measured) {'field': 'implementation_shortfall', 'reason': 'NOT_PROVIDED'},
  ],
  'assumptions': ['Charged as delivery.'],
  'calculated_at': '2026-12-23T10:15:00Z',
  'model_version': 'tca@1',
  'simulated': true,
};

Map<String, dynamic> summary({int without = 0, String? bps = '1.80', String total = '4.42', String? estimated}) => {
  'account_id': paperId,
  'cohorts': <Object>[],
  'denominator_policy': 'Every order counts once.',
  'orders': 3,
  'totals': [
    {
      'currency': 'INR',
      'turnover': '24500.00',
      'explicit_costs': costs(total),
      'explicit_cost_bps': bps,
      'estimated_costs': estimated,
      'orders_without_costs': without,
    },
  ],
  'fee_schedules': <Object>[],
  'simulated': true,
};

void main() {
  final brand = loadBrand();

  Future<FakeServer> open(WidgetTester tester, String section, void Function(FakeServer) arrange) async {
    tester.view.physicalSize = const Size(900, 5000);
    tester.view.devicePixelRatio = 2;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: true);
    arrange(t.server);
    await tester.pumpWidget(AadhiApp(brand: brand, session: t.session, picker: FakePicker()));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    await openSection(tester, section);
    return t.server;
  }

  Future<void> tap(WidgetTester tester, Finder finder) async {
    await tester.tap(finder);
    await settle(tester);
  }

  group('V3-13.16 opportunities', () {
    void serve(FakeServer s, List<Map<String, dynamic>> items) {
      s.answers['/v1/opportunities'] = (query) => {
        'items': [
          for (final item in items)
            if (query['decision_code'] == null || query['decision_code'] == item['decision_code']) item,
        ],
        'next_cursor': null,
      };
      s.answers['/v1/opportunities/$candidateId/evidence'] = (_) => {
        'candidate': items.first,
        'attestation': null,
        'empty_fields': [
          {'field': 'benchmark_ref', 'reason': 'NOT_PROVIDED'},
        ],
        'plain_reason': 'Proposed to risk.',
        'simulated': true,
      };
    }

    testWidgets('declined ideas are listed with their reason, and can be filtered', (tester) async {
      await open(
        tester,
        Strings.opportunities,
        (s) => serve(s, [candidate(), candidate(code: 'NO_TRADE', reason: 'COST_EXCEEDS_EDGE')]),
      );
      expect(find.text('Buy RELIANCE'), findsNWidgets(2));
      expect(find.text(Strings.sentToRisk), findsOneWidget);
      expect(find.text(Strings.reasonCodeText('COST_EXCEEDS_EDGE')), findsOneWidget);
      expect(find.text(Strings.estimatesNote), findsOneWidget);
      expect(find.byType(SimulatedBadge), findsOneWidget);
      await tap(tester, find.text(Strings.allDecisions));
      await tap(tester, find.text('No trade').last);
      expect(find.text('Buy RELIANCE'), findsOneWidget);
      expect(find.text(Strings.sentToRisk), findsNothing);
    });

    testWidgets('the evidence shows the estimate as an estimate, and links the signed record', (tester) async {
      await open(tester, Strings.opportunities, (s) => serve(s, [candidate()]));
      await tap(tester, find.text('Buy RELIANCE'));
      expect(find.text('847.04 INR'), findsOneWidget);
      expect(find.text('402.96 INR'), findsOneWidget);
      expect(find.textContaining(Strings.estimatesNote), findsOneWidget);
      expect(find.text(Strings.noSecondCheck), findsOneWidget);
      await tap(tester, find.text(Strings.emptyFields));
      expect(
        find.text('What it is measured against: ${Strings.absence(api.AbsenceReason.NOT_PROVIDED)}'),
        findsOneWidget,
      );
      await tap(tester, find.text(Strings.openDecision));
      expect(find.widgetWithText(AppBar, Strings.decision), findsOneWidget);
    });

    testWidgets('V3-09.12: every cost line that is in the total is listed, and one that does not apply says why', (
      tester,
    ) async {
      await open(
        tester,
        Strings.opportunities,
        (s) => serve(s, [
          {
            ...candidate(),
            'cost_breakdown': {...costs('402.96', brokerage: '100.00'), 'execution_failure': '2.96'},
            'cost_coverage': [
              {
                'component': 'EXECUTION_FAILURE',
                'applies': true,
                'reason': 'ORDER_MAY_HAVE_TO_BE_SENT_AGAIN',
                'amount': '2.96',
              },
              {'component': 'BORROW', 'applies': false, 'reason': 'NOT_A_SHORT_SALE', 'amount': '0'},
            ],
          },
        ]),
      );
      await tap(tester, find.text('Buy RELIANCE'));
      expect(find.text(Strings.sentAgain), findsOneWidget);
      expect(find.text('2.96 INR'), findsOneWidget);
      await tap(tester, find.text(Strings.dependingCosts));
      expect(find.text('None: not a short sale'), findsOneWidget);
      expect(find.text(Strings.comparedWithOthers), findsNothing);
    });

    testWidgets('V3-09.17: the score stands with its three cases and the statement on what it is not', (tester) async {
      const statement = 'A measure for comparing ideas. Not a forecast of profit and not an approval.';
      await open(
        tester,
        Strings.opportunities,
        (s) => serve(s, [
          {
            ...candidate(),
            // For a sale a higher price is the worse one.
            'side': 'SELL',
            'opportunity_score': {
              'version': 'score@1',
              'score': '-0.0125',
              'scenarios': [
                for (final (name, price, edge) in [
                  ('ADVERSE', '1260.00', '-1402.96'),
                  ('EXPECTED', '1230.00', '2597.04'),
                  ('FAVOURABLE', '1190.00', '5597.04'),
                ])
                  {'name': name, 'price': price, 'net_edge': inr(edge), 'net_edge_rate': '0.01'},
              ],
              'confidence': '0.61',
              'liquidity_headroom': '0.8',
              'statement': statement,
            },
          },
        ]),
      );
      await tap(tester, find.text('Sell RELIANCE'));
      expect(find.text('After costs, at the worst forecast price (1260.00)'), findsOneWidget);
      expect(find.text('After costs, at the best forecast price (1190.00)'), findsOneWidget);
      expect(find.text('\u22121402.96 INR'), findsOneWidget);
      expect(find.text('+5597.04 INR'), findsOneWidget);
      expect(find.text('\u22121.25%'), findsOneWidget);
      expect(find.text(statement), findsOneWidget);
    });

    testWidgets('V3-09.12: a size that no venue takes is said to be the reason', (tester) async {
      await open(
        tester,
        Strings.opportunities,
        (s) => serve(s, [
          {
            ...candidate(code: 'REJECTED', reason: 'INELIGIBLE'),
            'size_breaches': ['LOT_SIZE', 'INVENTORY'],
          },
        ]),
      );
      await tap(tester, find.text('Buy RELIANCE'));
      expect(find.textContaining(Strings.sizeNotPlaceable), findsOneWidget);
      expect(find.textContaining('The account does not hold that much to sell.'), findsOneWidget);
    });

    testWidgets('V3-09.12: an idea without a conversion rate says so, and a rate can be entered there', (tester) async {
      const rates = '/v1/accounts/$paperId/fx-rates';
      var appliesFrom = DateTime.now().toUtc().subtract(const Duration(days: 5));
      final server = await open(tester, Strings.opportunities, (s) {
        serve(s, [
          {
            ...candidate(
              code: 'NO_TRADE',
              reason: 'INCOMPLETE_EVIDENCE',
              priced: false,
              absences: [
                {'field': 'fx_quote', 'reason': 'NOT_PROVIDED'},
              ],
            ),
            'currency': 'USDT',
            'settlement_currency': 'INR',
          },
        ]);
        s.answers['POST $rates'] = (_) => {
          'fx_rate_id': 'fxr_1',
          'account_id': paperId,
          'from_currency': 'USDT',
          'to_currency': 'INR',
          'rate': '83.250000001',
          'as_of': appliesFrom.toIso8601String(),
          'origin': 'USER_PROVIDED',
          'recorded_at': '2026-12-23T09:00:01Z',
        };
      });
      await tap(tester, find.text('Buy RELIANCE'));
      expect(find.text('${Strings.ideaNeedsRate('USDT', 'INR')} ${Strings.ideaRateHelp}'), findsOneWidget);
      await tap(tester, find.text(Strings.enterRate));
      final field = find.widgetWithText(TextField, 'INR for 1 USDT');
      await tester.enterText(field, '0');
      await tester.pump();
      expect(find.text(Strings.aboveZero), findsOneWidget);
      expect(tester.widget<FilledButton>(find.byType(FilledButton)).onPressed, isNull);
      // A decimal comma is never read as a thousands separator.
      await tester.enterText(field, '83,25');
      await tester.pump();
      expect(find.text(Strings.decimalPoint), findsOneWidget);
      expect(tester.widget<FilledButton>(find.byType(FilledButton)).onPressed, isNull);
      await tester.enterText(field, '83.250000001');
      await tester.pump();
      expect(find.text('1 USDT = 83.250000001 INR'), findsOneWidget);
      await tap(tester, find.text(Strings.saveRate));
      await tester.pumpAndSettle();
      final sent = server.calls(rates).single;
      final body = jsonDecode(sent.body) as Map<String, dynamic>;
      expect((body['from_currency'], body['rate'], body['origin']), ('USDT', '83.250000001', 'USER_PROVIDED'));
      // Whole minutes, so that the same time can be chosen again for a correction.
      expect(body['as_of'], matches(RegExp(r':00(\.0+)?Z$')));
      expect(sent.headers['idempotency-key'], isNotEmpty);
      // The ledger counts a rate as out of date after four days, so this one does not help new ideas.
      expect(find.text(Strings.rateSavedOld), findsOneWidget);

      appliesFrom = DateTime.now().toUtc();
      await tap(tester, find.text(Strings.enterRate));
      await tester.enterText(field, '83.3');
      await tester.pump();
      await tap(tester, find.text(Strings.saveRate));
      await tester.pumpAndSettle();
      // The idea stays as it was recorded.
      expect(find.text(Strings.rateSaved), findsOneWidget);
      expect(find.text(Strings.enterRate), findsNothing);
      expect(find.text(Strings.notWorkedOut), findsWidgets);
    });

    testWidgets('V3-09.12: the rate behind the costs is shown with where it comes from', (tester) async {
      Map<String, dynamic> converted({required bool stale}) => {
        ...candidate(),
        'currency': 'USDT',
        'settlement_currency': 'INR',
        'fx_quote': {
          'bid': '83.25',
          'ask': '83.25',
          'as_of': '2026-12-18T09:00:00Z',
          'basis': 'RECORDED_RATE',
          'fx_rate_id': 'fxr_1',
          'origin': 'SIMULATED',
          'stale': stale,
        },
      };
      final server = await open(tester, Strings.opportunities, (s) => serve(s, [converted(stale: false)]));
      await tap(tester, find.text('Buy RELIANCE'));
      expect(find.text('1 USDT = 83.25 INR'), findsOneWidget);
      expect(find.text(Strings.fxOrigin(api.FxRateOrigin.SIMULATED)), findsOneWidget);
      expect(find.text(Strings.fxOutOfDate), findsNothing);
      expect(find.text(Strings.enterRate), findsNothing);

      await tester.pageBack();
      await tester.pumpAndSettle();
      serve(server, [converted(stale: true)]);
      await tap(tester, find.text('Buy RELIANCE'));
      expect(find.text(Strings.fxOutOfDate), findsOneWidget);
      expect(find.text('${Strings.ideaRateOld('USDT', 'INR')} ${Strings.ideaRateHelp}'), findsOneWidget);
      expect(find.text(Strings.enterRate), findsOneWidget);
    });

    testWidgets('what was missing is named, and nothing missing is shown as zero', (tester) async {
      await open(
        tester,
        Strings.opportunities,
        (s) => serve(s, [
          candidate(
            code: 'NO_TRADE',
            reason: 'INCOMPLETE_EVIDENCE',
            priced: false,
            absences: [
              {'field': 'cost_breakdown', 'reason': 'NOT_YET_AVAILABLE'},
            ],
          ),
        ]),
      );
      await tap(tester, find.text('Buy RELIANCE'));
      expect(
        find.textContaining('Cost breakdown: ${Strings.absence(api.AbsenceReason.NOT_YET_AVAILABLE)}'),
        findsOneWidget,
      );
      expect(find.text(Strings.notWorkedOut), findsNWidgets(4));
      expect(find.textContaining('0.00'), findsOneWidget); // the threshold of 50.00 only
    });
  });

  group('V3-13.15 costs', () {
    void serve(FakeServer s, {Map<String, dynamic>? total, List<Map<String, dynamic>>? reports}) {
      s.answers['/v1/tca/summary'] = (_) => total ?? summary();
      s.answers['/v1/tca/orders'] = (_) => {
        'items': reports ?? [report()],
        'next_cursor': null,
      };
    }

    testWidgets('totals and each order are shown as the server stated them', (tester) async {
      await open(tester, Strings.costs, serve);
      expect(find.text('4.42 INR'), findsOneWidget);
      expect(find.text('24500.00 INR'), findsOneWidget);
      expect(find.text('1.80 bps'), findsOneWidget);
      await tap(tester, find.text('Buy 10 RELIANCE'));
      expect(find.text('Recorded with the fill'), findsOneWidget);
      expect(find.text('0.00 INR'), findsOneWidget); // given as zero by the source
      expect(find.text(Strings.spread), findsNothing); // not given
      expect(find.text('-12.50 INR'), findsOneWidget);
      expect(find.text('Charged as delivery.'), findsOneWidget);
    });

    testWidgets('unknown charges are not shown as zero', (tester) async {
      await open(
        tester,
        Strings.costs,
        (s) => serve(
          s,
          total: summary(without: 3, bps: null, total: '0.00'),
          reports: [report(source: 'NONE', total: '0.00', measured: false)],
        ),
      );
      expect(find.text(Strings.leftOut(3)), findsOneWidget);
      expect(find.textContaining('${Strings.charges}: ${Strings.unknownAmount}'), findsOneWidget);
      expect(find.text('0.00 INR'), findsNothing);
      await tap(tester, find.text('Buy 10 RELIANCE'));
      expect(find.text(Strings.chargesUnknown), findsOneWidget);
      expect(find.text(Strings.absence(api.AbsenceReason.NOT_PROVIDED)), findsOneWidget);
      expect(find.text('0.00 INR'), findsNothing);
    });

    testWidgets('an estimated part is named as an estimate', (tester) async {
      await open(tester, Strings.costs, (s) => serve(s, total: summary(estimated: '4.42')));
      expect(find.text(Strings.partEstimated('4.42 INR')), findsOneWidget);
    });

    testWidgets('choosing another account shows only its own costs', (tester) async {
      final server = await open(tester, Strings.costs, (s) {
        s.accounts = [accountJson(), importedAccountJson()];
        s.answers['/v1/tca/summary'] = (query) => summary(total: query['account_id'] == paperId ? '4.42' : '99.10');
        s.answers['/v1/tca/orders'] = (_) => {'items': <Object>[], 'next_cursor': null};
      });
      expect(find.text('4.42 INR'), findsOneWidget);
      server.failing = {'/v1/tca/summary'};
      await tap(tester, find.text('Practice account'));
      await tap(tester, find.text('Zerodha history').last);
      expect(find.text('4.42 INR'), findsNothing);
      expect(find.text('The server had a problem'), findsOneWidget);
    });
  });
}
