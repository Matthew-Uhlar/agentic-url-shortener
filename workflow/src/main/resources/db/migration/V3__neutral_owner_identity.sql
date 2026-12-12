-- Introduce the neutral owner identity 'owner' without rewriting history.
--
-- V1 is already applied on existing databases and stays byte-for-byte as released;
-- this forward migration changes the owner instead. V1 seeded exactly one OWNER row.
-- That row is found here by its role, never by its value, and is retired rather than
-- deleted:
--   * Approval rows recorded under the former identity are untouched (the approval
--     table is append-only), and the retired row keeps them valid for approval_matches,
--     so a run approved before this migration can still move to PROMOTED.
--   * A retired identity can record no new approval (trigger below). A run that was
--     still waiting for the owner before this migration is approved as 'owner'.
-- See HANDOFF.md ("Owner identity upgrade") for the operator view.

alter table authorized_approver add column retired_at timestamptz;

update authorized_approver
   set retired_at = clock_timestamp()
 where role = 'OWNER' and approver <> 'owner' and retired_at is null;

insert into authorized_approver (approver, role) values ('owner', 'OWNER')
    on conflict (approver, role) do nothing;

-- New approvals come only from identities that are not retired. Historical approvals
-- are not re-checked against this rule; their rows predate the retirement.
create function require_active_approver() returns trigger language plpgsql as $$
begin
    if not exists (select 1 from authorized_approver z
                    where z.approver = new.approver and z.role = new.role and z.retired_at is null) then
        raise exception '% is not an active % approver', new.approver, new.role;
    end if;
    return new;
end $$;
create trigger approval_from_active_approver before insert on approval
    for each row execute function require_active_approver();

-- Retirement is one-way and its time is fixed: a retired identity cannot be revived,
-- and its retirement cannot be moved to cover a later approval.
create function keep_retirement() returns trigger language plpgsql as $$
begin
    if old.retired_at is not null and new.retired_at is distinct from old.retired_at then
        raise exception 'approver retirement is permanent';
    end if;
    return new;
end $$;
create trigger authorized_approver_keep_retirement before update on authorized_approver
    for each row execute function keep_retirement();
