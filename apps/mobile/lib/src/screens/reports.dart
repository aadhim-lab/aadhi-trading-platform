import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/backend.dart';
import '../api/loader.dart';
import '../reports/file_sharer.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/account_chooser.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/loader_card.dart';

/// Files of an account's trades, gains and ledger. The server makes them; the phone hands
/// them on unchanged.
class ReportsSection extends StatelessWidget {
  const ReportsSection({super.key, required this.session, required this.sharer});

  final SessionController session;
  final FileSharer sharer;

  @override
  Widget build(BuildContext context) => AccountChooser(
    session: session,
    builder: (context, account) => _Reports(session: session, sharer: sharer, account: account),
  );
}

class _Reports extends StatefulWidget {
  const _Reports({required this.session, required this.sharer, required this.account});

  final SessionController session;
  final FileSharer sharer;
  final api.Account account;

  @override
  State<_Reports> createState() => _ReportsState();
}

class _ReportsState extends State<_Reports> {
  static const _page = 25;

  /// The kinds the ledger makes. Costs have their own section.
  static const _kinds = [api.ReportKind.PNL, api.ReportKind.TRADES, api.ReportKind.LEDGER, api.ReportKind.JOURNAL];

  int _limit = _page;
  api.ReportKind _kind = api.ReportKind.PNL;
  api.ReportFormat _format = api.ReportFormat.CSV;

  /// Days as midnight UTC.
  DateTime? _from;
  DateTime? _to;

  late final _submission = Submission(widget.session);
  late final _reports = Loader(widget.session, () async {
    final backend = widget.session.backend;
    final page = await backend.reports(limit: _limit);
    final accounts = await backend.allAccounts();
    return (page: page, names: {for (final account in accounts) account.accountId: account.name});
  });

  /// The report whose file is being fetched, and why the last one failed.
  String? _fetching;
  ApiFailure? _fileFailure;
  bool _notShared = false;

  @override
  void initState() {
    super.initState();
    _reports.load();
  }

  @override
  void dispose() {
    _submission.dispose();
    _reports.dispose();
    super.dispose();
  }

  bool get _daysOk => _from == null || _to == null || !_to!.isBefore(_from!);

  Future<void> _make() async {
    final to = _to;
    final made = await _submission.send(
      (_kind, _format, _from, _to),
      (key) => widget.session.backend.createReport(
        api.ReportRequest(
          kind: _kind,
          format: _format,
          accountId: widget.account.accountId,
          from: _from,
          // The midnight that ends the last day, so that day is included.
          to: to == null ? null : DateTime.utc(to.year, to.month, to.day + 1),
        ),
        key: key,
      ),
    );
    if (mounted && made != null) await _reports.load();
  }

  Future<void> _share(BuildContext button, api.Report report) async {
    final box = button.findRenderObject() as RenderBox?;
    final origin = box == null ? null : box.localToGlobal(Offset.zero) & box.size;
    setState(() {
      _fetching = report.reportId;
      _fileFailure = null;
      _notShared = false;
    });
    ApiFailure? failure;
    var notShared = false;
    try {
      final bytes = await widget.session.backend.reportFile(report.reportId);
      final csv = report.format == api.ReportFormat.CSV;
      await widget.sharer.share(
        name: '${report.kind}-${report.reportId}.${report.format}'.toLowerCase(),
        type: csv ? 'text/csv' : 'application/json',
        bytes: bytes,
        origin: origin,
      );
    } on ApiFailure catch (error) {
      failure = error;
      widget.session.reportFailure(error);
    } on Exception {
      notShared = true;
    }
    if (!mounted) return;
    setState(() {
      _fetching = null;
      _fileFailure = failure;
      _notShared = notShared;
    });
  }

  Future<void> _pick(DateTime? current, ValueChanged<DateTime?> chosen) async {
    final now = DateTime.now().toUtc();
    final picked = await showDatePicker(
      context: context,
      initialDate: current ?? DateTime.utc(now.year, now.month, now.day),
      firstDate: DateTime.utc(2000),
      lastDate: DateTime.utc(now.year, now.month, now.day),
    );
    if (mounted && picked != null) setState(() => chosen(DateTime.utc(picked.year, picked.month, picked.day)));
  }

  @override
  Widget build(BuildContext context) => RefreshIndicator(
    onRefresh: _reports.load,
    child: SingleChildScrollView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          const Text(Strings.reportsIntro),
          Card(
            margin: const EdgeInsets.only(top: 16),
            child: Padding(
              padding: const EdgeInsets.all(16),
              child: ListenableBuilder(listenable: _submission, builder: (context, _) => _form(context)),
            ),
          ),
          LoaderCard<({api.ReportPage page, Map<String, String> names})>(
            title: Strings.yourReports,
            loader: _reports,
            builder: (context, value) => _list(context, value.page, value.names),
          ),
        ],
      ),
    ),
  );

  Widget _form(BuildContext context) {
    final theme = Theme.of(context);
    final busy = _submission.busy;
    const decoration = InputDecoration(border: OutlineInputBorder(), isDense: true);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Row(
          children: [
            Expanded(child: Text(Strings.makeReport, style: theme.textTheme.titleMedium)),
            if (widget.account.simulated) const SimulatedBadge(),
          ],
        ),
        Text(Strings.reportFor(widget.account.name)),
        const SizedBox(height: 16),
        DropdownButtonFormField<api.ReportKind>(
          initialValue: _kind,
          isExpanded: true,
          decoration: decoration.copyWith(
            labelText: Strings.report,
            helperText: Strings.reportHint(_kind),
            helperMaxLines: 3,
          ),
          items: [for (final kind in _kinds) DropdownMenuItem(value: kind, child: Text(Strings.reportKind(kind)))],
          onChanged: busy ? null : (kind) => setState(() => _kind = kind ?? _kind),
        ),
        const SizedBox(height: 16),
        DropdownButtonFormField<api.ReportFormat>(
          initialValue: _format,
          isExpanded: true,
          decoration: decoration.copyWith(labelText: Strings.fileType),
          items: const [
            DropdownMenuItem(value: api.ReportFormat.CSV, child: Text(Strings.csvFile)),
            DropdownMenuItem(value: api.ReportFormat.JSON, child: Text(Strings.jsonFile)),
          ],
          onChanged: busy ? null : (format) => setState(() => _format = format ?? _format),
        ),
        const SizedBox(height: 8),
        _dayRow(Strings.firstDay, _from, (day) => _from = day, enabled: !busy),
        _dayRow(Strings.lastDay, _to, (day) => _to = day, enabled: !busy),
        if (!_daysOk) Text(Strings.daysWrong, style: TextStyle(color: theme.colorScheme.error)),
        Text(Strings.daysNote, style: theme.textTheme.bodySmall),
        if (_submission.failure != null) FailureView(failure: _submission.failure!, compact: true),
        const SizedBox(height: 16),
        FilledButton(onPressed: busy || !_daysOk ? null : _make, child: const Text(Strings.makeTheReport)),
        if (busy) const LinearProgressIndicator(minHeight: 2),
      ],
    );
  }

  Widget _dayRow(String label, DateTime? value, ValueChanged<DateTime?> chosen, {required bool enabled}) => Row(
    children: [
      Expanded(child: Text(label)),
      if (value != null)
        TextButton(onPressed: enabled ? () => setState(() => chosen(null)) : null, child: const Text(Strings.clearDay)),
      OutlinedButton(
        key: ValueKey(label),
        onPressed: enabled ? () => _pick(value, chosen) : null,
        child: Text(value == null ? Strings.anyDay : Strings.day(value)),
      ),
    ],
  );

  Widget _list(BuildContext context, api.ReportPage page, Map<String, String> names) {
    final theme = Theme.of(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (page.items.isEmpty) ...[
          const Text(Strings.noReports, style: TextStyle(fontWeight: FontWeight.w600)),
          const Text(Strings.noReportsDetail),
        ],
        if (_fileFailure != null) FailureView(failure: _fileFailure!, compact: true),
        if (_notShared) Text(Strings.fileNotShared, style: TextStyle(color: theme.colorScheme.error)),
        for (final report in page.items) _item(context, report, names[report.accountId] ?? Strings.anotherAccount),
        if (page.nextCursor != null && _limit < 500)
          TextButton(
            onPressed: _reports.loading
                ? null
                : () {
                    _limit += _page;
                    _reports.load();
                  },
            child: const Text(Strings.loadMore),
          ),
        if (page.items.isNotEmpty) Text(Strings.saveNote, style: theme.textTheme.bodySmall),
      ],
    );
  }

  Widget _item(BuildContext context, api.Report report, String account) {
    final small = Theme.of(context).textTheme.bodySmall;
    final ready = report.status == api.ReportStatus.READY;
    final kept = report.downloadUrl == null ? null : report.expiresAt;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 8),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              Expanded(
                child: Text(
                  '${Strings.reportKind(report.kind)}, ${report.format}',
                  style: const TextStyle(fontWeight: FontWeight.w600),
                ),
              ),
              if (report.simulated) const SimulatedBadge(),
            ],
          ),
          Text(account),
          Text('${Strings.reportPeriod(report.from, report.to)}, ${Strings.reportLines(report.rowCount)}'),
          Text(Strings.moment(report.createdAt), style: small),
          if (kept != null) Text(Strings.keptUntil(kept), style: small),
          if (ready && report.downloadUrl != null)
            Align(
              alignment: AlignmentDirectional.centerStart,
              child: Builder(
                builder: (button) => TextButton.icon(
                  onPressed: _fetching == null ? () => _share(button, report) : null,
                  icon: const Icon(Icons.ios_share),
                  label: const Text(Strings.saveOrSend),
                ),
              ),
            )
          else
            Text(ready ? Strings.expired : Strings.reportStatus(report.status)),
          if (_fetching == report.reportId) const LinearProgressIndicator(minHeight: 2),
        ],
      ),
    );
  }
}
