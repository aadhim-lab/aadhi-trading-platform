// V3-06.01 and V3-15.01, client side: accepting an invitation and changing the password.
import 'dart:convert';

import 'package:aadhi_mobile/src/app.dart';
import 'package:aadhi_mobile/src/screens/accept_invitation.dart';
import 'package:aadhi_mobile/src/session/session_controller.dart';
import 'package:aadhi_mobile/src/strings.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fakes.dart';

const chosen = 'four quiet river stones';

void main() {
  final brand = loadBrand();

  Future<({FakeServer server, SessionController session})> open(WidgetTester tester, {required bool signedIn}) async {
    tester.view.physicalSize = const Size(900, 3000);
    tester.view.devicePixelRatio = 2;
    addTearDown(tester.view.reset);
    final t = buildSession(signedIn: signedIn);
    await tester.pumpWidget(AadhiApp(brand: brand, session: t.session, picker: FakePicker()));
    await tester.runAsync(t.session.restore);
    await settle(tester);
    return (server: t.server, session: t.session);
  }

  Finder button(String label) => find.ancestor(of: find.text(label), matching: find.bySubtype<ButtonStyleButton>());
  bool enabled(WidgetTester tester, String label) => tester.widget<ButtonStyleButton>(button(label)).onPressed != null;

  Future<void> press(WidgetTester tester, String label) async {
    await tester.tap(button(label));
    await settle(tester);
  }

  Future<void> enter(WidgetTester tester, Map<String, String> fields) async {
    for (final MapEntry(:key, :value) in fields.entries) {
      await tester.enterText(find.byWidgetPredicate((w) => w is TextField && w.decoration?.labelText == key), value);
    }
    await tester.pump();
  }

  test('the secret is read from the whole link or the code alone', () {
    const token = FakeServer.invitation;
    expect(invitationToken(' https://quant.example/accept-invitation?token=$token \n'), token);
    expect(invitationToken(token), token);
    // Broken over lines or wrapped by a mail program, with words copied after it.
    final whole = 'inv1.ten_01jg2m4t6y8a0c2e4g6j8m0p2r.inv_01jg2m4t6y8a0c2e4g6j8m0p2r.${'aB3_-' * 8}xyz';
    final broken = '${whole.substring(0, 30)}\n ${whole.substring(30)}';
    for (final text in [whole, '<$broken>', 'https://x.test/accept-invitation?token=$broken\nSee you there']) {
      expect(invitationToken(text), whole, reason: text);
    }
    expect(invitationToken('https://x.test/accept?token=$token\nSee you there'), isNull);
    for (final text in ['', 'https://quant.example/accept-invitation', 'https://quant.example/?token=', 'short']) {
      expect(invitationToken(text), isNull, reason: text);
    }
  });

  group('invitation', () {
    Future<void> agree(WidgetTester tester) async {
      await tester.tap(find.byType(Checkbox));
      await tester.pump();
    }

    Future<void> fill(
      WidgetTester tester, {
      String link = 'https://x.test/accept?token=${FakeServer.invitation}',
    }) async {
      await press(tester, Strings.haveInvitation);
      await enter(tester, {
        Strings.invitationLink: link,
        Strings.yourName: ' Asha Rao ',
        Strings.choosePassword: chosen,
        Strings.passwordAgain: chosen,
      });
      await agree(tester);
    }

    testWidgets('V3-06.01: an invited person sets a name and password, then signs in', (tester) async {
      final t = await open(tester, signedIn: false);
      await fill(tester);
      await press(tester, Strings.createMyAccount);
      expect(jsonDecode(t.server.calls('/accept').single.body), {
        'invitation_token': FakeServer.invitation,
        'display_name': 'Asha Rao',
        'password': chosen,
        'notice_version': 3,
      });
      expect(find.text(Strings.accountReady('Asha Rao')), findsOneWidget);
      await press(tester, Strings.signIn);
      expect(find.text(Strings.haveInvitation), findsOneWidget);
    });

    testWidgets('V3-15.02: the whole notice is shown, and nobody goes on without agreeing to it', (tester) async {
      await open(tester, signedIn: false);
      await fill(tester);
      for (final text in ['Before you join', 'All money is simulated.', 'No result is promised.']) {
        expect(find.text(text), findsOneWidget);
      }
      expect(enabled(tester, Strings.createMyAccount), isTrue);
      await agree(tester);
      expect(enabled(tester, Strings.createMyAccount), isFalse);
    });

    testWidgets('a notice that cannot be read stops the person until it can', (tester) async {
      final t = await open(tester, signedIn: false);
      t.server.failing = {'/v1/auth/invitations/notice'};
      await press(tester, Strings.haveInvitation);
      expect(find.byType(Checkbox), findsNothing);
      expect(enabled(tester, Strings.createMyAccount), isFalse);
      t.server.failing = {};
      await press(tester, Strings.retry);
      expect(find.text('Before you join'), findsOneWidget);
    });

    testWidgets('a notice that changed meanwhile is shown again and must be agreed to again', (tester) async {
      final t = await open(tester, signedIn: false);
      await fill(tester);
      t.server.betaNotice = {
        'version': 4,
        'title': 'Before you join',
        'points': ['A new point.'],
      };
      await press(tester, Strings.createMyAccount);
      expect(find.text(Strings.acceptNoticeChanged), findsOneWidget);
      expect(find.text('A new point.'), findsOneWidget);
      expect(enabled(tester, Strings.createMyAccount), isFalse);
      await agree(tester);
      await press(tester, Strings.createMyAccount);
      expect(find.text(Strings.accountReady('Asha Rao')), findsOneWidget);
    });

    testWidgets('any other conflict is said in the server’s words and keeps the agreement', (tester) async {
      final t = await open(tester, signedIn: false);
      t.server.emailTaken = true;
      await fill(tester);
      await press(tester, Strings.createMyAccount);
      expect(find.text('This email already has an account.'), findsOneWidget);
      expect(find.text(Strings.acceptNoticeChanged), findsNothing);
      expect(tester.widget<Checkbox>(find.byType(Checkbox)).value, isTrue);
    });

    testWidgets('a short or mistyped password, or half a link, is not sent', (tester) async {
      await open(tester, signedIn: false);
      await fill(tester, link: 'https://x.test/accept');
      expect(find.text(Strings.invitationLinkIncomplete), findsOneWidget);
      expect(enabled(tester, Strings.createMyAccount), isFalse);
      await enter(tester, {Strings.invitationLink: FakeServer.invitation, Strings.passwordAgain: 'other'});
      expect(find.text(Strings.passwordsDiffer), findsOneWidget);
      expect(enabled(tester, Strings.createMyAccount), isFalse);
      await enter(tester, {Strings.choosePassword: 'short', Strings.passwordAgain: 'short'});
      expect(find.text(Strings.passwordTooShort), findsOneWidget);
      expect(enabled(tester, Strings.createMyAccount), isFalse);
    });

    testWidgets('a used invitation says so; a lost answer says to try signing in', (tester) async {
      final t = await open(tester, signedIn: false);
      await fill(tester, link: 'inv.some-older-invitation-code');
      await press(tester, Strings.createMyAccount);
      expect(find.text('This invitation is not valid any more. Ask for a new one.'), findsOneWidget);
      t.server.loseAnswerOnce.add('/v1/auth/invitations/accept');
      await enter(tester, {Strings.invitationLink: FakeServer.invitation});
      await press(tester, Strings.createMyAccount);
      expect(find.text(Strings.acceptUnknown), findsOneWidget);
    });

    testWidgets('the Android back button returns to sign-in', (tester) async {
      await open(tester, signedIn: false);
      await press(tester, Strings.haveInvitation);
      await tester.binding.handlePopRoute();
      await settle(tester);
      expect(find.text(Strings.haveInvitation), findsOneWidget);
    });
  });

  group('password', () {
    Future<void> fill(
      WidgetTester tester, {
      String current = FakeServer.password,
      String code = FakeServer.totpCode,
    }) async {
      await openSection(tester, Strings.settings);
      await tester.tap(find.text(Strings.changePassword));
      await settle(tester);
      await enter(tester, {
        Strings.currentPassword: current,
        Strings.newPassword: chosen,
        Strings.passwordAgain: chosen,
        Strings.code: code,
      });
    }

    testWidgets('V3-15.01: a fresh code is confirmed first, then the password changes', (tester) async {
      final t = await open(tester, signedIn: true);
      await fill(tester);
      await press(tester, Strings.changePassword);
      expect(t.server.newPassword, chosen);
      expect(find.text(Strings.passwordChanged), findsOneWidget);
    });

    testWidgets('a wrong code counts once, and keeps the person signed in', (tester) async {
      final t = await open(tester, signedIn: true);
      await fill(tester, code: '000000');
      await press(tester, Strings.changePassword);
      expect(find.text('That code is not correct.'), findsOneWidget);
      expect(t.server.calls('/step-up'), hasLength(1));
      expect(t.server.calls('/password'), isEmpty);
      expect(t.session.status, SessionStatus.signedIn);
    });

    testWidgets('a wrong password counts once, and the code is not asked for again', (tester) async {
      final t = await open(tester, signedIn: true);
      await fill(tester, current: 'wrong');
      await press(tester, Strings.changePassword);
      expect(find.text('Your current password is not correct.'), findsOneWidget);
      expect(t.server.calls('/password'), hasLength(1));
      expect(t.session.status, SessionStatus.signedIn);
      expect(find.text(Strings.freshCode), findsNothing);
      await enter(tester, {Strings.currentPassword: FakeServer.password});
      await press(tester, Strings.changePassword);
      expect(t.server.newPassword, chosen);
      expect(t.server.calls('/step-up'), hasLength(1));
    });

    testWidgets('when the confirmation has lapsed the code is asked for again', (tester) async {
      final t = await open(tester, signedIn: true);
      await fill(tester, current: 'wrong');
      await press(tester, Strings.changePassword);
      t.server.steppedUp = false;
      await enter(tester, {Strings.currentPassword: FakeServer.password});
      await press(tester, Strings.changePassword);
      expect(find.text(Strings.freshCode), findsOneWidget);
      expect(t.server.newPassword, isNull);
    });

    testWidgets('an expired access token is renewed first, not taken for a wrong code', (tester) async {
      final t = await open(tester, signedIn: true);
      await fill(tester);
      t.server.expireAccess();
      await press(tester, Strings.changePassword);
      expect(find.text(Strings.passwordChanged), findsOneWidget);
      expect(t.server.calls('/step-up'), hasLength(1));
    });

    testWidgets('a lost answer is not shown as changed or unchanged', (tester) async {
      final t = await open(tester, signedIn: true);
      t.server.loseAnswerOnce.add('/v1/auth/password');
      await fill(tester);
      await press(tester, Strings.changePassword);
      expect(find.text(Strings.passwordUnknown), findsOneWidget);
      expect(find.text(Strings.passwordChanged), findsNothing);
    });
  });
}
