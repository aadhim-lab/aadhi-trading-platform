import 'package:material_ui/material_ui.dart';

import '../strings.dart';

/// Choosing a password and typing it again. The server refuses common ones; this only saves
/// a round trip for the two mistakes a phone can see.
class NewPasswordFields extends StatelessWidget {
  const NewPasswordFields({
    super.key,
    required this.password,
    required this.again,
    required this.label,
    required this.enabled,
  });

  static const minimum = 12;

  final TextEditingController password;
  final TextEditingController again;
  final String label;
  final bool enabled;

  static bool ready(TextEditingController password, TextEditingController again) =>
      password.text.length >= minimum && password.text == again.text;

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: Listenable.merge([password, again]),
    builder: (context, _) => Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        PasswordField(
          controller: password,
          enabled: enabled,
          label: label,
          autofill: AutofillHints.newPassword,
          hint: Strings.passwordHint,
          problem: password.text.isNotEmpty && password.text.length < minimum ? Strings.passwordTooShort : null,
        ),
        const SizedBox(height: 12),
        PasswordField(
          controller: again,
          enabled: enabled,
          label: Strings.passwordAgain,
          autofill: AutofillHints.newPassword,
          problem: again.text.isNotEmpty && again.text != password.text ? Strings.passwordsDiffer : null,
        ),
      ],
    ),
  );
}

class PasswordField extends StatelessWidget {
  const PasswordField({
    super.key,
    required this.controller,
    required this.label,
    required this.autofill,
    required this.enabled,
    this.hint,
    this.problem,
  });

  final TextEditingController controller;
  final String label;
  final String autofill;
  final bool enabled;
  final String? hint;
  final String? problem;

  @override
  Widget build(BuildContext context) => TextField(
    controller: controller,
    enabled: enabled,
    obscureText: true,
    autocorrect: false,
    enableSuggestions: false,
    autofillHints: [autofill],
    decoration: InputDecoration(
      labelText: label,
      helperText: hint,
      helperMaxLines: 2,
      errorText: problem,
      border: const OutlineInputBorder(),
    ),
  );
}
