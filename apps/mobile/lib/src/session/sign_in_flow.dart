import 'package:aadhi_contracts/api.dart' as api;
import 'package:flutter/foundation.dart';

import '../api/backend.dart';
import 'session_controller.dart';

enum SignInStep { credentials, code, enrol, recoveryCodes }

/// The steps of sign-in, as the control service defines them: password first, then a
/// second factor. A first sign-in sets up the authenticator app and shows recovery codes once.
///
/// The password and the codes pass straight to the server and are never kept.
class SignInFlow extends ChangeNotifier {
  SignInFlow({required this.session, required this.deviceName});

  final SessionController session;

  /// Shown to the user in their list of sessions.
  final String deviceName;

  SignInStep _step = SignInStep.credentials;
  bool _busy = false;

  /// Signing in closes the sign-in screen, and this with it, before the last request returns.
  bool _disposed = false;
  ApiFailure? _failure;
  String? _mfaToken;
  api.TotpEnrolment? _enrolment;
  api.TotpEnrolmentResult? _enrolled;

  SignInStep get step => _step;
  bool get busy => _busy;
  ApiFailure? get failure => _failure;
  api.TotpEnrolment? get enrolment => _enrolment;
  List<String> get recoveryCodes => _enrolled?.recoveryCodes ?? const [];

  Backend get _backend => session.backend;

  Future<void> submitCredentials({required String email, required String password}) => _run(() async {
    final result = await _backend.signIn(email: email.trim(), password: password, deviceName: deviceName);
    _mfaToken = result.mfaToken;
    if (result.status == api.SignInResultStatusEnum.MFA_ENROLMENT_REQUIRED) {
      _enrolment = await _backend.startTotpEnrolment(result.mfaToken);
      _step = SignInStep.enrol;
    } else {
      _step = SignInStep.code;
    }
  });

  /// The code from the authenticator app, during sign-in or to finish setting the app up.
  Future<void> submitCode(String code) => _run(() async {
    final token = _mfaToken!;
    if (_step == SignInStep.enrol) {
      _enrolled = await _backend.confirmTotpEnrolment(mfaToken: token, code: code.trim());
      _step = SignInStep.recoveryCodes;
    } else {
      await _finish(await _backend.verifyMfa(mfaToken: token, code: code.trim()));
    }
  });

  Future<void> submitRecoveryCode(String recoveryCode) =>
      _run(() async => _finish(await _backend.verifyMfa(mfaToken: _mfaToken!, recoveryCode: recoveryCode.trim())));

  /// Call once the user confirms the recovery codes are saved.
  Future<void> acknowledgeRecoveryCodes() => _run(() => _finish(_enrolled!.tokens));

  void startAgain() {
    _reset();
    _failure = null;
    notifyListeners();
  }

  Future<void> _finish(api.TokenPair tokens) async {
    _reset();
    await session.begin(tokens);
  }

  void _reset() {
    _step = SignInStep.credentials;
    _mfaToken = null;
    _enrolment = null;
    _enrolled = null;
  }

  Future<void> _run(Future<void> Function() action) async {
    if (_busy) return;
    _busy = true;
    _failure = null;
    notifyListeners();
    try {
      await action();
    } on ApiFailure catch (failure) {
      _failure = failure;
    } finally {
      _busy = false;
      if (!_disposed) notifyListeners();
    }
  }

  @override
  void dispose() {
    _disposed = true;
    super.dispose();
  }
}
