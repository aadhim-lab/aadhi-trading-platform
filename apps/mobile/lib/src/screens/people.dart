import 'package:aadhi_contracts/api.dart' as api;
import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import '../api/loader.dart';
import '../session/session_controller.dart';
import '../strings.dart';
import '../widgets/brand_widgets.dart';
import '../widgets/failure_view.dart';
import '../widgets/form_parts.dart';
import '../widgets/loader_card.dart';
import '../widgets/step_up_button.dart';
import 'emergency_stop.dart';

/// Roles a workspace admin can give. The control service refuses any other, and decides which
/// cannot be held together.
const _assignable = [
  api.Role.TENANT_ADMIN,
  api.Role.RESEARCHER,
  api.Role.PORTFOLIO_MANAGER,
  api.Role.TRADER_OPERATOR,
  api.Role.RISK_OFFICER,
  api.Role.COMPLIANCE_OFFICER,
];

/// Roles that act on the accounts given to them. Without one a person can be given none.
const _trading = {api.Role.PORTFOLIO_MANAGER, api.Role.TRADER_OPERATOR};

String _roles(Iterable<api.Role> roles) => roles.map(Strings.role).join(', ');

/// Two sets with the same members are the same request, whatever the order they were ticked in.
String _sorted(Iterable<Object> values) => (values.map((v) => '$v').toList()..sort()).join(' ');

/// Who is in the workspace, what they may do, and the invitations sent.
class PeopleSection extends StatefulWidget {
  const PeopleSection({super.key, required this.session});

  final SessionController session;

  @override
  State<PeopleSection> createState() => _PeopleSectionState();
}

class _PeopleSectionState extends State<PeopleSection> {
  late final _members = Loader(widget.session, widget.session.backend.allMembers);
  late final _invitations = Loader(widget.session, widget.session.backend.invitations);
  late final _withdrawal = Submission(widget.session);

  @override
  void initState() {
    super.initState();
    _refresh();
  }

  @override
  void dispose() {
    _members.dispose();
    _invitations.dispose();
    _withdrawal.dispose();
    super.dispose();
  }

  Future<void> _refresh() => Future.wait([_members.load(), _invitations.load()]);

  /// Reads everything again on the way back: a change without an answer may have worked.
  Future<void> _open(Widget screen) async {
    await Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => screen));
    if (mounted) await _refresh();
  }

  Future<void> _withdraw(api.Invitation invitation) async {
    final id = invitation.invitationId;
    await _withdrawal.send(id, (key) => widget.session.backend.revokeInvitation(id, key: key));
    if (mounted) await _invitations.load();
  }

  @override
  Widget build(BuildContext context) {
    final personal = widget.session.me?.tenant.kind == api.TenantKindEnum.INDIVIDUAL;
    return RefreshIndicator(
      onRefresh: _refresh,
      child: SingleChildScrollView(
        physics: const AlwaysScrollableScrollPhysics(),
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(personal ? Strings.personalWorkspace : Strings.peopleIntro),
            if (!personal) ...[
              const SizedBox(height: 16),
              FilledButton.icon(
                onPressed: () => _open(_InviteScreen(session: widget.session)),
                icon: const Icon(Icons.person_add_alt),
                label: const Text(Strings.inviteSomeone),
              ),
            ],
            LoaderCard<List<api.Member>>(
              title: Strings.members,
              loader: _members,
              builder: (context, members) => Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [for (final member in members) _member(context, member, changeable: !personal)],
              ),
            ),
            if (!personal)
              ListenableBuilder(
                listenable: _withdrawal,
                builder: (context, _) => LoaderCard<List<api.Invitation>>(
                  title: Strings.invitations,
                  loader: _invitations,
                  builder: (context, invitations) => Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      if (_withdrawal.failure != null) FailureView(failure: _withdrawal.failure!, compact: true),
                      if (invitations.isEmpty) const Text(Strings.noInvitations),
                      for (final invitation in invitations) _invitation(context, invitation),
                    ],
                  ),
                ),
              ),
          ],
        ),
      ),
    );
  }

  Widget _member(BuildContext context, api.Member member, {required bool changeable}) {
    final theme = Theme.of(context);
    final user = member.user;
    final self = user.userId == widget.session.me?.user.userId;
    final fixed = member.roles.any((role) => !_assignable.contains(role));
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 8),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Wrap(
            spacing: 8,
            runSpacing: 4,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              Text(user.displayName, style: const TextStyle(fontWeight: FontWeight.w600)),
              if (self) StatusChip(Strings.you, color: theme.colorScheme.primary),
            ],
          ),
          if (user.email case final email?) Text(email),
          Text(_roles(member.roles)),
          if (user.mfaEnrolled) const Text(Strings.twoStepOn) else const WarningNote(Strings.twoStepOff),
          Text(Strings.joined(member.joinedAt), style: theme.textTheme.bodySmall),
          // Nobody changes their own roles; another administrator has to.
          if (changeable && !self) ...[
            if (fixed) const Text(Strings.operatorRole),
            Wrap(
              children: [
                if (!fixed)
                  TextButton(
                    onPressed: () => _open(_RolesScreen(session: widget.session, member: member)),
                    child: const Text(Strings.changeRoles),
                  ),
                if (member.roles.any(_trading.contains))
                  TextButton(
                    onPressed: () => _open(_AccountsScreen(session: widget.session, member: member)),
                    child: const Text(Strings.accounts),
                  ),
                TextButton(
                  onPressed: () => _open(_RemoveScreen(session: widget.session, member: member)),
                  child: const Text(Strings.remove),
                ),
              ],
            ),
          ],
        ],
      ),
    );
  }

  Widget _invitation(BuildContext context, api.Invitation invitation) {
    final theme = Theme.of(context);
    final waiting = invitation.status == api.InvitationStatusEnum.PENDING;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 8),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(invitation.email, style: const TextStyle(fontWeight: FontWeight.w600)),
          Text(_roles(invitation.roles)),
          Text(Strings.validUntilTime(invitation.expiresAt), style: theme.textTheme.bodySmall),
          const SizedBox(height: 4),
          StatusChip(
            Strings.invitationStatus(invitation.status),
            color: waiting ? theme.colorScheme.primary : theme.colorScheme.outline,
          ),
          if (waiting)
            TextButton(
              onPressed: _withdrawal.busy ? null : () => _withdraw(invitation),
              child: const Text(Strings.withdraw),
            ),
        ],
      ),
    );
  }
}

/// The frame of every change to a person.
class _ChangeFrame extends StatelessWidget {
  const _ChangeFrame({required this.session, required this.title, required this.children});

  final SessionController session;
  final String title;
  final List<Widget> children;

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: Text(title),
      actions: [EmergencyStopAction(session: session)],
      bottom: const PreferredSize(preferredSize: Size.fromHeight(28), child: SimulatedBanner()),
    ),
    body: SafeArea(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(16),
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: children),
      ),
    ),
  );
}

class _RolePicker extends StatelessWidget {
  const _RolePicker({required this.value, required this.onChanged});

  final Set<api.Role> value;
  final ValueChanged<Set<api.Role>> onChanged;

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      for (final role in _assignable)
        CheckboxListTile(
          contentPadding: EdgeInsets.zero,
          controlAffinity: ListTileControlAffinity.leading,
          title: Text(Strings.role(role)),
          value: value.contains(role),
          onChanged: (on) => onChanged(on ?? false ? {...value, role} : ({...value}..remove(role))),
        ),
      Text(Strings.rolesNote, style: Theme.of(context).textTheme.bodySmall),
    ],
  );
}

class _InviteScreen extends StatefulWidget {
  const _InviteScreen({required this.session});

  final SessionController session;

  @override
  State<_InviteScreen> createState() => _InviteScreenState();
}

class _InviteScreenState extends State<_InviteScreen> {
  final _email = TextEditingController();
  late final _submission = Submission(widget.session);
  Set<api.Role> _chosen = {};
  api.InvitationIssued? _issued;
  bool _copied = false;

  @override
  void dispose() {
    _email.dispose();
    _submission.dispose();
    super.dispose();
  }

  Future<void> _send() async {
    final email = _email.text.trim();
    final issued = await _submission.send(
      '$email ${_sorted(_chosen)}',
      (key) => widget.session.backend.createInvitation(email, _chosen, key: key),
    );
    if (mounted && issued != null) setState(() => _issued = issued);
  }

  Future<void> _copy(String link) async {
    await Clipboard.setData(ClipboardData(text: link));
    if (mounted) setState(() => _copied = true);
  }

  @override
  Widget build(BuildContext context) {
    final issued = _issued;
    final lost = issued != null && issued.invitationToken.isEmpty;
    if (issued != null && !lost) {
      final site = Uri.parse(widget.session.backend.baseUrl).origin;
      final link = '$site/accept-invitation?token=${Uri.encodeQueryComponent(issued.invitationToken)}';
      return _ChangeFrame(
        session: widget.session,
        title: Strings.inviteSomeone,
        children: [
          Text(Strings.invitationReady(issued.invitation.email, issued.invitation.expiresAt)),
          const SizedBox(height: 16),
          const Text(Strings.invitationLink, style: TextStyle(fontWeight: FontWeight.w600)),
          SelectableText(link),
          const SizedBox(height: 16),
          OutlinedButton(onPressed: () => _copy(link), child: Text(_copied ? Strings.copied : Strings.copyLink)),
          FilledButton(onPressed: () => Navigator.of(context).pop(), child: const Text(Strings.done)),
        ],
      );
    }
    return _ChangeFrame(
      session: widget.session,
      title: Strings.inviteSomeone,
      children: [
        if (lost) const WarningNote(Strings.invitationLost),
        TextField(
          controller: _email,
          keyboardType: TextInputType.emailAddress,
          autocorrect: false,
          inputFormatters: [LengthLimitingTextInputFormatter(254)],
          decoration: const InputDecoration(labelText: Strings.email, border: OutlineInputBorder()),
        ),
        const SizedBox(height: 8),
        _RolePicker(value: _chosen, onChanged: (roles) => setState(() => _chosen = roles)),
        ListenableBuilder(
          listenable: _email,
          builder: (context, _) => StepUpButton(
            session: widget.session,
            submission: _submission,
            label: Strings.createInvitation,
            onSend: _email.text.contains('@') && _chosen.isNotEmpty ? _send : null,
          ),
        ),
      ],
    );
  }
}

class _RolesScreen extends StatefulWidget {
  const _RolesScreen({required this.session, required this.member});

  final SessionController session;
  final api.Member member;

  @override
  State<_RolesScreen> createState() => _RolesScreenState();
}

class _RolesScreenState extends State<_RolesScreen> {
  late final _submission = Submission(widget.session);
  late Set<api.Role> _chosen = widget.member.roles.toSet();

  @override
  void dispose() {
    _submission.dispose();
    super.dispose();
  }

  Future<void> _send() async {
    final saved = await _submission.send(
      _sorted(_chosen),
      (key) => widget.session.backend.replaceMemberRoles(widget.member.user.userId, _chosen, key: key),
    );
    if (mounted && saved != null) Navigator.of(context).pop();
  }

  @override
  Widget build(BuildContext context) => _ChangeFrame(
    session: widget.session,
    title: Strings.rolesOf(widget.member.user.displayName),
    children: [
      _RolePicker(value: _chosen, onChanged: (roles) => setState(() => _chosen = roles)),
      const SizedBox(height: 8),
      const Text(Strings.rolesSignOut),
      StepUpButton(
        session: widget.session,
        submission: _submission,
        label: Strings.saveRoles,
        onSend: _chosen.isEmpty ? null : _send,
      ),
    ],
  );
}

class _AccountsScreen extends StatefulWidget {
  const _AccountsScreen({required this.session, required this.member});

  final SessionController session;
  final api.Member member;

  @override
  State<_AccountsScreen> createState() => _AccountsScreenState();
}

class _AccountsScreenState extends State<_AccountsScreen> {
  late final _submission = Submission(widget.session);
  late final _accounts = Loader(widget.session, widget.session.backend.allAccounts);
  late final Set<String> _chosen = widget.member.accountIds.toSet();

  @override
  void initState() {
    super.initState();
    _accounts.load();
  }

  @override
  void dispose() {
    _submission.dispose();
    _accounts.dispose();
    super.dispose();
  }

  Future<void> _send(Set<String> accountIds) async {
    final saved = await _submission.send(
      _sorted(accountIds),
      (key) => widget.session.backend.replaceMemberAccounts(widget.member.user.userId, accountIds, key: key),
    );
    if (mounted && saved != null) Navigator.of(context).pop();
  }

  @override
  Widget build(BuildContext context) => _ChangeFrame(
    session: widget.session,
    title: Strings.accountsOf(widget.member.user.displayName),
    children: [
      LoaderCard<List<api.Account>>(
        title: Strings.accountsMayUse,
        loader: _accounts,
        builder: (context, accounts) {
          final open = accounts.where((account) => account.status != api.AccountStatusEnum.CLOSED).toList();
          if (open.isEmpty) return const Text(Strings.noAccounts);
          return Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              for (final account in open)
                CheckboxListTile(
                  contentPadding: EdgeInsets.zero,
                  controlAffinity: ListTileControlAffinity.leading,
                  title: Text(account.name),
                  subtitle: Text(Strings.accountKind(account.kind)),
                  value: _chosen.contains(account.accountId),
                  onChanged: (on) =>
                      setState(() => on ?? false ? _chosen.add(account.accountId) : _chosen.remove(account.accountId)),
                ),
              const Text(Strings.accountsSignOut),
              StepUpButton(
                session: widget.session,
                submission: _submission,
                label: Strings.saveAccounts,
                onSend: () => _send({
                  for (final account in open)
                    if (_chosen.contains(account.accountId)) account.accountId,
                }),
              ),
            ],
          );
        },
      ),
    ],
  );
}

class _RemoveScreen extends StatefulWidget {
  const _RemoveScreen({required this.session, required this.member});

  final SessionController session;
  final api.Member member;

  @override
  State<_RemoveScreen> createState() => _RemoveScreenState();
}

class _RemoveScreenState extends State<_RemoveScreen> {
  late final _submission = Submission(widget.session);

  @override
  void dispose() {
    _submission.dispose();
    super.dispose();
  }

  Future<void> _send() async {
    final id = widget.member.user.userId;
    final done = await _submission.send(id, (key) => widget.session.backend.removeMember(id, key: key));
    if (mounted && done != null) Navigator.of(context).pop();
  }

  @override
  Widget build(BuildContext context) {
    final name = widget.member.user.displayName;
    return _ChangeFrame(
      session: widget.session,
      title: Strings.removeTitle,
      children: [
        Text(Strings.removeDetail(name)),
        StepUpButton(
          session: widget.session,
          submission: _submission,
          label: Strings.removePerson(name),
          style: dangerButton(context),
          onSend: _send,
        ),
        TextButton(onPressed: () => Navigator.of(context).pop(), child: const Text(Strings.keep)),
      ],
    );
  }
}
