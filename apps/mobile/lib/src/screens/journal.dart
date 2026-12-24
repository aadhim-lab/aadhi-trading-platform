import 'package:aadhi_contracts/api.dart' as api;
import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/loader_card.dart';
import '../widgets/order_parts.dart';
import 'emergency_stop.dart';
import 'orders.dart';

/// What people wrote about an account, or about one of its orders when [order] is given.
///
/// Everyone who can see the account reads the notes. Only the author changes or removes one.
class NotesCard extends StatefulWidget {
  const NotesCard({super.key, required this.session, required this.accountId, this.order, this.refresh = 0});

  final SessionController session;
  final String accountId;
  final api.Order? order;

  /// The notes are read again when this changes.
  final int refresh;

  @override
  State<NotesCard> createState() => _NotesCardState();
}

class _NotesCardState extends State<NotesCard> {
  static const _step = 20;

  late final _notes = Loader(
    widget.session,
    () => widget.session.forAccount(
      () => widget.session.backend.journalNotes(
        widget.accountId,
        orderId: widget.order?.orderId,
        tag: _tag,
        limit: _limit,
      ),
    ),
  );
  late final _removal = Submission(widget.session);
  String? _tag;
  int _limit = _step;

  @override
  void initState() {
    super.initState();
    _notes.load();
  }

  @override
  void didUpdateWidget(NotesCard oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (widget.refresh != oldWidget.refresh) _notes.load();
  }

  @override
  void dispose() {
    _notes.dispose();
    _removal.dispose();
    super.dispose();
  }

  Future<void> _write([api.JournalNote? note]) async {
    await Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) =>
            NoteFormScreen(session: widget.session, accountId: widget.accountId, order: widget.order, note: note),
      ),
    );
    // Also without a saved note: a lost answer or someone else's change shows here.
    if (mounted) await _notes.load();
  }

  Future<void> _remove(api.JournalNote note) async {
    final sure = await showDialog<bool>(
      context: context,
      // Inside the workspace's navigator, so the app lock covers it too.
      useRootNavigator: false,
      builder: (context) => AlertDialog(
        title: const Text(Strings.removeNote),
        content: Text(note.text, maxLines: 6, overflow: TextOverflow.ellipsis),
        actions: [
          TextButton(onPressed: () => Navigator.of(context).pop(false), child: const Text(Strings.keep)),
          TextButton(onPressed: () => Navigator.of(context).pop(true), child: const Text(Strings.remove)),
        ],
      ),
    );
    if (sure != true || !mounted) return;
    await _removal.send((note.noteId, note.version), (key) => widget.session.backend.removeJournalNote(note, key: key));
    if (mounted) await _notes.load();
  }

  void _show(String? tag) {
    setState(() {
      _tag = tag;
      _limit = _step;
    });
    _notes.load();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _removal,
    builder: (context, _) => LoaderCard<api.JournalNotePage>(
      title: Strings.notes,
      loader: _notes,
      builder: (context, page) => Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (_tag case final tag?)
            Row(
              children: [
                Expanded(child: Text(Strings.notesTagged(tag))),
                TextButton(onPressed: () => _show(null), child: const Text(Strings.allNotes)),
              ],
            ),
          if (page.items.isEmpty)
            Text(widget.order != null ? Strings.noNotesOnOrder : Strings.noNotes)
          else
            for (final note in page.items) _row(context, note),
          if (_removal.failure != null) FailureView(failure: _removal.failure!, compact: true),
          if (page.nextCursor != null)
            TextButton(
              onPressed: _notes.loading
                  ? null
                  : () {
                      _limit += _step;
                      _notes.load();
                    },
              child: const Text(Strings.loadMore),
            ),
          Align(
            alignment: AlignmentDirectional.centerStart,
            child: OutlinedButton(onPressed: _write, child: const Text(Strings.writeNote)),
          ),
        ],
      ),
    ),
  );

  Widget _row(BuildContext context, api.JournalNote note) {
    final small = Theme.of(context).textTheme.bodySmall;
    final mine = note.authorId == widget.session.me?.user.userId;
    final orderId = note.orderId;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 8),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          SelectableText(note.text),
          const SizedBox(height: 4),
          Text(
            [
              Strings.moment(note.createdAt),
              if (note.version > 1) Strings.noteChanged,
              if (!mine) Strings.bySomeoneElse,
            ].join(', '),
            style: small,
          ),
          Wrap(
            spacing: 8,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              if (widget.order == null)
                if (note.instrumentId case final id?)
                  InstrumentBuilder(
                    backend: widget.session.backend,
                    id: id,
                    builder: (context, instrument) => Text(instrument?.symbol ?? id, style: small),
                  ),
              for (final tag in note.tags)
                if (widget.order == null)
                  ActionChip(label: Text('#$tag'), tooltip: Strings.notesTagged(tag), onPressed: () => _show(tag))
                else
                  Text('#$tag', style: small),
              if (note.simulated) const SimulatedBadge(),
            ],
          ),
          Wrap(
            spacing: 8,
            children: [
              if (widget.order == null && orderId != null)
                TextButton(
                  onPressed: () => Navigator.of(context).push(
                    MaterialPageRoute<void>(
                      builder: (_) => OrderScreen(session: widget.session, orderId: orderId),
                    ),
                  ),
                  child: const Text(Strings.seeOrder),
                ),
              if (mine) ...[
                TextButton(onPressed: () => _write(note), child: const Text(Strings.change)),
                TextButton(onPressed: _removal.busy ? null : () => _remove(note), child: const Text(Strings.remove)),
              ],
            ],
          ),
        ],
      ),
    );
  }
}

/// Writes a new note, or changes the person's own [note].
class NoteFormScreen extends StatefulWidget {
  const NoteFormScreen({super.key, required this.session, required this.accountId, this.order, this.note});

  final SessionController session;
  final String accountId;
  final api.Order? order;
  final api.JournalNote? note;

  static const maxText = 2000;
  static const maxTags = 10;
  static final _tag = RegExp(r'^[a-z0-9][a-z0-9_-]{0,23}$');

  /// "Breakout, late entry" as the tags "breakout" and "late-entry", each once.
  static List<String> readTags(String typed) => {
    for (final part in typed.split(','))
      if (part.trim().isNotEmpty) part.trim().toLowerCase().replaceAll(RegExp(r'\s+'), '-'),
  }.toList();

  static String? tagProblem(List<String> tags) {
    if (tags.length > maxTags) return Strings.tooManyTags;
    final wrong = tags.where((tag) => !_tag.hasMatch(tag)).firstOrNull;
    return wrong == null ? null : Strings.notATag(wrong);
  }

  @override
  State<NoteFormScreen> createState() => _NoteFormScreenState();
}

class _NoteFormScreenState extends State<NoteFormScreen> {
  late final _text = TextEditingController(text: widget.note?.text);
  late final _tags = TextEditingController(text: widget.note?.tags.join(', '));
  late final _submission = Submission(widget.session);

  @override
  void dispose() {
    _text.dispose();
    _tags.dispose();
    _submission.dispose();
    super.dispose();
  }

  Future<void> _save() async {
    final text = _text.text.trim();
    final tags = NoteFormScreen.readTags(_tags.text);
    final note = widget.note;
    final backend = widget.session.backend;
    final saved = await _submission.send(
      (text, tags.join(',')),
      (key) => note == null
          ? backend.writeJournalNote(
              api.JournalNoteDraft(
                accountId: widget.accountId,
                orderId: widget.order?.orderId,
                instrumentId: widget.order?.intent.instrumentId,
                text: text,
                tags: tags,
              ),
              key: key,
            )
          : backend.changeJournalNote(note, text: text, tags: tags, key: key),
    );
    if (mounted && saved != null) Navigator.of(context).pop();
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: Text(widget.note == null ? Strings.writeNote : Strings.changeNote),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: ListenableBuilder(
        listenable: Listenable.merge([_submission, _text, _tags]),
        builder: (context, _) {
          final busy = _submission.busy;
          final problem = NoteFormScreen.tagProblem(NoteFormScreen.readTags(_tags.text));
          return SingleChildScrollView(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                const Text(Strings.noteReaders),
                const SizedBox(height: 16),
                TextField(
                  controller: _text,
                  enabled: !busy,
                  minLines: 4,
                  maxLines: 12,
                  maxLength: NoteFormScreen.maxText,
                  maxLengthEnforcement: MaxLengthEnforcement.enforced,
                  decoration: const InputDecoration(labelText: Strings.note, border: OutlineInputBorder()),
                ),
                const SizedBox(height: 16),
                TextField(
                  controller: _tags,
                  enabled: !busy,
                  autocorrect: false,
                  decoration: InputDecoration(
                    labelText: Strings.tags,
                    helperText: Strings.tagsHelp,
                    helperMaxLines: 2,
                    errorText: problem,
                    errorMaxLines: 3,
                    border: const OutlineInputBorder(),
                  ),
                ),
                if (_submission.failure case final failure?) ...[
                  FailureView(failure: failure, compact: true),
                  // It may be this person's own change, saved although its answer was lost.
                  if (failure.isOutdated) const WarningNote(Strings.noteChangedSince),
                ],
                const SizedBox(height: 16),
                FilledButton(
                  onPressed: busy || problem != null || _text.text.trim().isEmpty ? null : _save,
                  child: const Text(Strings.save),
                ),
                if (busy) const LinearProgressIndicator(minHeight: 2),
              ],
            ),
          );
        },
      ),
    ),
  );
}
