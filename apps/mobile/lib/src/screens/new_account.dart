import 'package:aadhi_contracts/api.dart' as api;
import 'package:aadhi_sdk/aadhi_sdk.dart' show currencyExponent, currencyExponents;
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../orders/order_flow.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import 'emergency_stop.dart';

/// Returns the new account, or null when the person changed their mind.
Future<api.Account?> openNewPaperAccount(BuildContext context, SessionController session) =>
    Navigator.of(context).push(MaterialPageRoute<api.Account>(builder: (_) => NewPaperAccountScreen(session: session)));

/// Opens an account on the simulated venue, with simulated money.
class NewPaperAccountScreen extends StatefulWidget {
  const NewPaperAccountScreen({super.key, required this.session});

  final SessionController session;

  @override
  State<NewPaperAccountScreen> createState() => _NewPaperAccountScreenState();
}

class _NewPaperAccountScreenState extends State<NewPaperAccountScreen> {
  static final _currencies = currencyExponents.keys.toList()..sort();

  late final _submission = Submission(widget.session);
  final _name = TextEditingController();
  final _cash = TextEditingController(text: '1000000');
  String _currency = 'INR';

  @override
  void dispose() {
    _submission.dispose();
    _name.dispose();
    _cash.dispose();
    super.dispose();
  }

  String? get _cashProblem {
    final text = TypedNumber.clean(_cash.text);
    if (text.isEmpty) return null;
    if (!TypedNumber.isPositive(text)) return Strings.positiveNumber;
    final places = currencyExponent(_currency);
    final typed = text.contains('.') ? text.split('.').last.length : 0;
    return typed > places ? Strings.decimalPlaces(_currency, places) : null;
  }

  Future<void> _create() async {
    final name = _name.text.trim();
    final cash = api.Money(amount: TypedNumber.clean(_cash.text), currency: _currency);
    final account = await _submission.send((
      name,
      cash.amount,
      cash.currency,
    ), (key) => widget.session.backend.createPaperAccount(name: name, startingCash: cash, key: key));
    if (mounted && account != null) Navigator.of(context).pop(account);
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.newPaperAccount),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: ListenableBuilder(
        listenable: Listenable.merge([_submission, _name, _cash]),
        builder: (context, _) {
          final busy = _submission.busy;
          final ready =
              _name.text.trim().isNotEmpty && TypedNumber.clean(_cash.text).isNotEmpty && _cashProblem == null;
          return SingleChildScrollView(
            padding: const EdgeInsets.all(16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                TextField(
                  controller: _name,
                  enabled: !busy,
                  maxLength: 80,
                  decoration: const InputDecoration(labelText: Strings.name, border: OutlineInputBorder()),
                ),
                const SizedBox(height: 8),
                DropdownButtonFormField<String>(
                  initialValue: _currency,
                  isExpanded: true,
                  decoration: const InputDecoration(labelText: Strings.currency, border: OutlineInputBorder()),
                  items: [for (final code in _currencies) DropdownMenuItem(value: code, child: Text(code))],
                  onChanged: busy ? null : (code) => setState(() => _currency = code ?? _currency),
                ),
                const SizedBox(height: 16),
                TextField(
                  controller: _cash,
                  enabled: !busy,
                  keyboardType: const TextInputType.numberWithOptions(decimal: true),
                  decoration: InputDecoration(
                    labelText: Strings.startingCash,
                    helperText: Strings.startingCashDetail,
                    helperMaxLines: 2,
                    errorText: _cashProblem,
                    border: const OutlineInputBorder(),
                  ),
                ),
                const SizedBox(height: 16),
                const Text(Strings.limitsNext),
                if (_submission.failure != null) FailureView(failure: _submission.failure!, compact: true),
                const SizedBox(height: 16),
                FilledButton(onPressed: busy || !ready ? null : _create, child: const Text(Strings.createAccount)),
                if (busy) const LinearProgressIndicator(minHeight: 2),
              ],
            ),
          );
        },
      ),
    ),
  );
}
