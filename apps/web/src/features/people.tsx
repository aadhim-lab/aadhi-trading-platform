"use client";

import type { Schemas } from "@aadhi/contracts";
import { UserPlus } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { DataList, type Column } from "@/components/ui/data-list";
import { Dialog } from "@/components/ui/dialog";
import { CheckboxField, TextField } from "@/components/ui/field";
import { PageHeader } from "@/components/ui/page";
import { Empty, Failure, FormError, Loading } from "@/components/ui/states";
import { useIdempotencyKey } from "@/lib/api";
import { ROLE, copy } from "@/lib/copy";
import { formatDateTime } from "@/lib/format";
import {
  useCreateInvitation,
  useInvitations,
  useMe,
  useMembers,
  useRemoveMember,
  useReplaceMemberRoles,
  useRevokeInvitation,
} from "@/lib/queries";
import { StepUpPrompt, needsStepUp } from "./step-up";

type Role = Schemas["Role"];
type Member = Schemas["Member"];
type Invitation = Schemas["Invitation"];

/** Roles a workspace admin can give. The platform operator's role and the personal-workspace role are not among them. */
const ASSIGNABLE: readonly Role[] = [
  "TENANT_ADMIN",
  "RESEARCHER",
  "PORTFOLIO_MANAGER",
  "TRADER_OPERATOR",
  "RISK_OFFICER",
  "COMPLIANCE_OFFICER",
  "STRATEGY_PUBLISHER",
];

const INVITATION_STATUS: Record<Invitation["status"], string> = {
  PENDING: "Waiting",
  ACCEPTED: "Accepted",
  REVOKED: "Withdrawn",
  EXPIRED: "Expired",
};

function RoleBadges({ roles }: { roles: readonly Role[] }) {
  return (
    <span className="flex flex-wrap gap-1">
      {roles.map((role) => (
        <Badge key={role}>{ROLE[role]}</Badge>
      ))}
    </span>
  );
}

function RolePicker({ value, onChange }: { value: readonly Role[]; onChange: (roles: Role[]) => void }) {
  return (
    <fieldset className="space-y-2">
      <legend className="mb-1 text-sm font-medium">Roles</legend>
      {ASSIGNABLE.map((role) => (
        <CheckboxField
          key={role}
          label={ROLE[role]}
          checked={value.includes(role)}
          onChange={(event) =>
            onChange(event.target.checked ? [...value, role] : value.filter((item) => item !== role))
          }
        />
      ))}
      <p className="text-xs text-fg-muted">
        Some roles cannot be held together, so that nobody approves their own work. The server checks this.
      </p>
    </fieldset>
  );
}

export function PeopleScreen() {
  const me = useMe();
  const members = useMembers();
  const invitations = useInvitations();
  const [inviting, setInviting] = useState(false);
  const [editing, setEditing] = useState<Member | null>(null);
  const [removing, setRemoving] = useState<Member | null>(null);
  const revoke = useRevokeInvitation();
  const { keyFor } = useIdempotencyKey();
  const myId = me.data?.user.user_id;

  const memberColumns: ReadonlyArray<Column<Member>> = [
    {
      key: "name",
      header: "Person",
      primary: true,
      cell: (member) => (
        <span className="flex flex-wrap items-center gap-2">
          <span className="font-medium">{member.user.display_name}</span>
          {member.user.user_id === myId ? <Badge tone="accent">You</Badge> : null}
        </span>
      ),
    },
    { key: "email", header: "Email", cell: (member) => <span className="break-all">{member.user.email ?? ""}</span> },
    { key: "roles", header: "Roles", cell: (member) => <RoleBadges roles={member.roles} /> },
    {
      key: "mfa",
      header: "Two-step sign-in",
      cell: (member) => (
        <Badge tone={member.user.mfa_enrolled ? "positive" : "warning"}>{member.user.mfa_enrolled ? "On" : "Not set up"}</Badge>
      ),
    },
    { key: "joined", header: "Joined", cell: (member) => <span className="num">{formatDateTime(member.joined_at)}</span> },
    {
      key: "actions",
      header: "",
      cell: (member) => (
        <span className="flex justify-end gap-2">
          <Button size="sm" onClick={() => setEditing(member)} aria-label={`Change roles of ${member.user.display_name}`}>
            Roles
          </Button>
          {member.user.user_id === myId ? null : (
            <Button size="sm" onClick={() => setRemoving(member)} aria-label={`Remove ${member.user.display_name}`}>
              Remove
            </Button>
          )}
        </span>
      ),
    },
  ];

  const invitationColumns: ReadonlyArray<Column<Invitation>> = [
    { key: "email", header: "Email", primary: true, cell: (invitation) => <span className="break-all font-medium">{invitation.email}</span> },
    { key: "roles", header: "Roles", cell: (invitation) => <RoleBadges roles={invitation.roles} /> },
    {
      key: "status",
      header: "Status",
      cell: (invitation) => <Badge tone={invitation.status === "PENDING" ? "accent" : "neutral"}>{INVITATION_STATUS[invitation.status]}</Badge>,
    },
    { key: "expires", header: "Valid until", cell: (invitation) => <span className="num">{formatDateTime(invitation.expires_at)}</span> },
    {
      key: "actions",
      header: "",
      cell: (invitation) =>
        invitation.status === "PENDING" ? (
          <Button
            size="sm"
            busy={revoke.isPending && revoke.variables?.invitationId === invitation.invitation_id}
            onClick={() =>
              revoke.mutate({ invitationId: invitation.invitation_id, key: keyFor({ revoke: invitation.invitation_id }) })
            }
            aria-label={`Withdraw the invitation for ${invitation.email}`}
          >
            Withdraw
          </Button>
        ) : null,
    },
  ];

  return (
    <>
      <PageHeader
        title={copy.people}
        actions={
          <Button variant="primary" onClick={() => setInviting(true)} icon={<UserPlus aria-hidden="true" className="size-4" />}>
            Invite someone
          </Button>
        }
      >
        Who can use this workspace and what each person may do. A workspace admin has no right to trade by that role alone.
      </PageHeader>
      <div className="space-y-4">
        <Card title="Members" flush>
          {members.isPending ? (
            <Loading label="Loading members" />
          ) : members.isError ? (
            <Failure error={members.error} onRetry={() => void members.refetch()} what="members" />
          ) : (
            <DataList caption="Members" columns={memberColumns} rows={members.data} rowKey={(member) => member.user.user_id} />
          )}
        </Card>
        <Card title="Invitations" flush>
          {invitations.isPending ? (
            <Loading label="Loading invitations" />
          ) : invitations.isError ? (
            <Failure error={invitations.error} onRetry={() => void invitations.refetch()} what="invitations" />
          ) : invitations.data.length === 0 ? (
            <Empty title="No invitations" />
          ) : (
            <DataList
              caption="Invitations"
              columns={invitationColumns}
              rows={invitations.data}
              rowKey={(invitation) => invitation.invitation_id}
            />
          )}
          {revoke.error ? (
            <div className="p-4">
              <FormError error={revoke.error} />
            </div>
          ) : null}
        </Card>
      </div>

      <Dialog open={inviting} onClose={() => setInviting(false)} title="Invite someone">
        <InviteForm onDone={() => setInviting(false)} />
      </Dialog>
      <Dialog open={editing !== null} onClose={() => setEditing(null)} title={editing ? `Roles of ${editing.user.display_name}` : ""}>
        {editing ? <RolesForm member={editing} onDone={() => setEditing(null)} /> : null}
      </Dialog>
      <Dialog open={removing !== null} onClose={() => setRemoving(null)} title="Remove from workspace" tone="danger">
        {removing ? <RemoveForm member={removing} onDone={() => setRemoving(null)} /> : null}
      </Dialog>
    </>
  );
}

function InviteForm({ onDone }: { onDone: () => void }) {
  const [email, setEmail] = useState("");
  const [roles, setRoles] = useState<Role[]>([]);
  const [copied, setCopied] = useState(false);
  const invite = useCreateInvitation();
  const { keyFor, reset } = useIdempotencyKey();

  const send = () => {
    const body: Schemas["InvitationCreate"] = { email: email.trim(), roles };
    invite.mutate({ body, key: keyFor(body) }, { onSuccess: reset });
  };

  if (invite.data) {
    const link = `${window.location.origin}/accept-invitation?token=${encodeURIComponent(invite.data.invitation_token)}`;
    return (
      <div className="space-y-4">
        <p role="status" className="text-sm">
          Invitation created for <span className="font-medium">{invite.data.invitation.email}</span>. Send them this
          link privately. It is shown only now and works once, until {formatDateTime(invite.data.invitation.expires_at)}.
        </p>
        <TextField label="Invitation link" readOnly value={link} onFocus={(event) => event.target.select()} />
        <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <Button
            onClick={() => {
              void navigator.clipboard?.writeText(link).then(() => setCopied(true));
            }}
          >
            {copied ? "Copied" : "Copy link"}
          </Button>
          <Button variant="primary" onClick={onDone}>
            Done
          </Button>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <form
        id="invite-form"
        className="space-y-4"
        onSubmit={(event: FormEvent) => {
          event.preventDefault();
          send();
        }}
      >
        <TextField label="Email" type="email" autoComplete="off" required maxLength={254} value={email} onChange={(event) => setEmail(event.target.value)} />
        <RolePicker value={roles} onChange={setRoles} />
      </form>
      {needsStepUp(invite.error) ? <StepUpPrompt onConfirmed={send} /> : <FormError error={invite.error} />}
      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button onClick={onDone}>Cancel</Button>
        <Button type="submit" form="invite-form" variant="primary" busy={invite.isPending} disabled={email.trim() === "" || roles.length === 0}>
          Create invitation
        </Button>
      </div>
    </div>
  );
}

function RolesForm({ member, onDone }: { member: Member; onDone: () => void }) {
  const [roles, setRoles] = useState<Role[]>(member.roles.filter((role) => ASSIGNABLE.includes(role)));
  const replace = useReplaceMemberRoles();
  const { keyFor, reset } = useIdempotencyKey();

  const send = () => {
    const body: Schemas["MemberRolesReplace"] = { roles };
    replace.mutate(
      { userId: member.user.user_id, body, key: keyFor(body) },
      {
        onSuccess() {
          reset();
          onDone();
        },
      },
    );
  };

  return (
    <div className="space-y-4">
      <form
        id="roles-form"
        onSubmit={(event: FormEvent) => {
          event.preventDefault();
          send();
        }}
      >
        <RolePicker value={roles} onChange={setRoles} />
      </form>
      {needsStepUp(replace.error) ? <StepUpPrompt onConfirmed={send} /> : <FormError error={replace.error} />}
      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button onClick={onDone}>Cancel</Button>
        <Button type="submit" form="roles-form" variant="primary" busy={replace.isPending} disabled={roles.length === 0}>
          Save roles
        </Button>
      </div>
    </div>
  );
}

function RemoveForm({ member, onDone }: { member: Member; onDone: () => void }) {
  const remove = useRemoveMember();
  const { keyFor, reset } = useIdempotencyKey();

  const send = () =>
    remove.mutate(
      { userId: member.user.user_id, key: keyFor({ remove: member.user.user_id }) },
      {
        onSuccess() {
          reset();
          onDone();
        },
      },
    );

  return (
    <div className="space-y-4">
      <p className="text-sm">
        {member.user.display_name} will be signed out everywhere and lose access to this workspace. Bots and orders
        are not changed by this.
      </p>
      {needsStepUp(remove.error) ? <StepUpPrompt onConfirmed={send} /> : <FormError error={remove.error} />}
      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <Button onClick={onDone}>Keep</Button>
        <Button variant="danger" busy={remove.isPending} onClick={send}>
          Remove {member.user.display_name}
        </Button>
      </div>
    </div>
  );
}
