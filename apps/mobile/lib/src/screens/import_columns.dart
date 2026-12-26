import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/backend.dart';
import '../strings.dart';
import '../widgets/failure_view.dart';

/// Asks which column of a trade file is which. The service suggests; the person decides.
class ImportColumnsForm extends StatefulWidget {
  const ImportColumnsForm({
    super.key,
    required this.read,
    required this.busy,
    required this.onSubmit,
    required this.onBack,
    this.initial,
    this.failure,
  });

  final api.ImportFileColumns read;

  /// What was chosen before, when the person comes back to change it.
  final api.ImportMapping? initial;
  final bool busy;
  final ApiFailure? failure;
  final void Function(api.ImportMapping mapping) onSubmit;
  final VoidCallback onBack;

  @override
  State<ImportColumnsForm> createState() => _ImportColumnsFormState();
}

class _ImportColumnsFormState extends State<ImportColumnsForm> {
  static const _fields = [
    api.ImportField.SYMBOL,
    api.ImportField.SIDE,
    api.ImportField.QUANTITY,
    api.ImportField.PRICE,
    api.ImportField.EXECUTED_AT,
    api.ImportField.TRADE_DATE,
    api.ImportField.TRADE_TIME,
    api.ImportField.EXCHANGE,
    api.ImportField.ISIN,
    api.ImportField.TRADE_ID,
    api.ImportField.ORDER_ID,
    api.ImportField.STATUS,
  ];

  late final _broker = TextEditingController(text: widget.initial?.broker);
  late final _exchange = TextEditingController(text: widget.initial?.exchange);
  late final Map<api.ImportField, int> _chosen = {
    for (final choice in widget.initial?.columns ?? widget.read.suggested) choice.field: choice.column,
  };
  late api.ImportDateOrder? _order = widget.initial?.dateOrder ?? widget.read.dateOrder;
  late String _zone = widget.initial?.timeZone ?? widget.read.timeZone ?? 'Asia/Kolkata';

  @override
  void dispose() {
    _broker.dispose();
    _exchange.dispose();
    super.dispose();
  }

  api.ImportFileColumn? _column(api.ImportField field) =>
      widget.read.columns.where((column) => column.column == _chosen[field]).firstOrNull;

  bool _has(api.ImportField field) => _chosen.containsKey(field);
  bool get _twice => _chosen.values.toSet().length != _chosen.length;

  List<String> get _missing => [
    if (_broker.text.trim().isEmpty) 'the broker',
    for (final field in _fields.take(4))
      if (!_has(field)) Strings.importField(field).toLowerCase(),
    if (!_has(api.ImportField.EXECUTED_AT) && !_has(api.ImportField.TRADE_DATE)) 'the date',
    if (!_has(api.ImportField.EXCHANGE) && _exchange.text.trim().isEmpty) 'the exchange',
    if (widget.read.dateOrderUnclear && _order == null) 'how the dates are written',
  ];

  void _submit() => widget.onSubmit(
    api.ImportMapping(
      broker: _broker.text.trim(),
      headerRow: widget.read.headerRow,
      columns: [
        for (final field in _fields)
          if (_column(field) case final column?)
            api.ImportColumnChoice(field: field, column: column.column, name: column.name),
      ],
      exchange: _has(api.ImportField.EXCHANGE) ? null : _exchange.text.trim().toUpperCase(),
      dateOrder: _order,
      timeZone: _zone,
      isins: widget.initial?.isins ?? const {},
    ),
  );

  Widget _choice<T>(String label, T value, Map<T, String> items, void Function(T value) onChanged, {String? hint}) =>
      Padding(
        padding: const EdgeInsets.only(bottom: 16),
        child: DropdownButtonFormField<T>(
          initialValue: value,
          isExpanded: true,
          decoration: InputDecoration(
            labelText: label,
            helperText: hint == null || hint.isEmpty ? null : hint,
            helperMaxLines: 5,
            border: const OutlineInputBorder(),
          ),
          items: [
            for (final MapEntry(:key, value: text) in items.entries)
              DropdownMenuItem(
                value: key,
                child: Text(text, overflow: TextOverflow.ellipsis),
              ),
          ],
          onChanged: widget.busy ? null : (picked) => setState(() => onChanged(picked as T)),
        ),
      );

  Widget _text(String label, String hint, TextEditingController controller, int length) => Padding(
    padding: const EdgeInsets.only(bottom: 16),
    child: TextField(
      controller: controller,
      enabled: !widget.busy,
      maxLength: length,
      decoration: InputDecoration(
        labelText: label,
        helperText: hint,
        helperMaxLines: 3,
        counterText: '',
        border: const OutlineInputBorder(),
      ),
      onChanged: (_) => setState(() {}),
    ),
  );

  @override
  Widget build(BuildContext context) {
    final read = widget.read;
    final missing = _missing;
    final columns = <int, String>{
      0: Strings.notInFile,
      for (final column in read.columns) column.column: column.name.isEmpty ? 'Column ${column.column}' : column.name,
    };
    final dated = _column(api.ImportField.EXECUTED_AT) ?? _column(api.ImportField.TRADE_DATE);
    // Not a lazy list: a field that is scrolled away must keep what was typed.
    return SingleChildScrollView(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(Strings.whichColumn, style: Theme.of(context).textTheme.titleMedium),
          const SizedBox(height: 8),
          Text(Strings.columnsFound(read.headerRow, read.rowsTotal)),
          const SizedBox(height: 16),
          _text(Strings.brokerName, Strings.brokerNameHint, _broker, 40),
          for (final field in _fields)
            _choice<int>(
              Strings.importField(field),
              _chosen[field] ?? 0,
              columns,
              (column) => column == 0 ? _chosen.remove(field) : _chosen[field] = column,
              hint: [
                if (field == api.ImportField.TRADE_ID) Strings.tradeNumberHint,
                if (_column(field) case final column?) Strings.inFile(column.samples.join(', ')),
              ].join('\n'),
            ),
          if (!_has(api.ImportField.EXCHANGE)) _text(Strings.everyExchange, Strings.everyExchangeHint, _exchange, 16),
          _choice<api.ImportDateOrder?>(
            Strings.dateOrder,
            _order,
            {
              null: read.dateOrderUnclear ? Strings.choose : Strings.clearFromFile,
              api.ImportDateOrder.DAY_FIRST: Strings.dayFirst,
              api.ImportDateOrder.MONTH_FIRST: Strings.monthFirst,
              api.ImportDateOrder.YEAR_FIRST: Strings.yearFirst,
            },
            (order) => _order = order,
            hint: dated == null || dated.samples.isEmpty ? null : Strings.inFile(dated.samples.first),
          ),
          _choice<String>(Strings.timesAreIn, _zone, const {
            'Asia/Kolkata': Strings.indianTime,
            'UTC': 'UTC',
          }, (zone) => _zone = zone),
          if (missing.isNotEmpty) Text(Strings.stillNeeded(missing)),
          if (_twice) Text(Strings.columnTwice, style: TextStyle(color: Theme.of(context).colorScheme.error)),
          if (widget.failure != null) FailureView(failure: widget.failure!, compact: true),
          const SizedBox(height: 16),
          FilledButton(
            onPressed: widget.busy || missing.isNotEmpty || _twice ? null : _submit,
            child: const Text(Strings.readTheTrades),
          ),
          TextButton(onPressed: widget.busy ? null : widget.onBack, child: const Text(Strings.chooseAnotherFile)),
          if (widget.busy) const LinearProgressIndicator(minHeight: 2),
        ],
      ),
    );
  }
}

/// Asks for the ISIN of symbols that match no instrument, then has the file read again.
class ImportIsinForm extends StatefulWidget {
  const ImportIsinForm({super.key, required this.symbols, required this.busy, required this.onSubmit});

  final List<String> symbols;
  final bool busy;
  final void Function(Map<String, String> isins) onSubmit;

  @override
  State<ImportIsinForm> createState() => _ImportIsinFormState();
}

class _ImportIsinFormState extends State<ImportIsinForm> {
  static final _isin = RegExp(r'^[A-Z]{2}[A-Z0-9]{9}[0-9]$');

  /// More than these follow once the first are done.
  late final _typed = {for (final symbol in widget.symbols.take(20)) symbol: TextEditingController()};

  @override
  void dispose() {
    for (final text in _typed.values) {
      text.dispose();
    }
    super.dispose();
  }

  Map<String, String> get _given => {
    for (final MapEntry(:key, :value) in _typed.entries)
      if (value.text.trim().isNotEmpty) key: value.text.trim().toUpperCase(),
  };

  @override
  Widget build(BuildContext context) {
    final given = _given;
    return Padding(
      padding: const EdgeInsets.only(top: 24),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(Strings.notRecognised, style: Theme.of(context).textTheme.titleSmall),
          const SizedBox(height: 8),
          const Text(Strings.isinIntro),
          const SizedBox(height: 16),
          for (final MapEntry(key: symbol, value: text) in _typed.entries)
            Padding(
              padding: const EdgeInsets.only(bottom: 16),
              child: TextField(
                controller: text,
                enabled: !widget.busy,
                textCapitalization: TextCapitalization.characters,
                decoration: InputDecoration(
                  labelText: Strings.isinOf(symbol),
                  errorText: given[symbol] == null || _isin.hasMatch(given[symbol]!) ? null : Strings.isinWrong,
                  border: const OutlineInputBorder(),
                ),
                onChanged: (_) => setState(() {}),
              ),
            ),
          OutlinedButton(
            onPressed: widget.busy || given.isEmpty || !given.values.every(_isin.hasMatch)
                ? null
                : () => widget.onSubmit(given),
            child: const Text(Strings.readAgain),
          ),
        ],
      ),
    );
  }
}

/// The first rows as the server understood them, to be compared with the file.
class ImportSample extends StatelessWidget {
  const ImportSample({super.key, required this.rows});

  final List<api.ImportSampleRow> rows;

  /// In Indian time, as the exchanges and their brokers write it, so that the day is the same
  /// as in the file.
  static String _moment(DateTime time) {
    final there = time.toUtc().add(const Duration(hours: 5, minutes: 30)).toIso8601String();
    return '${there.substring(0, 10)} ${there.substring(11, 19)} ${Strings.indianTime}';
  }

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(top: 24),
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text(Strings.firstRows, style: Theme.of(context).textTheme.titleSmall),
        const Text(Strings.compareRows),
        for (final row in rows)
          ListTile(
            dense: true,
            contentPadding: EdgeInsets.zero,
            title: Text('${Strings.side(row.side)} ${row.quantity} ${row.exchange}:${row.symbol}'),
            subtitle: Text('${Strings.money(row.price)} · ${_moment(row.executedAt)}'),
          ),
      ],
    ),
  );
}
