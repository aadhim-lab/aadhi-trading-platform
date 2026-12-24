-- A tester's invitation can only be accepted together with the beta notice (ADR 0045).
ALTER TABLE invitations ADD COLUMN notice_required boolean NOT NULL DEFAULT false;
