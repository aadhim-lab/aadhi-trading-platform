import 'package:aadhi_contracts/api.dart' as api;
import 'package:flutter/foundation.dart';

import '../api/backend.dart';
import '../session/session_controller.dart';
import 'tradebook_picker.dart';

/// The short form an account keeps of a broker's name, or null when the name gives none.
String? brokerCode(String name) {
  final code = name.toLowerCase().replaceAll(RegExp('[^a-z0-9]+'), '_').replaceFirst(RegExp('^[0-9_]+'), '');
  final cut = code.substring(0, code.length.clamp(0, 32)).replaceFirst(RegExp(r'_+$'), '');
  return cut.length > 1 ? cut : null;
}

/// Importing a trade file: choose an account and a file, see what the server read, confirm.
///
/// The server parses, matches and counts. The phone only sends the file and shows the answer.
class ImportFlow extends ChangeNotifier {
  ImportFlow({required this.session, required this.picker});

  final SessionController session;
  final TradebookPicker picker;

  List<api.Account> _accounts = const [];
  String? _accountId;
  PickedTradebook? _file;
  FileProblem? _fileProblem;
  bool _anyBroker = false;
  api.ImportFileColumns? _columns;
  bool _choosing = false;
  api.ImportJob? _job;
  ApiFailure? _failure;
  bool _loading = true;
  bool _busy = false;
  bool _disposed = false;

  /// One key per thing being attempted, kept until it succeeds, so pressing the button again
  /// after a lost answer cannot open a second account or import the file twice.
  final Map<Object, String> _keys = {};

  /// Accounts that imported history can go to.
  List<api.Account> get accounts => _accounts;

  /// Null means "open a new imported account".
  String? get accountId => _accountId;
  PickedTradebook? get file => _file;
  FileProblem? get fileProblem => _fileProblem;

  /// The file is of a broker other than Zerodha, so a person says which column is which.
  bool get anyBroker => _anyBroker;

  /// The columns of the file, once it was read for them.
  api.ImportFileColumns? get columns => _columns;

  /// The choice of columns is on the screen.
  bool get choosing => _choosing;
  api.ImportJob? get job => _job;

  /// Trades that count although their time of day is not in the file.
  int get undated => _job?.issues.where((i) => i.kind == api.ImportIssueKindEnum.AMBIGUOUS_TIMESTAMP).length ?? 0;
  ApiFailure? get failure => _failure;
  bool get loading => _loading;
  bool get busy => _busy;

  int get toAdd => _job == null ? 0 : _job!.counts.rowsNew + _job!.counts.rowsAmended;
  bool get applied => _job?.status == api.ImportStatus.APPLIED;
  bool get rejected => _job?.status == api.ImportStatus.REJECTED;

  Backend get _backend => session.backend;

  Future<void> loadAccounts() async {
    _loading = true;
    await _run(() async {
      final all = await _backend.allAccounts();
      _accounts = [
        for (final a in all)
          if (a.kind == api.AccountKind.IMPORTED && a.status == api.AccountStatusEnum.ACTIVE) a,
      ];
      _accountId = _accounts.firstOrNull?.accountId;
      _loading = false;
    });
  }

  void chooseAccount(String? accountId) {
    _accountId = accountId;
    _notify();
  }

  void chooseBroker({required bool any}) {
    _anyBroker = any;
    _failure = null;
    _notify();
  }

  /// Reads the headings of the file, so that a person can say what each column holds.
  Future<void> readColumns() => _run(() async {
    final file = _file;
    final source = file?.anyBrokerSource;
    if (file == null || source == null || _fileProblem != null) return;
    _columns = await _backend.readImportColumns(source: source, fileName: file.name, bytes: file.bytes);
    _choosing = true;
  });

  /// Back from the answer to the choice of columns, which keeps what was chosen.
  void chooseColumns() {
    _choosing = true;
    _failure = null;
    _notify();
  }

  Future<void> chooseFile() async {
    try {
      final picked = await picker.pick();
      if (picked == null) return; // changed their mind: keep what was chosen before
      _file = picked;
      _fileProblem = PickedTradebook.problemWith(name: picked.name, size: picked.bytes.length);
    } on PickFailure catch (failure) {
      _file = null;
      _fileProblem = failure.problem;
    }
    _failure = null;
    _notify();
  }

  /// Sends the file to be read. Opens the new account first when one was asked for.
  Future<void> upload({required String newAccountName, api.ImportMapping? mapping}) => _run(() async {
    final file = _file;
    final source = mapping == null ? file?.source : file?.anyBrokerSource;
    if (file == null || source == null || _fileProblem != null) return;
    var target = _accountId;
    if (target == null) {
      final name = newAccountName.trim();
      final broker = mapping == null ? 'zerodha' : brokerCode(mapping.broker);
      final account = await _backend.createImportedAccount(
        name: name,
        broker: broker,
        key: _keyFor(('account', name, broker)),
      );
      // Remember it at once: if the upload fails, trying again must not open another.
      _accounts = [account, ..._accounts];
      _accountId = target = account.accountId;
    }
    final accountId = target;
    // A new account is refused by the import service until the token lists it; forAccount
    // renews the token and repeats the call.
    _job = await session.forAccount(
      () => _backend.createImport(
        accountId: accountId,
        source: source,
        fileName: file.name,
        bytes: file.bytes,
        key: _keyFor((accountId, file, mapping)),
        mapping: mapping,
      ),
    );
    _choosing = false;
  });

  Future<void> confirm() => _run(() async {
    final job = _job;
    if (job == null || applied || rejected || toAdd == 0) return;
    _job = await session.forAccount(
      () => _backend.confirmImport(importId: job.importId, key: _keyFor(('confirm', job.importId))),
    );
  });

  void startAgain() {
    _job = null;
    _columns = null;
    _choosing = false;
    _file = null;
    _fileProblem = null;
    _failure = null;
    _notify();
  }

  String _keyFor(Object intent) => _keys.putIfAbsent(intent, Backend.newIdempotencyKey);

  Future<void> _run(Future<void> Function() action) async {
    if (_busy) return;
    _busy = true;
    _failure = null;
    _notify();
    try {
      await action();
    } on ApiFailure catch (failure) {
      _failure = failure;
      session.reportFailure(failure);
    } finally {
      _busy = false;
      _loading = false;
      _notify();
    }
  }

  void _notify() {
    if (!_disposed) notifyListeners();
  }

  @override
  void dispose() {
    _disposed = true;
    super.dispose();
  }
}
