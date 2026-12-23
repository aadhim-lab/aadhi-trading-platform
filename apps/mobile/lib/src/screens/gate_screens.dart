import 'package:material_ui/material_ui.dart';

import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';

/// The frame shared by the screens shown before the workspace opens.
class GateFrame extends StatelessWidget {
  const GateFrame({super.key, required this.children});

  final List<Widget> children;

  @override
  Widget build(BuildContext context) => Scaffold(
    body: SafeArea(
      child: Center(
        child: SingleChildScrollView(
          padding: const EdgeInsets.all(24),
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 440),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                const Center(child: BrandLogo(height: 44)),
                const SizedBox(height: 32),
                ...children,
                const SizedBox(height: 32),
                const LegalNotice(),
              ],
            ),
          ),
        ),
      ),
    ),
  );
}

class StartingScreen extends StatelessWidget {
  const StartingScreen({super.key, this.message});

  final String? message;

  @override
  Widget build(BuildContext context) => GateFrame(
    children: [
      const Center(child: CircularProgressIndicator()),
      if (message != null) ...[const SizedBox(height: 16), Text(message!, textAlign: TextAlign.center)],
    ],
  );
}

class LockScreen extends StatefulWidget {
  const LockScreen({super.key, required this.session});

  final SessionController session;

  @override
  State<LockScreen> createState() => _LockScreenState();
}

class _LockScreenState extends State<LockScreen> {
  @override
  void initState() {
    super.initState();
    // Ask straight away; the button stays for a cancelled or failed attempt.
    WidgetsBinding.instance.addPostFrameCallback((_) => _unlock());
  }

  Future<void> _unlock() => widget.session.unlock(Strings.unlockReason);

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return GateFrame(
      children: [
        Text(Strings.lockedTitle, style: theme.textTheme.titleLarge, textAlign: TextAlign.center),
        const SizedBox(height: 4),
        Text(Strings.lockedDetail, textAlign: TextAlign.center),
        const SizedBox(height: 24),
        FilledButton.icon(onPressed: _unlock, icon: const Icon(Icons.lock_open), label: const Text(Strings.unlock)),
        const SizedBox(height: 8),
        TextButton(onPressed: widget.session.signOut, child: const Text(Strings.signOut)),
      ],
    );
  }
}

class UnreachableScreen extends StatelessWidget {
  const UnreachableScreen({super.key, required this.session});

  final SessionController session;

  @override
  Widget build(BuildContext context) => GateFrame(
    children: [
      if (session.failure != null) FailureView(failure: session.failure!, onRetry: session.refresh),
      TextButton(onPressed: session.signOut, child: const Text(Strings.signOut)),
    ],
  );
}

/// Covers the screen while the app is in the app switcher, so no account detail is captured.
class PrivacyCover extends StatelessWidget {
  const PrivacyCover({super.key});

  @override
  Widget build(BuildContext context) => ColoredBox(
    color: Theme.of(context).scaffoldBackgroundColor,
    child: const Center(child: BrandLogo(height: 44)),
  );
}
