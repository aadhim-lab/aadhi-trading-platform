import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import '../session/session_controller.dart';
import '../session/sign_in_flow.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import 'accept_invitation.dart';
import 'gate_screens.dart';

class SignInScreen extends StatefulWidget {
  const SignInScreen({super.key, required this.session});

  final SessionController session;

  @override
  State<SignInScreen> createState() => _SignInScreenState();
}

class _SignInScreenState extends State<SignInScreen> {
  late final SignInFlow _flow = SignInFlow(
    session: widget.session,
    deviceName: defaultTargetPlatform == TargetPlatform.iOS ? 'iPhone app' : 'Android app',
  );
  final _email = TextEditingController();
  final _password = TextEditingController();
  final _code = TextEditingController();
  bool _recovery = false;
  bool _saved = false;
  bool _invited = false;

  @override
  void dispose() {
    _flow.dispose();
    _email.dispose();
    _password.dispose();
    _code.dispose();
    super.dispose();
  }

  Future<void> _submitCredentials() async {
    if (_email.text.trim().isEmpty || _password.text.isEmpty) return;
    await _flow.submitCredentials(email: _email.text, password: _password.text);
    // The password is not needed again whatever the answer was.
    if (mounted && _flow.step != SignInStep.credentials) _password.clear();
  }

  Future<void> _submitCode() async {
    if (_code.text.trim().isEmpty) return;
    await (_recovery ? _flow.submitRecoveryCode(_code.text) : _flow.submitCode(_code.text));
    if (mounted) _code.clear(); // signed in: the screen is gone, and the code with it
  }

  void _startAgain() {
    _code.clear();
    _password.clear();
    setState(() {
      _recovery = false;
      _saved = false;
    });
    _flow.startAgain();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: _flow,
    builder: (context, _) {
      final theme = Theme.of(context);
      final failure = _flow.failure;
      if (_invited) {
        return AcceptInvitationScreen(backend: widget.session.backend, onClose: () => setState(() => _invited = false));
      }
      return GateFrame(
        children: [
          if (failure != null) ...[
            Semantics(
              liveRegion: true,
              child: Text(
                Strings.signInFailure(failure),
                style: theme.textTheme.bodyMedium?.copyWith(color: theme.colorScheme.error),
                textAlign: TextAlign.center,
              ),
            ),
            const SizedBox(height: 16),
          ],
          ...switch (_flow.step) {
            SignInStep.credentials => _credentials(theme),
            SignInStep.code => _codeEntry(theme, enrolling: false),
            SignInStep.enrol => _codeEntry(theme, enrolling: true),
            SignInStep.recoveryCodes => _recoveryCodes(theme),
          },
        ],
      );
    },
  );

  List<Widget> _credentials(ThemeData theme) => [
    Text(BrandScope.of(context).productName, style: theme.textTheme.headlineSmall, textAlign: TextAlign.center),
    const SizedBox(height: 8),
    if (widget.session.signedOutReason == SignedOutReason.sessionEnded && _flow.failure == null) ...[
      Text(Strings.sessionEnded, style: theme.textTheme.bodyMedium, textAlign: TextAlign.center),
      const SizedBox(height: 8),
    ],
    const SizedBox(height: 16),
    AutofillGroup(
      child: Column(
        children: [
          TextField(
            controller: _email,
            keyboardType: TextInputType.emailAddress,
            textInputAction: TextInputAction.next,
            autocorrect: false,
            autofillHints: const [AutofillHints.username, AutofillHints.email],
            decoration: const InputDecoration(labelText: Strings.email, border: OutlineInputBorder()),
          ),
          const SizedBox(height: 12),
          TextField(
            controller: _password,
            obscureText: true,
            autocorrect: false,
            enableSuggestions: false,
            textInputAction: TextInputAction.done,
            autofillHints: const [AutofillHints.password],
            decoration: const InputDecoration(labelText: Strings.password, border: OutlineInputBorder()),
            onSubmitted: (_) => _submitCredentials(),
          ),
        ],
      ),
    ),
    const SizedBox(height: 16),
    FilledButton(onPressed: _flow.busy ? null : _submitCredentials, child: const Text(Strings.signIn)),
    TextButton(
      onPressed: _flow.busy ? null : () => setState(() => _invited = true),
      child: const Text(Strings.haveInvitation),
    ),
    const SizedBox(height: 4),
    Text(Strings.byInvitation, style: theme.textTheme.bodySmall, textAlign: TextAlign.center),
  ];

  List<Widget> _codeEntry(ThemeData theme, {required bool enrolling}) {
    final enrolment = _flow.enrolment;
    final recovery = _recovery && !enrolling;
    return [
      Text(
        enrolling ? Strings.enrolTitle : Strings.codeTitle,
        style: theme.textTheme.titleLarge,
        textAlign: TextAlign.center,
      ),
      const SizedBox(height: 4),
      Text(
        enrolling ? Strings.enrolDetail : (recovery ? Strings.recoveryCodeDetail : Strings.codeDetail),
        textAlign: TextAlign.center,
      ),
      if (enrolling && enrolment != null) ...[
        const SizedBox(height: 16),
        Card(
          child: ListTile(
            title: const Text(Strings.setupKey),
            subtitle: SelectableText(
              enrolment.secret,
              style: const TextStyle(fontFeatures: [FontFeature.tabularFigures()]),
            ),
            trailing: _CopyButton(text: enrolment.secret),
          ),
        ),
      ],
      const SizedBox(height: 16),
      TextField(
        controller: _code,
        autofocus: true,
        autocorrect: false,
        enableSuggestions: false,
        keyboardType: recovery ? TextInputType.visiblePassword : TextInputType.number,
        inputFormatters: recovery
            ? [LengthLimitingTextInputFormatter(32)]
            : [FilteringTextInputFormatter.digitsOnly, LengthLimitingTextInputFormatter(6)],
        autofillHints: recovery ? null : const [AutofillHints.oneTimeCode],
        decoration: InputDecoration(
          labelText: recovery ? Strings.recoveryCode : Strings.code,
          border: const OutlineInputBorder(),
        ),
        onSubmitted: (_) => _submitCode(),
      ),
      const SizedBox(height: 16),
      FilledButton(onPressed: _flow.busy ? null : _submitCode, child: const Text(Strings.next)),
      if (!enrolling)
        TextButton(
          onPressed: () => setState(() {
            _recovery = !_recovery;
            _code.clear();
          }),
          child: Text(recovery ? Strings.useAppCode : Strings.useRecoveryCode),
        ),
      TextButton(onPressed: _startAgain, child: const Text(Strings.startAgain)),
    ];
  }

  List<Widget> _recoveryCodes(ThemeData theme) {
    final codes = _flow.recoveryCodes;
    return [
      Text(Strings.recoveryTitle, style: theme.textTheme.titleLarge, textAlign: TextAlign.center),
      const SizedBox(height: 4),
      const Text(Strings.recoveryDetail, textAlign: TextAlign.center),
      const SizedBox(height: 16),
      Card(
        child: Padding(
          padding: const EdgeInsets.all(16),
          child: Column(
            children: [
              for (final code in codes)
                Padding(
                  padding: const EdgeInsets.symmetric(vertical: 2),
                  child: SelectableText(code, style: theme.textTheme.titleMedium),
                ),
              const SizedBox(height: 8),
              _CopyButton(text: codes.join('\n'), labelled: true),
            ],
          ),
        ),
      ),
      CheckboxListTile(
        value: _saved,
        onChanged: (value) => setState(() => _saved = value ?? false),
        title: const Text(Strings.recoverySaved),
        controlAffinity: ListTileControlAffinity.leading,
        contentPadding: EdgeInsets.zero,
      ),
      FilledButton(
        onPressed: _saved && !_flow.busy ? _flow.acknowledgeRecoveryCodes : null,
        child: const Text(Strings.next),
      ),
    ];
  }
}

class _CopyButton extends StatefulWidget {
  const _CopyButton({required this.text, this.labelled = false});

  final String text;
  final bool labelled;

  @override
  State<_CopyButton> createState() => _CopyButtonState();
}

class _CopyButtonState extends State<_CopyButton> {
  bool _copied = false;

  Future<void> _copy() async {
    await Clipboard.setData(ClipboardData(text: widget.text));
    if (mounted) setState(() => _copied = true);
  }

  @override
  Widget build(BuildContext context) {
    final label = _copied ? Strings.copied : Strings.copy;
    final icon = Icon(_copied ? Icons.check : Icons.copy);
    return widget.labelled
        ? TextButton.icon(onPressed: _copy, icon: icon, label: Text(label))
        : IconButton(onPressed: _copy, icon: icon, tooltip: label);
  }
}
