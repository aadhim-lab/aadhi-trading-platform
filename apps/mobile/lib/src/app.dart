import 'package:material_ui/material_ui.dart';

import 'brand/app_theme.dart';
import 'brand/brand.dart';
import 'screens/gate_screens.dart';
import 'screens/sign_in_screen.dart';
import 'screens/workspace.dart';
import 'session/session_controller.dart';
import 'strings.dart';
import 'widgets/brand_widgets.dart';

class AadhiApp extends StatefulWidget {
  const AadhiApp({super.key, required this.brand, required this.session});

  final Brand brand;
  final SessionController session;

  @override
  State<AadhiApp> createState() => _AadhiAppState();
}

class _AadhiAppState extends State<AadhiApp> {
  late final AppLifecycleListener _lifecycle;
  bool _inForeground = true;

  @override
  void initState() {
    super.initState();
    _lifecycle = AppLifecycleListener(
      onInactive: () => setState(() => _inForeground = false),
      onPause: widget.session.appLeftForeground,
      onResume: () {
        widget.session.appReturnedToForeground();
        setState(() => _inForeground = true);
      },
    );
  }

  @override
  void dispose() {
    _lifecycle.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => BrandScope(
    brand: widget.brand,
    child: MaterialApp(
      title: widget.brand.productName,
      debugShowCheckedModeBanner: false,
      theme: buildTheme(widget.brand, Brightness.light),
      darkTheme: buildTheme(widget.brand, Brightness.dark),
      home: ListenableBuilder(
        listenable: widget.session,
        builder: (context, _) {
          final session = widget.session;
          final signedIn = session.status == SessionStatus.signedIn;
          return Stack(
            children: [
              switch (session.status) {
                SessionStatus.starting => const StartingScreen(),
                SessionStatus.loadingProfile => const StartingScreen(message: Strings.loadingProfile),
                SessionStatus.signedOut => SignInScreen(session: session),
                SessionStatus.locked => LockScreen(session: session),
                SessionStatus.unreachable => UnreachableScreen(session: session),
                SessionStatus.signedIn => Workspace(session: session),
              },
              if (signedIn && !_inForeground) const Positioned.fill(child: PrivacyCover()),
            ],
          );
        },
      ),
    ),
  );
}
