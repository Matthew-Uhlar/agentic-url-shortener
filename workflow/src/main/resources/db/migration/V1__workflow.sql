-- Workflow state for the orchestration core.
--
-- The Java engine enforces every rule below, and the database enforces them a
-- second time, so a bug in one layer (or a hand-written SQL statement) cannot
-- skip a gate: illegal state jumps, promotion without both approvals, approvals
-- bound to different digests, and edits to the audit trail are all refused here.

create table workflow_run (
    id                  uuid primary key,
    scenario            text        not null,
    requirement_text    text        not null,
    requirement_sha256  char(64)    not null,
    fixture_path        text        not null,
    worker              text        not null,  -- identity that authored the candidate; can never approve it
    state               text        not null default 'RECEIVED',
    version             bigint      not null default 0,
    plan                jsonb,
    proposal_sha256     char(64),
    patch_sha256        char(64),
    candidate_sha256    char(64),
    evidence_sha256     char(64),
    base_commit         text,
    candidate_commit    text,
    failure_reason      text,
    lease_owner         text,
    lease_until         timestamptz,
    created_at          timestamptz not null default now(),
    updated_at          timestamptz not null default now(),
    constraint workflow_run_state check (state in (
        'RECEIVED', 'PLANNED', 'PROPOSED', 'VERIFIED', 'AWAITING_TECHNICAL_REVIEW',
        'AWAITING_OWNER_APPROVAL', 'APPROVED', 'PROMOTED', 'REJECTED', 'FAILED')),
    constraint workflow_run_worker check (worker = lower(btrim(worker)) and worker <> '')
);

-- One row per attempt at a step. A step is started (intent recorded) before its
-- side effect and finished afterwards; a STARTED row with no finish is exactly the
-- "crashed mid-step" case that recovery reconciles.
create table step_execution (
    run_id        uuid        not null references workflow_run (id),
    step          text        not null check (step in ('PLAN', 'PROPOSE', 'VERIFY', 'STAGE', 'PROMOTE')),
    attempt       int         not null check (attempt between 1 and 10),
    status        text        not null check (status in ('STARTED', 'SUCCEEDED', 'FAILED', 'BLOCKED')),
    recovered     boolean     not null default false,
    output        jsonb,
    output_sha256 char(64),
    started_at    timestamptz not null default now(),
    finished_at   timestamptz,
    primary key (run_id, step, attempt)
);
create unique index step_execution_one_success on step_execution (run_id, step) where status = 'SUCCEEDED';

create table approval (
    id                 bigserial   primary key,
    run_id             uuid        not null references workflow_run (id),
    role               text        not null check (role in ('TECHNICAL', 'OWNER')),
    approver           text        not null check (approver = lower(btrim(approver)) and approver <> ''),
    decision           text        not null check (decision in ('APPROVE', 'REJECT')),
    requirement_sha256 char(64)    not null,
    patch_sha256       char(64)    not null,
    candidate_sha256   char(64)    not null,
    evidence_sha256    char(64)    not null,
    candidate_commit   text        not null,
    decided_at         timestamptz not null default clock_timestamp(),
    unique (run_id, role)
);

-- Who may hold each approval role. Seeded here and changed only by a reviewed
-- migration, never by the runner or the CLI. The insert trigger on approval checks it.
create table authorized_approver (
    approver text not null check (approver = lower(btrim(approver)) and approver <> ''),
    role     text not null check (role in ('TECHNICAL', 'OWNER')),
    primary key (approver, role)
);
insert into authorized_approver (approver, role) values ('codex', 'TECHNICAL'), ('legacy-owner', 'OWNER');
create function one_role_per_approver() returns trigger language plpgsql as $$
begin
    if exists (select 1 from authorized_approver where approver = new.approver and role <> new.role) then
        raise exception '% cannot hold both approval roles', new.approver;
    end if;
    return new;
end $$;
create trigger authorized_approver_one_role before insert or update on authorized_approver
    for each row execute function one_role_per_approver();

create table promotion (
    run_id           uuid        primary key references workflow_run (id),
    target_ref       text        not null,
    previous_commit  text        not null,
    candidate_commit text        not null,
    candidate_sha256 char(64)    not null,
    evidence_sha256  char(64)    not null,
    promoted_at      timestamptz not null default now()
);

create table workflow_event (
    id         bigserial   primary key,
    run_id     uuid        references workflow_run (id),
    at         timestamptz not null default clock_timestamp(),
    actor      text        not null,
    kind       text        not null,
    from_state text,
    to_state   text,
    detail     jsonb
);
create index workflow_event_run on workflow_event (run_id, id);

-- Audit rows are append-only.
create function refuse_change() returns trigger language plpgsql as $$
begin
    raise exception '% is append-only', tg_table_name;
end $$;
create trigger approval_append_only before update or delete or truncate on approval
    for each statement execute function refuse_change();
create trigger event_append_only before update or delete or truncate on workflow_event
    for each statement execute function refuse_change();
create trigger promotion_append_only before update or delete or truncate on promotion
    for each statement execute function refuse_change();

-- Legal transitions, and the approval rows each gate needs.
create function check_transition() returns trigger language plpgsql as $$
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
        if not found or owner.decision <> 'APPROVE' or not approval_matches(owner, new)
           or owner.decided_at <= tech.decided_at or owner.approver = tech.approver then
            raise exception 'run % has no matching owner approval after the technical review', old.id;
        end if;
    end if;
    if new.state = 'PROMOTED' and not exists (select 1 from promotion where run_id = new.id) then
        raise exception 'run % has no promotion record', old.id;
    end if;
    return new;
end $$;

create function approval_matches(a approval, r workflow_run) returns boolean language sql stable as $$
    select a.requirement_sha256 = r.requirement_sha256
       and a.patch_sha256 = r.patch_sha256
       and a.candidate_sha256 = r.candidate_sha256
       and a.evidence_sha256 = r.evidence_sha256
       and a.candidate_commit = r.candidate_commit
       and a.approver <> r.worker
       and exists (select 1 from authorized_approver z where z.approver = a.approver and z.role = a.role)
$$;

-- check_transition references approval_matches, so create the trigger last.
create trigger workflow_run_transition before update on workflow_run
    for each row execute function check_transition();

-- A promotion row needs both approvals, bound to the run's exact digests.
create function check_promotion() returns trigger language plpgsql as $$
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
    if (select count(*) from approval a
         where a.run_id = r.id and a.decision = 'APPROVE' and approval_matches(a, r)) <> 2 then
        raise exception 'run % lacks two matching approvals', new.run_id;
    end if;
    return new;
end $$;
create trigger promotion_requires_approvals before insert on promotion
    for each row execute function check_promotion();

-- An approval row is accepted only at its gate, from someone other than the worker,
-- for exactly the run's current digests. Authority (who may hold each role) is
-- checked by ApprovalGate against the operator's configuration.
create function check_approval() returns trigger language plpgsql as $$
declare
    r workflow_run%rowtype;
begin
    select * into r from workflow_run where id = new.run_id for update;
    if (new.role = 'TECHNICAL' and r.state <> 'AWAITING_TECHNICAL_REVIEW')
       or (new.role = 'OWNER' and r.state <> 'AWAITING_OWNER_APPROVAL') then
        raise exception '% approval for run % is not accepted in state %', new.role, r.id, r.state;
    end if;
    if not approval_matches(new, r) then
        raise exception 'approval for run % does not match its digests, comes from its worker or from an unauthorized approver', r.id;
    end if;
    new.decided_at := clock_timestamp();  -- never caller-supplied
    if new.role = 'OWNER' and not exists (select 1 from approval t where t.run_id = r.id and t.role = 'TECHNICAL'
            and t.decision = 'APPROVE' and t.approver <> new.approver) then
        raise exception 'owner approval for run % needs a technical approval from someone else first', r.id;
    end if;
    return new;
end $$;
create trigger approval_at_gate before insert on approval
    for each row execute function check_approval();

-- The requirement digest is computed by the database from the text, not trusted from the caller.
create function check_new_run() returns trigger language plpgsql as $$
begin
    if new.requirement_sha256 <> encode(sha256(convert_to(new.requirement_text, 'UTF8')), 'hex') then
        raise exception 'requirement_sha256 does not match requirement_text';
    end if;
    if new.state <> 'RECEIVED' or new.plan is not null or new.candidate_sha256 is not null then
        raise exception 'runs start empty in RECEIVED';
    end if;
    return new;
end $$;
create trigger workflow_run_insert before insert on workflow_run
    for each row execute function check_new_run();

-- A step attempt is closed once and then never edited or deleted.
create function check_step_update() returns trigger language plpgsql as $$
begin
    if tg_op = 'DELETE' or old.status <> 'STARTED' or new.run_id <> old.run_id or new.step <> old.step
       or new.attempt <> old.attempt or new.started_at <> old.started_at then
        raise exception 'step_execution rows are closed once and never rewritten';
    end if;
    return new;
end $$;
create trigger step_execution_close_once before update or delete on step_execution
    for each row execute function check_step_update();
create trigger step_execution_no_truncate before truncate on step_execution
    for each statement execute function refuse_change();
