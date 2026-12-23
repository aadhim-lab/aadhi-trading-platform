import 'package:material_ui/material_ui.dart';

import 'brand/app_theme.dart';
import 'brand/brand.dart';
import 'imports/tradebook_picker.dart';
import 'reports/file_sharer.dart';
import 'orders/order_flow.dart';
import 'screens/gate_screens.dart';
import 'screens/sign_in_screen.dart';
import 'screens/workspace.dart';
import 'session/session_controller.dart';
import 'strings.dart';
import 'widgets/brand_widgets.dart';

class AadhiApp extends StatefulWidget {
  const AadhiApp({
    super.key,
    required this.brand,
    required this.session,
    this.picker = const DeviceTradebookPicker(),
    this.sharer = const DeviceFileSharer(),
  });

  final Brand brand;
  final SessionController session;
  final TradebookPicker picker;
  final FileSharer sharer;

  @override
  State<AadhiApp> createState() => _AadhiAppState();
}

class _AadhiAppState extends State<AadhiApp> {
  late final AppLifecycleListener _lifecycle;
  late final _desk = OrderDesk(widget.session);
  bool _inForeground = true;

  @override
  void initState() {
    super.initState();
    _lifecycle = AppLifecycleListener(
      onInactive: () => setState(() => _inForeground = false),
      onHide: widget.session.live.leftForeground,
      onPause: widget.session.appLeftForeground,
      onResume: () {
        widget.session.appReturnedToForeground();
        widget.session.live.returnedToForeground();
        setState(() => _inForeground = true);
      },
    );
  }

  @override
  void dispose() {
    _lifecycle.dispose();
    _desk.dispose();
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
                SessionStatus.signedIn => _SignedInArea(
                  session: session,
                  picker: widget.picker,
                  sharer: widget.sharer,
                  desk: _desk,
                ),
              },
              if (signedIn && !_inForeground) const Positioned.fill(child: PrivacyCover()),
            ],
          );
        },
      ),
    ),
  );
}

/// The signed-in app with its own navigation.
///
/// Every screen opened from the workspace lives inside this widget. Locking, signing out and
/// the app-switcher cover therefore remove or hide all of them, not only the one underneath.
class _SignedInArea extends StatefulWidget {
  const _SignedInArea({required this.session, required this.picker, required this.sharer, required this.desk});

  final FileSharer sharer;

  final SessionController session;
  final TradebookPicker picker;
  final OrderDesk desk;

  @override
  State<_SignedInArea> createState() => _SignedInAreaState();
}

class _SignedInAreaState extends State<_SignedInArea> {
  final _navigator = GlobalKey<NavigatorState>();

  @override
  Widget build(BuildContext context) => NavigatorPopHandler<Object?>(
    onPopWithResult: (_) => _navigator.currentState?.maybePop(),
    child: Navigator(
      key: _navigator,
      onGenerateRoute: (settings) => MaterialPageRoute<void>(
        settings: settings,
        builder: (_) =>
            Workspace(session: widget.session, picker: widget.picker, sharer: widget.sharer, desk: widget.desk),
      ),
    ),
  );
}
