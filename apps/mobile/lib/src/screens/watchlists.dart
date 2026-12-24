import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/foreground_timer.dart';
import '../api/loader.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/loader_card.dart';
import 'emergency_stop.dart';
import 'markets.dart';
import 'order_ticket.dart';

Widget _page(SessionController session, String title, Widget body) => Scaffold(
  appBar: AppBar(
    title: Text(title),
    actions: [EmergencyStopAction(session: session)],
    bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
  ),
  body: SafeArea(child: body),
);

Future<T?> _push<T>(BuildContext context, Widget screen) =>
    Navigator.of(context).push(MaterialPageRoute<T>(builder: (_) => screen));

/// The person's own lists of instruments.
class WatchlistsScreen extends StatefulWidget {
  const WatchlistsScreen({super.key, required this.session, required this.onTrade});

  final SessionController session;
  final ValueChanged<api.Instrument> onTrade;

  @override
  State<WatchlistsScreen> createState() => _WatchlistsScreenState();
}

class _WatchlistsScreenState extends State<WatchlistsScreen> {
  late final _lists = Loader(widget.session, widget.session.backend.watchlists);

  @override
  void initState() {
    super.initState();
    _lists.load();
  }

  @override
  void dispose() {
    _lists.dispose();
    super.dispose();
  }

  Future<void> _open(String id) async {
    await _push<void>(context, WatchlistScreen(session: widget.session, watchlistId: id, onTrade: widget.onTrade));
    if (mounted) await _lists.load();
  }

  Future<void> _new() async {
    final made = await _push<api.Watchlist>(context, _NameScreen(session: widget.session));
    if (!mounted) return;
    // Without an answer the list may still have been made, so the lists are read again.
    made == null ? await _lists.load() : await _open(made.watchlistId);
  }

  @override
  Widget build(BuildContext context) => _page(
    widget.session,
    Strings.myLists,
    RefreshIndicator(
      onRefresh: _lists.load,
      child: SingleChildScrollView(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            const Text(Strings.myListsIntro),
            const SizedBox(height: 16),
            FilledButton(onPressed: _new, child: const Text(Strings.newList)),
            LoaderCard<List<api.Watchlist>>(
              title: Strings.myLists,
              loader: _lists,
              builder: (context, lists) => Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  if (lists.isEmpty) const Text(Strings.noLists),
                  for (final list in lists)
                    ListTile(
                      contentPadding: EdgeInsets.zero,
                      title: Text(list.name),
                      subtitle: Text(Strings.instrumentCount(list.instrumentIds.length)),
                      trailing: const Icon(Icons.chevron_right),
                      onTap: () => _open(list.watchlistId),
                    ),
                ],
              ),
            ),
          ],
        ),
      ),
    ),
  );
}

typedef _Priced = ({api.Watchlist list, Map<String, api.Instrument> instruments, Map<String, api.Quote> quotes});

enum _RowAction { up, down, remove }

/// One list with the latest prices, in the person's own order.
class WatchlistScreen extends StatefulWidget {
  const WatchlistScreen({super.key, required this.session, required this.watchlistId, required this.onTrade});

  final SessionController session;
  final String watchlistId;
  final ValueChanged<api.Instrument> onTrade;

  @override
  State<WatchlistScreen> createState() => _WatchlistScreenState();
}

class _WatchlistScreenState extends State<WatchlistScreen> {
  late final _list = Loader(widget.session, _read);
  late final _change = Submission(widget.session);
  late final ForegroundTimer _timer;
  bool _adding = false;

  @override
  void initState() {
    super.initState();
    _list.load();
    _timer = ForegroundTimer(const Duration(seconds: 30), _list.load);
  }

  @override
  void dispose() {
    _timer.dispose();
    _change.dispose();
    _list.dispose();
    super.dispose();
  }

  Future<_Priced> _read() async {
    final backend = widget.session.backend;
    final list = await backend.watchlist(widget.watchlistId);
    final ids = list.instrumentIds;
    final instruments = <String, api.Instrument>{};
    for (var at = 0; at < ids.length; at += 10) {
      final some = await Future.wait(ids.skip(at).take(10).map(backend.knownInstrument));
      instruments.addAll({for (final i in some) i.instrumentId: i});
    }
    final quotes = <String, api.Quote>{};
    for (var at = 0; at < ids.length; at += 100) {
      final some = (await backend.quotes(ids.skip(at).take(100).toList())).items;
      quotes.addAll({for (final q in some) q.instrumentId: q});
    }
    return (list: list, instruments: instruments, quotes: quotes);
  }

  /// Sends the whole list with the version it was read at. If it changed elsewhere meanwhile
  /// the server refuses, and the newer list is read and shown.
  Future<void> _replace(api.Watchlist list, List<String> ids) async {
    await _change.send((
      list.version,
      ids.join(' '),
    ), (key) => widget.session.backend.replaceWatchlist(list, name: list.name, instrumentIds: ids, key: key));
    if (!mounted) return;
    setState(() => _adding = false);
    await _list.load();
  }

  void _act(api.Watchlist list, String id, _RowAction action) {
    final ids = [...list.instrumentIds];
    final at = ids.indexOf(id);
    ids.removeAt(at);
    switch (action) {
      case _RowAction.up:
        ids.insert(at - 1, id);
      case _RowAction.down:
        ids.insert(at + 1, id);
      case _RowAction.remove:
    }
    _replace(list, ids);
  }

  Future<void> _rename(api.Watchlist list) async {
    await _push<api.Watchlist>(context, _NameScreen(session: widget.session, list: list));
    if (mounted) await _list.load();
  }

  Future<void> _delete(api.Watchlist list) async {
    final deleted = await _push<bool>(context, _DeleteScreen(session: widget.session, list: list));
    if (mounted && (deleted ?? false)) Navigator.of(context).pop();
  }

  @override
  Widget build(BuildContext context) => _page(
    widget.session,
    Strings.list,
    RefreshIndicator(
      onRefresh: _list.load,
      child: SingleChildScrollView(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.all(16),
        child: ListenableBuilder(
          listenable: Listenable.merge([_list, _change]),
          builder: (context, _) {
            final shown = _list.value?.$1;
            return Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (_list.failure != null) FailureView(failure: _list.failure!, onRetry: _list.load, compact: true),
                if (_change.failure != null) FailureView(failure: _change.failure!, compact: true),
                if (_list.loading && shown == null || _change.busy) const LinearProgressIndicator(minHeight: 2),
                if (shown != null) ..._content(context, shown),
              ],
            );
          },
        ),
      ),
    ),
  );

  List<Widget> _content(BuildContext context, _Priced shown) {
    final list = shown.list;
    final ids = list.instrumentIds;
    final busy = _change.busy;
    return [
      Text(list.name, style: Theme.of(context).textTheme.titleLarge),
      Text('${Strings.asOf} ${Strings.moment(_list.readAt!)}', style: Theme.of(context).textTheme.bodySmall),
      const SizedBox(height: 8),
      if (ids.isEmpty) const Text(Strings.emptyList),
      for (final notice in {
        for (final id in ids) ...[?shown.instruments[id]?.sharingNotice, ?shown.quotes[id]?.sharingNotice],
      })
        SharingNotice(notice),
      for (final (index, id) in ids.indexed)
        if (shown.instruments[id] case final instrument?)
          Row(
            children: [
              Expanded(
                child: Padding(
                  padding: const EdgeInsets.symmetric(vertical: 4),
                  child: InstrumentCard(
                    instrument: instrument,
                    quote: shown.quotes[id],
                    onTap: () => _push<void>(
                      context,
                      InstrumentScreen(session: widget.session, instrument: instrument, onTrade: widget.onTrade),
                    ),
                  ),
                ),
              ),
              PopupMenuButton<_RowAction>(
                enabled: !busy,
                tooltip: Strings.changeInList(instrument.symbol),
                onSelected: (action) => _act(list, id, action),
                itemBuilder: (_) => [
                  if (index > 0) const PopupMenuItem(value: _RowAction.up, child: Text(Strings.moveUp)),
                  if (index < ids.length - 1)
                    const PopupMenuItem(value: _RowAction.down, child: Text(Strings.moveDown)),
                  const PopupMenuItem(value: _RowAction.remove, child: Text(Strings.removeFromList)),
                ],
              ),
            ],
          ),
      const SizedBox(height: 8),
      if (_adding)
        InstrumentSearch(
          session: widget.session,
          onPick: (id) => ids.contains(id) ? setState(() => _adding = false) : _replace(list, [...ids, id]),
        )
      else
        FilledButton(
          onPressed: busy ? null : () => setState(() => _adding = true),
          child: const Text(Strings.addInstrument),
        ),
      Wrap(
        children: [
          TextButton(onPressed: busy ? null : () => _rename(list), child: const Text(Strings.rename)),
          TextButton(onPressed: busy ? null : () => _delete(list), child: const Text(Strings.deleteList)),
        ],
      ),
    ];
  }
}

/// Names a new list, which may start with one instrument, or renames one.
class _NameScreen extends StatefulWidget {
  const _NameScreen({required this.session, this.list, this.first});

  final SessionController session;
  final api.Watchlist? list;
  final String? first;

  @override
  State<_NameScreen> createState() => _NameScreenState();
}

class _NameScreenState extends State<_NameScreen> {
  late final _name = TextEditingController(text: widget.list?.name);
  late final _submission = Submission(widget.session);

  @override
  void dispose() {
    _name.dispose();
    _submission.dispose();
    super.dispose();
  }

  Future<void> _save() async {
    final backend = widget.session.backend;
    final name = _name.text.trim();
    final list = widget.list;
    final saved = await _submission.send(
      name,
      (key) => list == null
          ? backend.createWatchlist(name, [?widget.first], key: key)
          : backend.replaceWatchlist(list, name: name, instrumentIds: list.instrumentIds, key: key),
    );
    if (mounted && saved != null) Navigator.of(context).pop(saved);
  }

  @override
  Widget build(BuildContext context) => _page(
    widget.session,
    widget.list == null ? Strings.newList : Strings.rename,
    ListenableBuilder(
      listenable: Listenable.merge([_submission, _name]),
      builder: (context, _) => SingleChildScrollView(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            TextField(
              controller: _name,
              enabled: !_submission.busy,
              autofocus: true,
              maxLength: 60,
              decoration: const InputDecoration(labelText: Strings.name, border: OutlineInputBorder()),
            ),
            if (_submission.failure != null) FailureView(failure: _submission.failure!, compact: true),
            const SizedBox(height: 16),
            FilledButton(
              onPressed: _submission.busy || _name.text.trim().isEmpty ? null : _save,
              child: const Text(Strings.save),
            ),
            if (_submission.busy) const LinearProgressIndicator(minHeight: 2),
          ],
        ),
      ),
    ),
  );
}

class _DeleteScreen extends StatefulWidget {
  const _DeleteScreen({required this.session, required this.list});

  final SessionController session;
  final api.Watchlist list;

  @override
  State<_DeleteScreen> createState() => _DeleteScreenState();
}

class _DeleteScreenState extends State<_DeleteScreen> {
  late final _submission = Submission(widget.session);

  @override
  void dispose() {
    _submission.dispose();
    super.dispose();
  }

  Future<void> _delete() async {
    final id = widget.list.watchlistId;
    final done = await _submission.send(id, (key) => widget.session.backend.deleteWatchlist(id, key: key));
    if (mounted && done != null) Navigator.of(context).pop(true);
  }

  @override
  Widget build(BuildContext context) => _page(
    widget.session,
    Strings.deleteList,
    ListenableBuilder(
      listenable: _submission,
      builder: (context, _) => SingleChildScrollView(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(Strings.deleteListDetail(widget.list.name)),
            if (_submission.failure != null) FailureView(failure: _submission.failure!, compact: true),
            const SizedBox(height: 16),
            FilledButton(
              style: dangerButton(context),
              onPressed: _submission.busy ? null : _delete,
              child: const Text(Strings.deleteList),
            ),
            if (_submission.busy) const LinearProgressIndicator(minHeight: 2),
            TextButton(
              onPressed: _submission.busy ? null : () => Navigator.of(context).pop(),
              child: const Text(Strings.keepIt),
            ),
          ],
        ),
      ),
    ),
  );
}

/// Which of the person's lists hold one instrument. A tap adds or removes it.
class AddToListScreen extends StatefulWidget {
  const AddToListScreen({super.key, required this.session, required this.instrument});

  final SessionController session;
  final api.Instrument instrument;

  @override
  State<AddToListScreen> createState() => _AddToListScreenState();
}

class _AddToListScreenState extends State<AddToListScreen> {
  late final _lists = Loader(widget.session, widget.session.backend.watchlists);
  late final _change = Submission(widget.session);

  String get _id => widget.instrument.instrumentId;

  @override
  void initState() {
    super.initState();
    _lists.load();
  }

  @override
  void dispose() {
    _change.dispose();
    _lists.dispose();
    super.dispose();
  }

  Future<void> _toggle(api.Watchlist list) async {
    final ids = list.instrumentIds.contains(_id)
        ? [
            for (final id in list.instrumentIds)
              if (id != _id) id,
          ]
        : [...list.instrumentIds, _id];
    await _change.send((
      list.watchlistId,
      list.version,
      ids.join(' '),
    ), (key) => widget.session.backend.replaceWatchlist(list, name: list.name, instrumentIds: ids, key: key));
    if (mounted) await _lists.load();
  }

  Future<void> _new() async {
    await _push<api.Watchlist>(context, _NameScreen(session: widget.session, first: _id));
    if (mounted) await _lists.load();
  }

  @override
  Widget build(BuildContext context) => _page(
    widget.session,
    Strings.addToList,
    SingleChildScrollView(
      padding: const EdgeInsets.all(16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(widget.instrument.symbol, style: Theme.of(context).textTheme.titleLarge),
          ListenableBuilder(
            listenable: _change,
            builder: (context, _) => Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                if (_change.failure != null) FailureView(failure: _change.failure!, compact: true),
                LoaderCard<List<api.Watchlist>>(
                  title: Strings.myLists,
                  loader: _lists,
                  builder: (context, lists) => Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      if (lists.isEmpty) const Text(Strings.noLists),
                      for (final list in lists)
                        CheckboxListTile(
                          contentPadding: EdgeInsets.zero,
                          title: Text(list.name),
                          subtitle: Text(Strings.instrumentCount(list.instrumentIds.length)),
                          value: list.instrumentIds.contains(_id),
                          onChanged: _change.busy ? null : (_) => _toggle(list),
                        ),
                    ],
                  ),
                ),
              ],
            ),
          ),
          const SizedBox(height: 16),
          OutlinedButton(onPressed: _new, child: const Text(Strings.newList)),
        ],
      ),
    ),
  );
}
