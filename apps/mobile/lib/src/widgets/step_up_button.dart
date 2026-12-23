import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import '../api/backend.dart';
import '../api/loader.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import 'failure_view.dart';

/// Sends a sensitive change. When the server first wants a fresh authenticator code, it asks
/// for one, confirms it, and sends the same change again.
class StepUpButton extends StatefulWidget {
  const StepUpButton({
    super.key,
    required this.session,
    required this.submission,
    required this.label,
    required this.onSend,
    this.style,
  });

  final SessionController session;
  final Submission submission;
  final String label;
  final ButtonStyle? style;

  /// Sends the change through [submission]. Null while the form is not ready.
  final Future<void> Function()? onSend;

  @override
  State<StepUpButton> createState() => _StepUpButtonState();
}

class _StepUpButtonState extends State<StepUpButton> {
  final _code = TextEditingController();
  ApiFailure? _refused;
  bool _confirming = false;

  @override
  void dispose() {
    _code.dispose();
    super.dispose();
  }

  Future<void> _confirm() async {
    final code = _code.text;
    _code.clear();
    setState(() {
      _confirming = true;
      _refused = null;
    });
    ApiFailure? refused;
    try {
      await widget.session.backend.stepUp(code);
    } on ApiFailure catch (failure) {
      refused = failure;
    }
    if (!mounted) return;
    setState(() {
      _confirming = false;
      _refused = refused;
    });
    if (refused == null) await widget.onSend?.call();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: Listenable.merge([widget.submission, _code]),
    builder: (context, _) {
      final failure = widget.submission.failure;
      final wantsCode = _confirming || (failure?.needsStepUp ?? false);
      final busy = widget.submission.busy || _confirming;
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          const SizedBox(height: 16),
          if (wantsCode) ...[
            const Text(Strings.freshCode),
            const SizedBox(height: 8),
            TextField(
              controller: _code,
              enabled: !busy,
              keyboardType: TextInputType.number,
              inputFormatters: [FilteringTextInputFormatter.digitsOnly, LengthLimitingTextInputFormatter(6)],
              autofillHints: const [AutofillHints.oneTimeCode],
              decoration: InputDecoration(
                labelText: Strings.code,
                border: const OutlineInputBorder(),
                errorMaxLines: 3,
                errorText: switch (_refused?.kind) {
                  null => null,
                  ApiFailureKind.unauthenticated => Strings.codeRefused,
                  _ => Strings.failureTitle(_refused!),
                },
              ),
            ),
            const SizedBox(height: 8),
            FilledButton(
              style: widget.style,
              onPressed: busy || widget.onSend == null || _code.text.length != 6 ? null : _confirm,
              child: const Text(Strings.confirmAndContinue),
            ),
          ] else ...[
            if (failure != null) FailureView(failure: failure, compact: true),
            FilledButton(style: widget.style, onPressed: busy ? null : widget.onSend, child: Text(widget.label)),
          ],
          if (busy) const LinearProgressIndicator(minHeight: 2),
        ],
      );
    },
  );
}
