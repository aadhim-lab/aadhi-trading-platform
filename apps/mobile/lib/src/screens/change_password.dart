import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import '../api/backend.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/form_parts.dart';
import '../widgets/new_password_fields.dart';
import 'emergency_stop.dart';

/// Changes the password after a fresh authenticator code. Every other session is signed out.
class ChangePasswordScreen extends StatefulWidget {
  const ChangePasswordScreen({super.key, required this.session});

  final SessionController session;

  @override
  State<ChangePasswordScreen> createState() => _ChangePasswordScreenState();
}

class _ChangePasswordScreenState extends State<ChangePasswordScreen> {
  final _current = TextEditingController();
  final _password = TextEditingController();
  final _again = TextEditingController();
  final _code = TextEditingController();
  ApiFailure? _failure;
  bool _busy = false;
  bool _changed = false;

  /// A code works once, so it is not asked for again while the server still accepts it.
  bool _confirmed = false;

  @override
  void dispose() {
    for (final field in [_current, _password, _again, _code]) {
      field.dispose();
    }
    super.dispose();
  }

  Future<void> _change() async {
    setState(() {
      _busy = true;
      _failure = null;
    });
    ApiFailure? failure;
    try {
      if (!_confirmed) {
        final code = _code.text;
        _code.clear();
        await widget.session.backend.stepUp(code);
        _confirmed = true;
      }
      await widget.session.backend.changePassword(current: _current.text, next: _password.text);
      _changed = true;
      for (final field in [_current, _password, _again]) {
        field.clear();
      }
    } on ApiFailure catch (error) {
      failure = error;
      if (error.needsStepUp) _confirmed = false;
    }
    if (!mounted) return;
    setState(() {
      _busy = false;
      _failure = failure;
    });
    // Not reported to the session: here a refusal means a wrong code or password. An ended
    // session is noticed by the next ordinary call.
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text(Strings.changePassword),
      actions: [EmergencyStopAction(session: widget.session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(16),
        child: _changed
            ? Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  const Text(Strings.passwordChanged),
                  const SizedBox(height: 16),
                  FilledButton(onPressed: () => Navigator.of(context).pop(), child: const Text(Strings.done)),
                ],
              )
            : ListenableBuilder(
                listenable: Listenable.merge([_current, _password, _again, _code]),
                builder: (context, _) => _form(context),
              ),
      ),
    ),
  );

  Widget _form(BuildContext context) {
    final failure = _failure;
    final ready =
        _current.text.isNotEmpty &&
        NewPasswordFields.ready(_password, _again) &&
        (_confirmed || _code.text.length == 6);
    return AutofillGroup(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          const Text(Strings.changePasswordIntro),
          const SizedBox(height: 16),
          PasswordField(
            controller: _current,
            enabled: !_busy,
            label: Strings.currentPassword,
            autofill: AutofillHints.password,
          ),
          const SizedBox(height: 12),
          NewPasswordFields(password: _password, again: _again, label: Strings.newPassword, enabled: !_busy),
          if (!_confirmed) ...[
            const SizedBox(height: 16),
            const Text(Strings.freshCode),
            const SizedBox(height: 8),
            TextField(
              controller: _code,
              enabled: !_busy,
              keyboardType: TextInputType.number,
              inputFormatters: [FilteringTextInputFormatter.digitsOnly, LengthLimitingTextInputFormatter(6)],
              autofillHints: const [AutofillHints.oneTimeCode],
              decoration: const InputDecoration(labelText: Strings.code, border: OutlineInputBorder()),
            ),
          ],
          if (failure != null) ...[
            const SizedBox(height: 16),
            if (failure.isOutcomeUnknown && _confirmed)
              const WarningNote(Strings.passwordUnknown)
            else
              Semantics(
                liveRegion: true,
                child: Text(
                  Strings.signInFailure(failure),
                  style: TextStyle(color: Theme.of(context).colorScheme.error),
                ),
              ),
          ],
          const SizedBox(height: 16),
          FilledButton(onPressed: _busy || !ready ? null : _change, child: const Text(Strings.changePassword)),
          if (_busy) const LinearProgressIndicator(minHeight: 2),
        ],
      ),
    );
  }
}
