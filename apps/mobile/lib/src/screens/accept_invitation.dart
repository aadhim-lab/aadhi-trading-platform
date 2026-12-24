import 'package:aadhi_contracts/api.dart' as api;
import 'package:material_ui/material_ui.dart';

import '../api/backend.dart';
import '../strings.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/new_password_fields.dart';
import 'gate_screens.dart';

/// The secret in a pasted invitation: the whole link, or only the code from it. Null when
/// there is none.
String? invitationToken(String pasted) {
  // A mail program or a chat may break the code over lines or wrap it in quotes. A whole code
  // has a known shape and length, so it is found among them, and words copied after it are not
  // taken for a part of it.
  final joined = pasted.replaceAll(RegExp('[\\s\u200b-\u200d\u2060"\'<>]'), '');
  final whole = RegExp(r'inv\d*\.\w+\.\w+\.[\w-]{43}').stringMatch(joined);
  if (whole != null) return whole;
  final text = pasted.trim();
  if (text.isEmpty) return null;
  final token = text.contains('?') ? Uri.tryParse(text)?.queryParameters['token'] : text;
  return token == null || token.length < 20 || token.contains(RegExp(r'[\s/]')) ? null : token;
}

/// An invited person sets their name and password, then signs in.
class AcceptInvitationScreen extends StatefulWidget {
  const AcceptInvitationScreen({super.key, required this.backend, required this.onClose});

  final Backend backend;
  final VoidCallback onClose;

  @override
  State<AcceptInvitationScreen> createState() => _AcceptInvitationScreenState();
}

class _AcceptInvitationScreenState extends State<AcceptInvitationScreen> {
  final _link = TextEditingController();
  final _name = TextEditingController();
  final _password = TextEditingController();
  final _again = TextEditingController();
  ApiFailure? _failure;
  api.User? _created;
  bool _busy = false;

  /// The text comes from the server, and nobody goes on without having seen it.
  api.BetaNotice? _notice;
  ApiFailure? _noticeFailure;
  bool _agreed = false;
  bool _changed = false;

  @override
  void initState() {
    super.initState();
    _readNotice();
  }

  Future<void> _readNotice() async {
    setState(() {
      _notice = null;
      _noticeFailure = null;
      _agreed = false;
    });
    api.BetaNotice? notice;
    ApiFailure? failure;
    try {
      notice = await widget.backend.betaNotice();
    } on ApiFailure catch (error) {
      failure = error;
    }
    if (!mounted) return;
    setState(() {
      _notice = notice;
      _noticeFailure = failure;
    });
  }

  @override
  void dispose() {
    for (final field in [_link, _name, _password, _again]) {
      field.dispose();
    }
    super.dispose();
  }

  Future<void> _accept(String token, api.BetaNotice notice) async {
    setState(() {
      _busy = true;
      _changed = false;
      _failure = null;
    });
    ApiFailure? failure;
    api.User? created;
    try {
      created = await widget.backend.acceptInvitation(
        token: token,
        name: _name.text.trim(),
        password: _password.text,
        noticeVersion: notice.version,
      );
    } on ApiFailure catch (error) {
      failure = error;
    }
    if (!mounted) return;
    final changed = failure != null && failure.reasonCodes.contains('NOTICE_CHANGED');
    setState(() {
      _busy = false;
      _failure = changed ? null : failure;
      _changed = changed;
      _created = created;
    });
    if (changed) await _readNotice();
  }

  @override
  Widget build(BuildContext context) {
    final created = _created;
    return PopScope(
      canPop: false,
      onPopInvokedWithResult: (didPop, _) {
        if (!didPop && !_busy) widget.onClose();
      },
      child: GateFrame(
        children: created != null
            ? [
                Text(Strings.accountReady(created.displayName), textAlign: TextAlign.center),
                const SizedBox(height: 16),
                FilledButton(onPressed: widget.onClose, child: const Text(Strings.signIn)),
              ]
            : [
                ListenableBuilder(
                  listenable: Listenable.merge([_link, _name, _password, _again]),
                  builder: (context, _) => _form(context),
                ),
              ],
      ),
    );
  }

  Widget _form(BuildContext context) {
    final theme = Theme.of(context);
    final failure = _failure;
    final token = invitationToken(_link.text);
    final notice = _notice;
    final ready =
        token != null &&
        notice != null &&
        _agreed &&
        _name.text.trim().isNotEmpty &&
        NewPasswordFields.ready(_password, _again);
    return AutofillGroup(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(Strings.acceptTitle, style: theme.textTheme.titleLarge, textAlign: TextAlign.center),
          const SizedBox(height: 16),
          TextField(
            controller: _link,
            enabled: !_busy,
            autocorrect: false,
            enableSuggestions: false,
            keyboardType: TextInputType.url,
            decoration: InputDecoration(
              labelText: Strings.invitationLink,
              helperText: Strings.invitationLinkHint,
              errorText: _link.text.trim().isNotEmpty && token == null ? Strings.invitationLinkIncomplete : null,
              errorMaxLines: 2,
              border: const OutlineInputBorder(),
            ),
          ),
          const SizedBox(height: 12),
          TextField(
            controller: _name,
            enabled: !_busy,
            maxLength: 80,
            autofillHints: const [AutofillHints.name],
            decoration: const InputDecoration(
              labelText: Strings.yourName,
              counterText: '',
              border: OutlineInputBorder(),
            ),
          ),
          const SizedBox(height: 12),
          NewPasswordFields(password: _password, again: _again, label: Strings.choosePassword, enabled: !_busy),
          const SizedBox(height: 16),
          if (_changed) const WarningNote(Strings.acceptNoticeChanged),
          if (notice != null) ...[
            Text(notice.title, style: theme.textTheme.titleMedium),
            const SizedBox(height: 8),
            for (final point in notice.points) BulletLine(point),
            CheckboxListTile(
              contentPadding: EdgeInsets.zero,
              controlAffinity: ListTileControlAffinity.leading,
              value: _agreed,
              onChanged: _busy ? null : (agreed) => setState(() => _agreed = agreed ?? false),
              title: const Text(Strings.noticeAgree),
            ),
          ] else if (_noticeFailure != null)
            FailureView(failure: _noticeFailure!, onRetry: _readNotice, compact: true)
          else
            const LinearProgressIndicator(minHeight: 2),
          if (failure != null) ...[
            const SizedBox(height: 16),
            if (failure.isOutcomeUnknown)
              const WarningNote(Strings.acceptUnknown)
            else
              Semantics(
                liveRegion: true,
                child: Text(Strings.signInFailure(failure), style: TextStyle(color: theme.colorScheme.error)),
              ),
          ],
          const SizedBox(height: 16),
          FilledButton(
            onPressed: _busy || !ready ? null : () => _accept(token, notice),
            child: const Text(Strings.createMyAccount),
          ),
          if (_busy) const LinearProgressIndicator(minHeight: 2),
          TextButton(onPressed: _busy ? null : widget.onClose, child: const Text(Strings.back)),
        ],
      ),
    );
  }
}
