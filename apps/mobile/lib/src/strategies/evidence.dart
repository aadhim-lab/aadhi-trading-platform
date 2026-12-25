import 'package:aadhi_contracts/api.dart' as api;

import '../api/backend.dart';

/// The final checks and tests of a strategy, newest first, and whether there are older ones.
typedef StrategyResults = ({List<api.ExperimentResult> checks, List<api.Backtest> tests, bool more});

/// Reads the newest [pages] pages of each.
Future<StrategyResults> readResults(Backend backend, String strategyId, int pages) async {
  final checks = <api.ExperimentResult>[];
  final tests = <api.Backtest>[];
  Future<bool> read<P>(Future<P> Function(String? cursor) ask, String? Function(P page) take) async {
    String? cursor;
    for (var page = 0; page < pages; page++) {
      cursor = take(await ask(cursor));
      if (cursor == null) return false;
    }
    return true;
  }

  final more = await Future.wait([
    read((cursor) => backend.evaluations(strategyId, cursor: cursor), (page) {
      checks.addAll(page.items);
      return page.nextCursor;
    }),
    read((cursor) => backend.backtests(strategyId, cursor: cursor), (page) {
      tests.addAll(page.items);
      return page.nextCursor;
    }),
  ]);
  return (checks: checks, tests: tests, more: more.contains(true));
}

/// What one test or final check says about a strategy version, in one shape.
class Evidence {
  Evidence._check(api.ExperimentResult check, this.metrics)
    : checkStatus = check.status,
      test = null,
      reason = check.plainReason,
      unseen = true,
      from = metrics.from ?? check.protocol.holdoutFrom,
      to = metrics.to ?? check.protocol.holdoutTo,
      instrumentIds = check.instrumentIds,
      source = check.dataSource,
      dataset = check.datasetHash,
      engine = check.engineVersion,
      costs = check.costModelVersion,
      before = check.earlierEvaluations ?? 0,
      baseline = check.protocol.baseline,
      sharingNotice = check.sharingNotice;

  Evidence._test(api.Backtest this.test, this.metrics)
    : checkStatus = null,
      reason = test.assessment?.plainReason,
      unseen = test.outOfSample != null,
      from = metrics.from ?? test.request.from,
      to = metrics.to ?? test.effectiveTo ?? test.request.to,
      instrumentIds = test.request.instrumentIds,
      source = test.dataSource,
      dataset = test.datasetHash,
      engine = test.engineVersion,
      costs = test.request.costModelVersion,
      before = test.attemptsBeforeThis ?? 0,
      baseline = null,
      sharingNotice = test.sharingNotice;

  /// The one result that speaks for a version. A final check comes first, then a test judged on
  /// prices it had not seen, then any other test. Of each kind the newest, never the best
  /// looking. Both lists are newest first.
  static Evidence? of(String versionId, List<api.ExperimentResult> checks, List<api.Backtest> tests) {
    for (final check in checks) {
      final metrics = check.metrics;
      if (check.protocol.strategyVersionId == versionId && metrics != null) return Evidence._check(check, metrics);
    }
    final done = tests.where(
      (t) => t.request.strategyVersionId == versionId && t.status == api.BacktestStatusEnum.SUCCEEDED,
    );
    final test = done.where((t) => t.outOfSample != null).firstOrNull ?? done.firstOrNull;
    final metrics = test?.outOfSample ?? test?.inSample;
    return test == null || metrics == null ? null : Evidence._test(test, metrics);
  }

  /// Where a final check stands. Null for a test.
  final api.ExperimentResultStatusEnum? checkStatus;

  /// The test itself. Null for a final check.
  final api.Backtest? test;

  final String? reason;
  final api.BacktestMetrics metrics;

  /// Whether the prices it was judged on were kept away from the tuning.
  final bool unseen;
  final DateTime from;
  final DateTime to;
  final List<String> instrumentIds;
  final api.DataSource? source;
  final String? dataset;
  final String? engine;
  final String? costs;

  /// How many of the same kind were run on this strategy earlier.
  final int before;
  final api.ExperimentProtocolBaselineEnum? baseline;

  /// The server's line when the prices behind the figures may not be passed on.
  final String? sharingNotice;

  bool get isCheck => checkStatus != null;
}
