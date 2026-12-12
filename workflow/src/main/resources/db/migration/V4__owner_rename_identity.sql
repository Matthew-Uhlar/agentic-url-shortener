-- Scope V3's owner rename to the identity it renamed, and compare people, not labels.
--
-- V3 introduced the label 'owner' for the person V1 seeded as owner, and retired every other
-- OWNER row as well. Two consequences are corrected here:
--   * Self-approval and "owner differs from technical reviewer" compared labels, so the same
--     person could approve their own pre-upgrade work under the new label. Labels now resolve
--     to a person through identity_alias; every comparison uses person_of().
--   * Owners other than the V1 seed lost their authority in V3. Those V3 retired are restored;
--     the seed, and any owner retired on purpose after V3, stay retired.
-- The V1 seed is matched by the SHA-256 of its label, so the former label is not repeated here.
-- No approval row is rewritten. See HANDOFF.md ("Owner identity upgrade").

create table identity_alias (
    label       text        primary key check (label = lower(btrim(label)) and label <> ''),
    person      text        not null check (person = lower(btrim(person)) and person <> ''),
    recorded_at timestamptz not null default clock_timestamp()
);
-- Changed only by a reviewed migration that adds a row; an alias is never edited or removed.
create trigger identity_alias_append_only before update or delete or truncate on identity_alias
    for each statement execute function refuse_change();

-- The person behind a label: its alias target, or the label itself.
create function person_of(label text) returns text language sql stable as $$
    select case when encode(sha256(convert_to($1, 'UTF8')), 'hex') = 'c544b7077694293a5b3f6e43e05d474a0fb823a2a9897fab282f7a512714c1ad'
                then 'owner' else coalesce((select a.person from identity_alias a where a.label = $1), $1) end
$$;

-- The former label is aliased wherever it appears, not only on the allow list: work it authored
-- must stay unapprovable under the new label even if its allow-list row is gone (fail closed).
insert into identity_alias (label, person)
select distinct label, 'owner' from (
        select approver as label from authorized_approver
        union select approver from approval
        union select worker from workflow_run) labels
 where label <> 'owner'
   and encode(sha256(convert_to(label, 'UTF8')), 'hex') = 'c544b7077694293a5b3f6e43e05d474a0fb823a2a9897fab282f7a512714c1ad';

-- Give back the authority V3 removed from any other owner. Retirement stays one-way for
-- everything else; this is the only reviewed exception, made before any such row could
-- have mattered (V3 left them with no way to approve).
-- Only rows V3 itself retired are restored: they were written by V3's transaction (the same xmin
-- as the retired seed row) within a moment of the seed. An owner retired on purpose after V3 has
-- another writer and stays retired. With no retired seed row there is no such evidence, and
-- nothing is restored. A bulk rewrite can give unrelated retirements the same xmin. Require
-- that xmin to match the approval trigger created by V3 and differ from its earlier gate.
-- If a logical restore or grouped installation obscures their history, keep the retirements.
alter table authorized_approver disable trigger authorized_approver_keep_retirement;
update authorized_approver z set retired_at = null
 where z.role = 'OWNER' and z.retired_at is not null
   and z.approver not in (select label from identity_alias)
   and exists (select 1 from authorized_approver s
                where s.role = 'OWNER' and s.retired_at is not null
                  and encode(sha256(convert_to(s.approver, 'UTF8')), 'hex') = 'c544b7077694293a5b3f6e43e05d474a0fb823a2a9897fab282f7a512714c1ad'
                  and s.xmin = z.xmin
                  and exists (
                      select 1 from pg_catalog.pg_trigger v3, pg_catalog.pg_trigger earlier
                       where v3.tgrelid = 'approval'::regclass and v3.tgname = 'approval_from_active_approver'
                         and earlier.tgrelid = v3.tgrelid and earlier.tgname = 'approval_at_gate'
                         and v3.xmin = s.xmin and earlier.xmin <> v3.xmin)
                  and z.retired_at between s.retired_at - interval '1 minute' and s.retired_at + interval '1 minute');
alter table authorized_approver enable trigger authorized_approver_keep_retirement;

-- An allow-list row that is retired, has approvals, or is either side of an alias is a
-- permanent record: it cannot be deleted or have its identity changed (so a promotion can
-- always find it, and a retired label cannot come back as an active one).
create function keep_approver_record() returns trigger language plpgsql as $$
begin
    if tg_op <> 'DELETE' and new.retired_at is null
       and encode(sha256(convert_to(new.approver, 'UTF8')), 'hex') = 'c544b7077694293a5b3f6e43e05d474a0fb823a2a9897fab282f7a512714c1ad' then
        raise exception 'the former owner identity is retired';
    end if;
    if tg_op = 'INSERT' then return new; end if;
    if (tg_op = 'DELETE' or new.approver <> old.approver or new.role <> old.role)
       and (old.retired_at is not null or old.approver = 'owner' or person_of(old.approver) <> old.approver
            or exists (select 1 from approval a where a.approver = old.approver and a.role = old.role)
            or exists (select 1 from identity_alias i where i.label = old.approver or i.person = old.approver)) then
        raise exception 'approver % is a permanent record', old.approver;
    end if;
    return case when tg_op = 'DELETE' then old else new end;
end $$;
create trigger authorized_approver_keep_record before insert or update or delete on authorized_approver
    for each row execute function keep_approver_record();
create trigger authorized_approver_no_truncate before truncate on authorized_approver
    for each statement execute function refuse_change();

-- Protect the first approval against a concurrent delete or relabel. Older orphaned audit
-- rows remain readable but cannot authorize promotion. New references are always enforced.
alter table approval add constraint approval_authority_fk foreign key (approver, role)
    references authorized_approver (approver, role) not valid;

-- The active configured label required to honor an approval; NULL means ineligible.
create function approval_authority(a approval) returns text language sql stable as $$
    select case when z.retired_at is null then z.approver else successor.approver end
      from authorized_approver z
      left join authorized_approver successor on successor.approver = person_of(z.approver)
           and successor.approver <> z.approver and successor.role = z.role and successor.retired_at is null
           and a.decided_at < z.retired_at
     where z.approver = a.approver and z.role = a.role
$$;

-- Same rules as V1, comparing people. A retired identity's approval counts only if it was
-- recorded before the retirement.
create or replace function approval_matches(a approval, r workflow_run) returns boolean language sql stable as $$
    select a.requirement_sha256 = r.requirement_sha256
       and a.patch_sha256 = r.patch_sha256
       and a.candidate_sha256 = r.candidate_sha256
       and a.evidence_sha256 = r.evidence_sha256
       and a.candidate_commit = r.candidate_commit
       and person_of(a.approver) <> person_of(r.worker)
       and approval_authority(a) is not null
$$;

-- Shared by pre-publication checks and the write-side transition.
create function ordered_approvals(t approval, o approval, r workflow_run) returns boolean language sql stable as $$
    select t.run_id = r.id and o.run_id = r.id and t.role = 'TECHNICAL' and o.role = 'OWNER'
       and t.decision = 'APPROVE' and o.decision = 'APPROVE'
       and t.decided_at < o.decided_at and person_of(t.approver) <> person_of(o.approver)
       and approval_matches(t, r) and approval_matches(o, r)
$$;

create or replace function check_promotion() returns trigger language plpgsql as $$
declare
    r workflow_run%rowtype;
begin
    select * into r from workflow_run where id = new.run_id for update;
    if r.state <> 'APPROVED' then
        raise exception 'run % is %, not APPROVED', new.run_id, r.state;
    end if;
    if new.candidate_commit <> r.candidate_commit or new.candidate_sha256 <> r.candidate_sha256
       or new.evidence_sha256 <> r.evidence_sha256 or new.previous_commit <> r.base_commit
       or new.target_ref <> 'refs/heads/main' then
        raise exception 'promotion of run % does not match its approved digests', new.run_id;
    end if;
    if not exists (select 1 from approval t join approval o on t.run_id = o.run_id
                    where t.run_id = r.id and ordered_approvals(t, o, r)) then
        raise exception 'run % lacks two matching approvals', new.run_id;
    end if;
    return new;
end $$;

create or replace function check_transition() returns trigger language plpgsql as $$
declare
    tech approval%rowtype;
    owner approval%rowtype;
begin
    -- Identity of the run never changes; every bound value is write-once.
    if new.id <> old.id or new.scenario <> old.scenario or new.requirement_text <> old.requirement_text
       or new.requirement_sha256 <> old.requirement_sha256 or new.fixture_path <> old.fixture_path
       or new.worker <> old.worker or new.created_at <> old.created_at then
        raise exception 'run % identity columns are immutable', old.id;
    end if;
    if (old.plan is not null and new.plan is distinct from old.plan)
       or (old.proposal_sha256 is not null and new.proposal_sha256 is distinct from old.proposal_sha256)
       or (old.patch_sha256 is not null and new.patch_sha256 is distinct from old.patch_sha256)
       or (old.candidate_sha256 is not null and new.candidate_sha256 is distinct from old.candidate_sha256)
       or (old.evidence_sha256 is not null and new.evidence_sha256 is distinct from old.evidence_sha256)
       or (old.base_commit is not null and new.base_commit is distinct from old.base_commit)
       or (old.candidate_commit is not null and new.candidate_commit is distinct from old.candidate_commit) then
        raise exception 'run % bound values are write-once', old.id;
    end if;
    new.version := old.version + 1;
    new.updated_at := now();
    if old.state = new.state then
        return new;
    end if;
    if new.state = 'FAILED' and old.state not in ('PROMOTED', 'REJECTED') then
        return new;
    end if;
    if (old.state, new.state) not in (
        ('RECEIVED', 'PLANNED'), ('PLANNED', 'PROPOSED'), ('PROPOSED', 'VERIFIED'),
        ('PROPOSED', 'REJECTED'), ('VERIFIED', 'AWAITING_TECHNICAL_REVIEW'),
        ('AWAITING_TECHNICAL_REVIEW', 'AWAITING_OWNER_APPROVAL'), ('AWAITING_TECHNICAL_REVIEW', 'REJECTED'),
        ('AWAITING_OWNER_APPROVAL', 'APPROVED'), ('AWAITING_OWNER_APPROVAL', 'REJECTED'),
        ('APPROVED', 'PROMOTED')) then
        raise exception 'illegal transition % -> % for run %', old.state, new.state, old.id;
    end if;
    if new.state = 'AWAITING_TECHNICAL_REVIEW' and (new.candidate_sha256 is null or new.evidence_sha256 is null
            or new.patch_sha256 is null or new.candidate_commit is null) then
        raise exception 'run % cannot await review without bound digests', old.id;
    end if;
    if new.state in ('AWAITING_OWNER_APPROVAL', 'APPROVED', 'PROMOTED') then
        select * into tech from approval where run_id = new.id and role = 'TECHNICAL';
        if not found or tech.decision <> 'APPROVE' or not approval_matches(tech, new) then
            raise exception 'run % has no matching technical approval', old.id;
        end if;
    end if;
    if new.state in ('APPROVED', 'PROMOTED') then
        select * into owner from approval where run_id = new.id and role = 'OWNER';
        if not found or not ordered_approvals(tech, owner, new) then
            raise exception 'run % has no matching owner approval after the technical review', old.id;
        end if;
    end if;
    if new.state = 'PROMOTED' and not exists (select 1 from promotion where run_id = new.id) then
        raise exception 'run % has no promotion record', old.id;
    end if;
    return new;
end $$;

create or replace function check_approval() returns trigger language plpgsql as $$
declare
    r workflow_run%rowtype;
begin
    select * into r from workflow_run where id = new.run_id for update;
    if (new.role = 'TECHNICAL' and r.state <> 'AWAITING_TECHNICAL_REVIEW')
       or (new.role = 'OWNER' and r.state <> 'AWAITING_OWNER_APPROVAL') then
        raise exception '% approval for run % is not accepted in state %', new.role, r.id, r.state;
    end if;
    new.decided_at := clock_timestamp();  -- never caller-supplied
    if not approval_matches(new, r) then
        raise exception 'approval for run % does not match its digests, comes from its worker or from an unauthorized approver', r.id;
    end if;
    if new.role = 'OWNER' and not exists (select 1 from approval t where t.run_id = r.id and t.role = 'TECHNICAL'
            and t.decision = 'APPROVE' and person_of(t.approver) <> person_of(new.approver)) then
        raise exception 'owner approval for run % needs a technical approval from someone else first', r.id;
    end if;
    return new;
end $$;
