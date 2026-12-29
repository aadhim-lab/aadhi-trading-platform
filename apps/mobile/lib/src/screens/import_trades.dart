import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../brand/app_theme.dart';
import '../imports/import_flow.dart';
import '../imports/tradebook_picker.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import 'emergency_stop.dart';
import 'import_columns.dart';
import 'trade_checkup.dart';

/// What an import left behind for the rest of the app to show.
class ImportOutcome {
  const ImportOutcome({required this.accountId, required this.openPortfolio});

  final String? accountId;
  final bool openPortfolio;
}

class ImportTradesScreen extends StatefulWidget {
  const ImportTradesScreen({super.key, required this.session, required this.picker});

  final SessionController session;
  final TradebookPicker picker;

  @override
  State<ImportTradesScreen> createState() => _ImportTradesScreenState();
}

class _ImportTradesScreenState extends State<ImportTradesScreen> {
  static const _newAccount = '';

  late final ImportFlow _flow = ImportFlow(session: widget.session, picker: widget.picker);
  final _name = TextEditingController(text: Strings.defaultImportAccountName);

  @override
  void initState() {
    super.initState();
    widget.session.screens.opened(api.ProductScreen.IMPORT);
    _flow.loadAccounts();
  }

  @override
  void dispose() {
    _flow.dispose();
    _name.dispose();
    super.dispose();
  }

  void _send(api.ImportMapping mapping) => _flow.upload(newAccountName: _name.text, mapping: mapping);

  void _chooseBroker(bool any) {
    // A name the person typed stays; the one that was filled in follows the broker.
    final other = _flow.anyBroker ? Strings.defaultHistoryName : Strings.defaultImportAccountName;
    if (_name.text == other) _name.text = any ? Strings.defaultHistoryName : Strings.defaultImportAccountName;
    _flow.chooseBroker(any: any);
  }

  void _leave({bool openPortfolio = false}) =>
      Navigator.of(context)
          .pop(ImportOutcome(accountId: _flow.job?.accountId ?? _flow.accountId, openPortfolio: openPortfolio));

  @override
  Widget build(BuildContext context) => PopScope<ImportOutcome>(
    canPop: false,
    onPopInvokedWithResult: (didPop, _) {
      if (!didPop) _leave();
    },
    child: Scaffold(
      appBar: AppBar(
        title: const Text(Strings.importTrades),
        actions: [EmergencyStopAction(session: widget.session)],
        bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
      ),
      body: SafeArea(
        child: ListenableBuilder(
          listenable: _flow,
          builder: (context, _) {
            if (_flow.loading) return const Center(child: CircularProgressIndicator());
            if (_flow.choosing) {
              return ImportColumnsForm(
                read: _flow.columns!,
                initial: _flow.job?.mapping,
                busy: _flow.busy,
                failure: _flow.failure,
                onSubmit: _send,
                onBack: _flow.startAgain,
              );
            }
            return _flow.job == null ? _form(context) : _preview(context, _flow.job!);
          },
        ),
      ),
    ),
  );

  Widget _form(BuildContext context) {
    final theme = Theme.of(context);
    final file = _flow.file;
    final problem = switch (_flow.fileProblem) {
      FileProblem.wrongType => Strings.wrongFileType,
      FileProblem.empty => Strings.emptyFile,
      FileProblem.tooLarge => Strings.fileTooLarge,
      FileProblem.unreadable => Strings.fileUnreadable,
      null => null,
    };
    final opensAccount = _flow.accountId == null;
    return SingleChildScrollView(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          const Text(Strings.importIntro),
          const SizedBox(height: 16),
          DropdownButtonFormField<bool>(
            initialValue: _flow.anyBroker,
            isExpanded: true,
            decoration: const InputDecoration(labelText: Strings.broker, border: OutlineInputBorder()),
            items: const [
              DropdownMenuItem(value: false, child: Text(Strings.zerodha)),
              DropdownMenuItem(value: true, child: Text(Strings.anotherBroker)),
            ],
            onChanged: _flow.busy ? null : (any) => _chooseBroker(any ?? false),
          ),
          const SizedBox(height: 16),
          DropdownButtonFormField<String>(
            key: ValueKey(_flow.accountId),
            initialValue: _flow.accountId ?? _newAccount,
            isExpanded: true,
            decoration: const InputDecoration(
              labelText: Strings.account,
              helperText: Strings.importAccountHint,
              helperMaxLines: 3,
              border: OutlineInputBorder(),
            ),
            items: [
              for (final a in _flow.accounts) DropdownMenuItem(value: a.accountId, child: Text(a.name)),
              const DropdownMenuItem(value: _newAccount, child: Text(Strings.newImportedAccount)),
            ],
            onChanged: _flow.busy ? null : (id) => _flow.chooseAccount(id == _newAccount ? null : id),
          ),
          if (opensAccount) ...[
            const SizedBox(height: 16),
            TextField(
              controller: _name,
              maxLength: 80,
              enabled: !_flow.busy,
              decoration: const InputDecoration(labelText: Strings.newAccountName, border: OutlineInputBorder()),
            ),
          ],
          const SizedBox(height: 16),
          Card(
            child: ListTile(
              leading: const Icon(Icons.description_outlined),
              title: Text(file?.name ?? (_flow.anyBroker ? Strings.tradeFile : Strings.tradebookFile)),
              subtitle: Text(
                problem ?? (_flow.anyBroker ? Strings.tradeFileHint : Strings.tradebookHint),
                style: problem == null ? null : TextStyle(color: theme.colorScheme.error),
              ),
            ),
          ),
          const SizedBox(height: 8),
          OutlinedButton.icon(
            onPressed: _flow.busy ? null : _flow.chooseFile,
            icon: const Icon(Icons.folder_open),
            label: Text(file == null ? Strings.chooseFile : Strings.chooseAnotherFile),
          ),
          const SizedBox(height: 16),
          Text(Strings.importPreviewNote, style: theme.textTheme.bodySmall),
          if (_flow.failure != null) FailureView(failure: _flow.failure!, compact: true),
          const SizedBox(height: 16),
          ValueListenableBuilder(
            valueListenable: _name,
            builder: (context, name, _) => FilledButton(
              onPressed: _flow.busy || file == null || problem != null || (opensAccount && name.text.trim().isEmpty)
                  ? null
                  : _flow.anyBroker
                  ? _flow.readColumns
                  : () => _flow.upload(newAccountName: _name.text),
              child: const Text(Strings.readTheFile),
            ),
          ),
          if (_flow.busy)
            const Padding(padding: EdgeInsets.only(top: 16), child: LinearProgressIndicator(minHeight: 2)),
        ],
      ),
    );
  }

  Widget _preview(BuildContext context, api.ImportJob job) {
    final theme = Theme.of(context);
    final colors = SemanticColors.of(context);
    final issues = _flow.rejected
        ? const <api.ImportIssue>[]
        : [
            // A trade without a time of day is added all the same, so it is not left out.
            for (final issue in job.issues)
              if (issue.kind != api.ImportIssueKindEnum.AMBIGUOUS_TIMESTAMP) issue,
          ];
    final counts = job.counts;
    Widget count(String label, int value) => Padding(
      padding: const EdgeInsets.symmetric(vertical: 4),
      child: Row(
        children: [
          Expanded(child: Text(label)),
          Text('$value', style: theme.textTheme.titleSmall),
        ],
      ),
    );
    final title = _flow.applied
        ? Strings.importFinished
        : (_flow.rejected ? Strings.importRejected : Strings.importCheck);

    final summary = Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Card(
          child: Padding(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(title, style: theme.textTheme.titleMedium),
                Text(Strings.importStatus(job.status), style: theme.textTheme.bodySmall),
                const SizedBox(height: 12),
                if (_flow.applied)
                  Semantics(
                    liveRegion: true,
                    child: Row(
                      children: [
                        Icon(Icons.check_circle_outline, color: colors.positive),
                        const SizedBox(width: 8),
                        Expanded(
                          child: Text(
                            '${Strings.trades(_flow.toAdd)} ${_flow.toAdd == 1 ? 'was' : 'were'} added to the account.',
                          ),
                        ),
                      ],
                    ),
                  ),
                if (_flow.rejected)
                  Text(
                    [?job.issues.firstOrNull?.message, Strings.nothingAdded].join(' '),
                    style: TextStyle(color: theme.colorScheme.error),
                  )
                else ...[
                  count(Strings.rowsInFile, counts.rowsTotal),
                  count(_flow.applied ? Strings.newTradesAdded : Strings.newTrades, counts.rowsNew),
                  count(Strings.corrections, counts.rowsAmended),
                  count(Strings.alreadyImported, counts.rowsDuplicate),
                  count(Strings.notRecognised, counts.rowsUnmapped),
                  count(Strings.notValid, counts.rowsInvalid),
                ],
                if (job.duplicateOf != null && !_flow.applied) ...[
                  const SizedBox(height: 8),
                  const Text(Strings.sameFile),
                ],
                if (counts.rowsKept case final kept? when kept > 0) ...[
                  const SizedBox(height: 8),
                  Text(Strings.rowsKept(kept)),
                ],
                if (_flow.undated > 0 && !_flow.applied) ...[
                  const SizedBox(height: 8),
                  Text(Strings.undatedRows(_flow.undated)),
                ],
                const SizedBox(height: 8),
                Text(Strings.sourceConfidence(job.sourceConfidence), style: theme.textTheme.bodySmall),
              ],
            ),
          ),
        ),
        if (_flow.failure != null) FailureView(failure: _flow.failure!, compact: true),
        const SizedBox(height: 16),
        if (_flow.applied) ...[
          FilledButton(onPressed: () => _leave(openPortfolio: true), child: const Text(Strings.seePortfolio)),
          OutlinedButton(
            onPressed: () => Navigator.of(context).push(
              MaterialPageRoute<void>(
                builder: (_) => TradeCheckupScreen(session: widget.session, accountId: job.accountId),
              ),
            ),
            child: const Text(Strings.checkup),
          ),
          TextButton(onPressed: _flow.startAgain, child: const Text(Strings.importAnother)),
        ] else ...[
          if (!_flow.rejected)
            FilledButton(
              onPressed: _flow.busy || _flow.toAdd == 0 ? null : _flow.confirm,
              child: Text(_flow.toAdd == 0 ? Strings.nothingNew : 'Add ${Strings.trades(_flow.toAdd)}'),
            ),
          if (_flow.columns != null)
            OutlinedButton(
              onPressed: _flow.busy ? null : _flow.chooseColumns,
              child: const Text(Strings.changeColumns),
            ),
          TextButton(
            onPressed: _flow.busy ? null : _flow.startAgain,
            child: Text(_flow.rejected ? Strings.chooseAnotherFile : Strings.cancel),
          ),
        ],
        if (_flow.busy) const LinearProgressIndicator(minHeight: 2),
        if (!_flow.applied && !_flow.rejected) ...[
          if (job.mapping case final mapping? when job.unmappedSymbols.isNotEmpty)
            ImportIsinForm(
              key: ValueKey(job.importId),
              symbols: job.unmappedSymbols,
              busy: _flow.busy,
              onSubmit: (isins) => _send(
                api.ImportMapping(
                  broker: mapping.broker,
                  headerRow: mapping.headerRow,
                  columns: mapping.columns,
                  exchange: mapping.exchange,
                  dateOrder: mapping.dateOrder,
                  timeZone: mapping.timeZone,
                  isins: {...mapping.isins, ...isins},
                ),
              ),
            ),
          if (job.sample.isNotEmpty) ImportSample(rows: job.sample),
        ],
        if (issues.isNotEmpty)
          Padding(
            padding: const EdgeInsets.fromLTRB(4, 24, 4, 8),
            child: Text('${Strings.rowsToCheck} (${issues.length})', style: theme.textTheme.titleSmall),
          ),
      ],
    );
    // A file can leave out hundreds of rows, so they are built as they scroll into view.
    return ListView.builder(
      padding: const EdgeInsets.all(16),
      itemCount: issues.length + 1,
      itemBuilder: (context, index) {
        if (index == 0) return summary;
        final issue = issues[index - 1];
        return ListTile(
          dense: true,
          contentPadding: const EdgeInsets.symmetric(horizontal: 4),
          leading: Text(issue.row > 0 ? 'Row ${issue.row}' : 'File'),
          title: Text(Strings.importIssue(issue.kind)),
          subtitle: Text(issue.message),
        );
      },
    );
  }
}
