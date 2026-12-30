import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import 'failure_view.dart';

/// Reads the accounts, lets the person choose one, and builds what belongs to it. Another
/// account gets its own widget state, so nothing of one is ever shown under another's name.
class AccountChooser extends StatefulWidget {
  const AccountChooser({super.key, required this.session, required this.builder, this.whenNone});

  final SessionController session;
  final Widget Function(BuildContext context, api.Account account) builder;

  /// What to do when there is no account yet. [load] reads them again.
  final Widget Function(Future<void> Function() load)? whenNone;

  @override
  State<AccountChooser> createState() => _AccountChooserState();
}

class _AccountChooserState extends State<AccountChooser> {
  late final _accounts = Loader(widget.session, widget.session.backend.allAccounts);
  String? _chosen;

  @override
  void initState() {
    super.initState();
    _accounts.load();
  }

  @override
  void dispose() {
    _accounts.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _accounts,
    builder: (context, _) {
      final accounts = _accounts.value?.$1;
      if (accounts == null) {
        return _accounts.failure == null
            ? const Center(child: CircularProgressIndicator())
            : Center(
                child: FailureView(failure: _accounts.failure!, onRetry: _accounts.load),
              );
      }
      if (accounts.isEmpty) {
        return Center(
          child: Padding(
            padding: const EdgeInsets.all(24),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                const Text(Strings.noAccounts, textAlign: TextAlign.center),
                if (widget.whenNone case final whenNone?) ...[const SizedBox(height: 16), whenNone(_accounts.load)],
              ],
            ),
          ),
        );
      }
      final account = accounts.where((a) => a.accountId == _chosen).firstOrNull ?? accounts.first;
      return Column(
        children: [
          if (accounts.length > 1)
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 16, 16, 0),
              child: DropdownButtonFormField<String>(
                initialValue: account.accountId,
                isExpanded: true,
                decoration: const InputDecoration(
                  labelText: Strings.account,
                  border: OutlineInputBorder(),
                  isDense: true,
                ),
                items: [for (final a in accounts) DropdownMenuItem(value: a.accountId, child: Text(a.name))],
                onChanged: (id) => setState(() => _chosen = id),
              ),
            ),
          Expanded(
            child: KeyedSubtree(key: ValueKey(account.accountId), child: widget.builder(context, account)),
          ),
        ],
      );
    },
  );
}
