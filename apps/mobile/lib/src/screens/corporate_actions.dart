import 'package:aadhi_contracts/api.dart' as api;
import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../orders/order_flow.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/day_row.dart';
import '../widgets/failure_view.dart';
import '../widgets/loader_card.dart';
import 'emergency_stop.dart';

/// Splits, bonus issues and dividends of one instrument.
///
/// A simulated instrument has a schedule. For NSE and BSE the list holds only what people of
/// the workspace typed from their own statements, and it says so on every record.
class CorporateActionsCard extends StatefulWidget {
  const CorporateActionsCard({super.key, required this.session, required this.instrument});

  final SessionController session;
  final api.Instrument instrument;

  @override
  State<CorporateActionsCard> createState() => _CorporateActionsCardState();
}

class _CorporateActionsCardState extends State<CorporateActionsCard> {
  late final _actions = Loader(
    widget.session,
    () => widget.session.backend.corporateActions(widget.instrument.instrumentId),
  );
  late final _removal = Submission(widget.session);

  /// Kept after the server was asked to remove it, to tell when it is still there.
  String? _notRemoved;

  bool get _recordsOwn => widget.instrument.dataSource == api.DataSource.USER_HISTORY;

  @override
  void initState() {
    super.initState();
    _actions.load();
  }

  @override
  void dispose() {
    _actions.dispose();
    _removal.dispose();
    super.dispose();
  }

  Future<void> _record() async {
    final made = await Navigator.of(context).push(
      MaterialPageRoute<api.CorporateAction>(
        builder: (_) => CorporateActionFormScreen(session: widget.session, instrument: widget.instrument),
      ),
    );
    if (mounted && made != null) await _actions.load();
  }

  Future<void> _remove(api.CorporateAction action) async {
    final id = action.corporateActionId;
    final sure = await showDialog<bool>(
      context: context,
      // Inside the workspace's navigator, so the app lock covers it too.
      useRootNavigator: false,
      builder: (context) => AlertDialog(
        title: const Text(Strings.removeRecord),
        content: Text(Strings.corporateAction(action)),
        actions: [
          TextButton(onPressed: () => Navigator.of(context).pop(false), child: const Text(Strings.keep)),
          TextButton(onPressed: () => Navigator.of(context).pop(true), child: const Text(Strings.remove)),
        ],
      ),
    );
    if (sure != true || !mounted) return;
    setState(() => _notRemoved = null);
    final done = await _removal.send(id, (key) => widget.session.backend.removeCorporateAction(id, key: key));
    if (!mounted || done == null) return;
    await _actions.load();
    if (!mounted || _actions.failure != null) return;
    // The server does not say whose record it is; it answers as if a colleague's were not there.
    if (_actions.value!.$1.any((a) => a.corporateActionId == id)) setState(() => _notRemoved = id);
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _removal,
    builder: (context, _) => LoaderCard<List<api.CorporateAction>>(
      title: Strings.corporateActions,
      loader: _actions,
      builder: (context, actions) => Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(_recordsOwn ? Strings.corporateActionsOwn : Strings.corporateActionsScheduled),
          if (actions.isEmpty) const Padding(padding: EdgeInsets.only(top: 8), child: Text(Strings.noCorporateActions)),
          // Newest first: the server lists the oldest first.
          for (final action in actions.reversed) _row(context, action),
          if (_removal.failure != null) FailureView(failure: _removal.failure!, compact: true),
          if (_recordsOwn)
            Align(
              alignment: AlignmentDirectional.centerStart,
              child: OutlinedButton(onPressed: _record, child: const Text(Strings.recordCorporateAction)),
            ),
        ],
      ),
    ),
  );

  Widget _row(BuildContext context, api.CorporateAction action) {
    final own = action.origin == api.CorporateActionOriginEnum.USER_RECORDED;
    final small = Theme.of(context).textTheme.bodySmall;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 8),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(Strings.corporateAction(action), style: const TextStyle(fontWeight: FontWeight.w600)),
          Text(Strings.exDate(action.exDate)),
          if (action.note != null) Text(action.note!),
          Text(own ? Strings.recordedByPerson : Strings.recordedBySchedule, style: small),
          if (action.simulated) const SimulatedBadge(),
          if (_notRemoved == action.corporateActionId) const Text(Strings.notYoursToRemove),
          if (own)
            TextButton(onPressed: _removal.busy ? null : () => _remove(action), child: const Text(Strings.remove)),
        ],
      ),
    );
  }
}

/// Records one split, bonus issue or dividend from a person's own statement.
class CorporateActionFormScreen extends StatefulWidget {
  const CorporateActionFormScreen({super.key, required this.session, required this.instrument});

  final SessionController session;
  final api.Instrument instrument;

  @override
  State<CorporateActionFormScreen> createState() => _CorporateActionFormScreenState();
}

class _CorporateActionFormScreenState extends State<CorporateActionFormScreen> {
  final _new = TextEditingController();
  final _old = TextEditingController();
  final _cash = TextEditingController();
  final _note = TextEditingController();
  late final _submission = Submission(widget.session);
  api.CorporateActionType _type = api.CorporateActionType.SPLIT;
  DateTime? _day;

  @override
  void dispose() {
    for (final field in [_new, _old, _cash, _note]) {
      field.dispose();
    }
    _submission.dispose();
    super.dispose();
  }

  bool get _dividend => _type == api.CorporateActionType.DIVIDEND;

  static int? _shares(TextEditingController field) {
    final value = int.tryParse(field.text);
    return value != null && value >= 1 && value <= 10000 ? value : null;
  }

  bool get _ready {
    if (_day == null) return false;
    if (_dividend) return TypedNumber.isPositive(TypedNumber.clean(_cash.text));
    return _shares(_new) != null && _shares(_old) != null;
  }

  Future<void> _save() async {
    final note = _note.text.trim();
    final input = api.CorporateActionInput(
      instrumentId: widget.instrument.instrumentId,
      type: _type,
      exDate: _day!,
      ratioNew: _dividend ? null : _shares(_new),
      ratioOld: _dividend ? null : _shares(_old),
      cashPerShare: _dividend ? TypedNumber.clean(_cash.text) : null,
      note: note.isEmpty ? null : note,
    );
    final made = await _submission.send((
      _type,
      _day,
      input.ratioNew,
      input.ratioOld,
      input.cashPerShare,
      note,
    ), (key) => widget.session.backend.recordCorporateAction(input, key: key));
    if (mounted && made != null) Navigator.of(context).pop(made);
  }

  Widget _count(TextEditingController field, String label, {required bool enabled}) => TextField(
    controller: field,
    enabled: enabled,
    keyboardType: TextInputType.number,
    inputFormatters: [FilteringTextInputFormatter.digitsOnly],
    decoration: InputDecoration(
      labelText: label,
      errorText: field.text.isEmpty || _shares(field) != null ? null : Strings.wholeSharesOnly,
      border: const OutlineInputBorder(),
    ),
  );

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.recordCorporateAction),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: ListenableBuilder(
        listenable: Listenable.merge([_submission, _new, _old, _cash]),
        builder: (context, _) {
          final busy = _submission.busy;
          return SingleChildScrollView(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Text(widget.instrument.symbol, style: Theme.of(context).textTheme.titleLarge),
                const Text(Strings.recordCorporateActionIntro),
                const SizedBox(height: 16),
                SegmentedButton<api.CorporateActionType>(
                  segments: [
                    for (final type in api.CorporateActionType.values)
                      ButtonSegment(value: type, label: Text(Strings.corporateActionType(type))),
                  ],
                  selected: {_type},
                  onSelectionChanged: busy ? null : (chosen) => setState(() => _type = chosen.single),
                ),
                const SizedBox(height: 16),
                if (_dividend)
                  TextField(
                    controller: _cash,
                    enabled: !busy,
                    keyboardType: const TextInputType.numberWithOptions(decimal: true),
                    decoration: InputDecoration(
                      labelText: '${Strings.cashPerShare} (${widget.instrument.quoteCurrency})',
                      errorText: _cash.text.isEmpty || TypedNumber.isPositive(TypedNumber.clean(_cash.text))
                          ? null
                          : Strings.aboveZero,
                      border: const OutlineInputBorder(),
                    ),
                  )
                else ...[
                  _count(
                    _new,
                    _type == api.CorporateActionType.SPLIT ? Strings.sharesAfterSplit : Strings.freeShares,
                    enabled: !busy,
                  ),
                  const SizedBox(height: 16),
                  _count(
                    _old,
                    _type == api.CorporateActionType.SPLIT ? Strings.sharesBeforeSplit : Strings.forSharesHeld,
                    enabled: !busy,
                  ),
                ],
                DayRow(
                  Strings.exDateLabel,
                  _day,
                  busy ? null : (day) => setState(() => _day = day),
                  firstDay: DateTime.utc(1990),
                  lastDay: DayRow.today().add(const Duration(days: 365)),
                ),
                TextField(
                  controller: _note,
                  enabled: !busy,
                  maxLength: 140,
                  decoration: const InputDecoration(labelText: Strings.recordNote, border: OutlineInputBorder()),
                ),
                if (_submission.failure != null) FailureView(failure: _submission.failure!, compact: true),
                const SizedBox(height: 16),
                FilledButton(onPressed: busy || !_ready ? null : _save, child: const Text(Strings.save)),
                if (busy) const LinearProgressIndicator(minHeight: 2),
              ],
            ),
          );
        },
      ),
    ),
  );
}
