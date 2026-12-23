import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/loader_card.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';

/// The workspace's record of changes, newest first, and a check that nobody altered it.
class AuditSection extends StatefulWidget {
  const AuditSection({super.key, required this.session});

  final SessionController session;

  @override
  State<AuditSection> createState() => _AuditSectionState();
}

class _AuditSectionState extends State<AuditSection> {
  static const _page = 50;

  final _filter = TextEditingController();
  String? _action;
  int _limit = _page;
  late final _events = Loader(widget.session, () => widget.session.backend.auditEvents(action: _action, limit: _limit));
  late final _integrity = Loader(widget.session, widget.session.backend.auditIntegrity);

  @override
  void initState() {
    super.initState();
    _events.load();
  }

  @override
  void dispose() {
    _filter.dispose();
    _events.dispose();
    _integrity.dispose();
    super.dispose();
  }

  void _apply() {
    final typed = _filter.text.trim();
    _action = typed.isEmpty ? null : typed;
    _limit = _page;
    _events.load();
  }

  @override
  Widget build(BuildContext context) => RefreshIndicator(
    onRefresh: _events.load,
    child: SingleChildScrollView(
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          const Text(Strings.auditIntro),
          const SizedBox(height: 8),
          ListenableBuilder(listenable: _integrity, builder: (context, _) => _check()),
          LoaderCard<api.AuditEventPage>(title: Strings.auditRecords, loader: _events, builder: _list),
        ],
      ),
    ),
  );

  Widget _check() {
    // An earlier answer is not shown next to a failed or running check, which could hide it.
    final result = _integrity.loading || _integrity.failure != null ? null : _integrity.value?.$1;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        OutlinedButton(
          onPressed: _integrity.loading ? null : _integrity.load,
          child: const Text(Strings.checkIntegrity),
        ),
        if (_integrity.loading) const LinearProgressIndicator(minHeight: 2),
        if (_integrity.failure != null) FailureView(failure: _integrity.failure!, compact: true),
        if (result != null)
          Semantics(
            liveRegion: true,
            child: result.intact
                ? Text(Strings.auditIntact(result.recordsChecked))
                : WarningNote(Strings.auditBroken(result.firstBrokenAuditId, result.recordsChecked)),
          ),
      ],
    );
  }

  Widget _list(BuildContext context, api.AuditEventPage page) {
    final small = Theme.of(context).textTheme.bodySmall;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Row(
          children: [
            Expanded(
              child: TextField(
                controller: _filter,
                autocorrect: false,
                textInputAction: TextInputAction.search,
                onSubmitted: (_) => _apply(),
                decoration: const InputDecoration(
                  labelText: Strings.filterByAction,
                  hintText: 'risk.halt.created',
                  border: OutlineInputBorder(),
                  isDense: true,
                ),
              ),
            ),
            TextButton(onPressed: _apply, child: const Text(Strings.apply)),
          ],
        ),
        const SizedBox(height: 8),
        if (page.items.isEmpty) Text(_action == null ? Strings.noRecords : Strings.noRecordsHere),
        for (final event in page.items)
          Padding(
            padding: const EdgeInsets.symmetric(vertical: 8),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(event.action, style: const TextStyle(fontWeight: FontWeight.w600)),
                Text(Strings.moment(event.occurredAt)),
                Text(Strings.actor(event.actorType, event.actorId), style: small),
                Text(Strings.auditTarget(event.resourceType, event.resourceId), style: small),
                Text(Strings.recordHash(event.recordHash), style: small),
              ],
            ),
          ),
        if (page.nextCursor != null && _limit < 500)
          TextButton(
            onPressed: _events.loading
                ? null
                : () {
                    _limit += _page;
                    _events.load();
                  },
            child: const Text(Strings.loadMore),
          ),
      ],
    );
  }
}
