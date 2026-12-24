import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/foreground_timer.dart';
import '../api/loader.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import 'candle_chart.dart';
import 'form_parts.dart';
import 'loader_card.dart';

/// The price history of one instrument, with a choice of candle length.
///
/// While it is on screen it reads the newest candles again, at most once a minute.
class PriceHistory extends StatefulWidget {
  const PriceHistory({super.key, required this.session, required this.instrument});

  final SessionController session;
  final api.Instrument instrument;

  @override
  State<PriceHistory> createState() => PriceHistoryState();
}

class PriceHistoryState extends State<PriceHistory> {
  api.CandleInterval _interval = api.CandleInterval.n15m;
  late Loader<api.CandlePage> _candles = _read();
  late final ForegroundTimer _timer;

  @override
  void initState() {
    super.initState();
    _timer = ForegroundTimer(const Duration(minutes: 1), reload);
  }

  @override
  void dispose() {
    _timer.dispose();
    _candles.dispose();
    super.dispose();
  }

  Loader<api.CandlePage> _read() {
    final interval = _interval;
    return Loader(widget.session, () => widget.session.backend.candles(widget.instrument.instrumentId, interval))
      ..load();
  }

  Future<void> reload() => _candles.load();

  /// Another candle length starts empty, so old candles never stand under a new length.
  void _choose(api.CandleInterval interval) {
    if (interval == _interval) return;
    final old = _candles;
    setState(() {
      _interval = interval;
      _candles = _read();
    });
    old.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        const SizedBox(height: 16),
        Semantics(
          container: true,
          label: Strings.candleLength,
          child: Wrap(
            spacing: 4,
            children: [
              for (final interval in api.CandleInterval.values)
                ChoiceChip(
                  label: Text(Strings.candleInterval(interval)),
                  labelPadding: const EdgeInsets.symmetric(horizontal: 4),
                  // The tick would push the last choice onto a second line.
                  showCheckmark: false,
                  selected: interval == _interval,
                  onSelected: (_) => _choose(interval),
                ),
            ],
          ),
        ),
        LoaderCard<api.CandlePage>(
          key: ValueKey(_interval),
          title: Strings.priceHistory,
          loader: _candles,
          simulated: widget.instrument.dataSource == api.DataSource.SYNTHETIC,
          builder: (context, page) => page.items.isEmpty
              ? Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    Text(Strings.noPriceHistory, style: theme.textTheme.titleSmall),
                    const SizedBox(height: 4),
                    const Text(Strings.noPriceHistoryDetail),
                  ],
                )
              : Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    CandleChart(candles: page.items, symbol: widget.instrument.symbol),
                    SharingNotice(page.sharingNotice),
                  ],
                ),
        ),
      ],
    );
  }
}
