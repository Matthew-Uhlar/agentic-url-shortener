-- Task graph, re-planning, safe-stop, rollback and reliability metrics.
--
-- A run now executes a dependency graph of tasks across the delivery stages
-- (requirements, design, implementation, testing, documentation, release readiness,
-- release). The run's state is the coarse view a person acts on; task rows hold the
-- detail. Every rule from V1/V2 still holds, now per plan revision: a re-plan starts a
-- new revision, clears the bound digests, and makes every earlier approval stale
-- because approvals carry the revision they were given for.

-- Cutover guard (Codex review of PR 20): runs of the V1 linear pipeline are not migrated into the
-- graph. Refuse to upgrade while any of them is still in progress; drain them with the PR 13 runner
-- (or retire them explicitly) first. Finished runs, their approvals and their audit rows are kept.
do $$
declare
    active text;
begin
    select string_agg(id || ' (' || state || ')', ', ') into active from workflow_run
     where state not in ('PROMOTED', 'REJECTED', 'FAILED');
    if active is not null then
        raise exception 'V3 cutover refused: V1 runs still in progress: %. Drain or retire them first.', active;
    end if;
end $$;

-- Approvals recorded before the graph were typed demo approvals; keep them visibly marked.
alter table approval add column provenance text not null default 'typed-demo-v1';
alter table approval alter column provenance set default 'typed-demo';

alter table workflow_run
    add column plan_revision   int         not null default 1,
    add column stop_requested  boolean     not null default false,
    add column stop_reason     text,
    add column budget_from     timestamptz not null default now(),
    add column scenario_dir    text,
    add column scenario_spec   jsonb,
    add column clarification   text,
    add column clarified_by    text;

alter table workflow_run drop constraint workflow_run_state;
alter table workflow_run add constraint workflow_run_state check (state in (
    'RECEIVED', 'PLANNED', 'PROPOSED', 'VERIFIED', 'EXECUTING', 'AWAITING_CLARIFICATION',
    'AWAITING_TECHNICAL_REVIEW', 'AWAITING_OWNER_APPROVAL', 'APPROVED', 'PROMOTED',
    'STOPPED', 'ROLLED_BACK', 'REJECTED', 'FAILED'));

alter table approval add column plan_revision int not null default 1;
alter table approval drop constraint approval_run_id_role_key;
alter table approval add constraint approval_one_per_revision unique (run_id, role, plan_revision);

alter table promotion add column rolled_back_at timestamptz;

-- One row per task per run: its definition and its current result.
create table task (
    run_id         uuid        not null references workflow_run (id),
    key            text        not null check (key ~ '^[a-z][a-z0-9-]{0,47}$'),
    stage          text        not null check (stage in ('REQUIREMENTS', 'DESIGN', 'IMPLEMENTATION', 'TESTING',
                                                         'DOCUMENTATION', 'RELEASE_READINESS', 'RELEASE')),
    kind           text        not null,
    fallback_kind  text,
    using_fallback boolean     not null default false,
    depends_on     text[]      not null default '{}',
    params         jsonb       not null default '{}',
    max_attempts   int         not null check (max_attempts between 1 and 10),
    seq            int         not null,
    status         text        not null default 'PENDING'
                   check (status in ('PENDING', 'RUNNING', 'SUCCEEDED', 'FAILED', 'WAITING', 'SUPERSEDED')),
    input_sha256   char(64),
    output         jsonb,
    output_sha256  char(64),
    plan_revision  int         not null default 1,
    updated_at     timestamptz not null default clock_timestamp(),
    primary key (run_id, key)
);

-- Every attempt at a task. The intent (STARTED) is written before the side effect.
create table task_attempt (
    run_id        uuid        not null,
    key           text        not null,
    attempt       int         not null check (attempt between 1 and 50),
    plan_revision int         not null,
    handler       text        not null,
    input_sha256  char(64)    not null,
    status        text        not null check (status in ('STARTED', 'SUCCEEDED', 'FAILED', 'BLOCKED', 'REJECTED',
                                                         'WAITING', 'UNAVAILABLE', 'ABANDONED')),
    recovered     boolean     not null default false,
    output        jsonb,
    output_sha256 char(64),
    reason        text,
    started_at    timestamptz not null default clock_timestamp(),
    finished_at   timestamptz,
    primary key (run_id, key, attempt),
    foreign key (run_id, key) references task (run_id, key)
);
create index task_attempt_time on task_attempt (started_at);

create function check_task_attempt_update() returns trigger language plpgsql as $$
begin
    if tg_op = 'DELETE' or old.status <> 'STARTED'
       or (new.run_id, new.key, new.attempt, new.plan_revision, new.handler, new.input_sha256, new.started_at)
          is distinct from (old.run_id, old.key, old.attempt, old.plan_revision, old.handler, old.input_sha256, old.started_at) then
        raise exception 'task_attempt rows are closed once and never rewritten';
    end if;
    return new;
end $$;
create trigger task_attempt_close_once before update or delete on task_attempt
    for each row execute function check_task_attempt_update();

-- An attempt is created as intent only (STARTED, no result), numbered after the last one, for the
-- run's current plan revision and the task's own handler, while the task is not already running
-- (Codex re-review of c1f5ff2, blocker 3). It gains a result only by being closed once.
create function check_task_attempt_insert() returns trigger language plpgsql as $$
declare
    t task%rowtype;
    rev int;
begin
    select * into t from task where run_id = new.run_id and key = new.key for update;
    select plan_revision into rev from workflow_run where id = new.run_id;
    if new.status <> 'STARTED' or new.output is not null or new.output_sha256 is not null or new.finished_at is not null
       or new.recovered or new.reason is not null then
        raise exception 'task_attempt %/% must be created STARTED with no result', new.run_id, new.key;
    end if;
    if new.attempt <> coalesce((select max(attempt) from task_attempt where run_id = new.run_id and key = new.key), 0) + 1 then
        raise exception 'task_attempt %/% attempt numbers are consecutive', new.run_id, new.key;
    end if;
    if new.plan_revision <> rev
       or new.handler <> (case when t.using_fallback then t.fallback_kind else t.kind end)
       or t.status not in ('PENDING', 'RUNNING') then
        raise exception 'task_attempt %/% does not match its task''s revision, handler or state', new.run_id, new.key;
    end if;
    if exists (select 1 from task_attempt where run_id = new.run_id and key = new.key and status = 'STARTED') then
        raise exception 'task_attempt %/% already has an open attempt', new.run_id, new.key;
    end if;
    return new;
end $$;
create trigger task_attempt_insert_guard before insert on task_attempt
    for each row execute function check_task_attempt_insert();
create trigger task_attempt_no_truncate before truncate on task_attempt
    for each statement execute function refuse_change();

-- A task is created PENDING with no result; it gains one only through a succeeded attempt.
create function check_task_insert() returns trigger language plpgsql as $$
begin
    if new.status <> 'PENDING' or new.output is not null or new.output_sha256 is not null or new.input_sha256 is not null then
        raise exception 'task %/% must be created PENDING with no result', new.run_id, new.key;
    end if;
    return new;
end $$;
create trigger task_insert_guard before insert on task
    for each row execute function check_task_insert();

-- A task can be marked SUCCEEDED only with the output of a succeeded attempt, and a result never changes in place.
create function check_task_update() returns trigger language plpgsql as $$
begin
    if old.status = 'SUCCEEDED' and new.status = 'SUCCEEDED'
       and (new.output is distinct from old.output or new.output_sha256 is distinct from old.output_sha256
            or new.input_sha256 is distinct from old.input_sha256) then
        raise exception 'task %/% result is immutable while it is current', new.run_id, new.key;
    end if;
    if tg_op = 'DELETE' or new.run_id <> old.run_id or new.key <> old.key or new.stage <> old.stage
       or new.kind <> old.kind or new.fallback_kind is distinct from old.fallback_kind or new.seq <> old.seq then
        raise exception 'task identity is immutable';
    end if;
    if new.status = 'SUCCEEDED' and (old.status <> 'SUCCEEDED' or new.output_sha256 is distinct from old.output_sha256)
       and not exists (select 1 from task_attempt a where a.run_id = new.run_id and a.key = new.key
                       and a.status = 'SUCCEEDED' and a.output_sha256 = new.output_sha256
                       and a.output = new.output and a.input_sha256 = new.input_sha256
                       and a.handler in (new.kind, new.fallback_kind)) then
        raise exception 'task %/% cannot succeed without a matching succeeded attempt', new.run_id, new.key;
    end if;
    new.updated_at := clock_timestamp();
    return new;
end $$;
create trigger task_guard before update or delete on task
    for each row execute function check_task_update();
create trigger task_no_truncate before truncate on task
    for each statement execute function refuse_change();

-- Rollbacks are recorded once each and never edited.
create table rollback (
    id             bigserial   primary key,
    run_id         uuid        not null references workflow_run (id),
    actor          text        not null,
    cause          text        not null check (cause in ('SMOKE_FAILED', 'MANUAL')),
    reason         text        not null,
    from_commit    text        not null,
    to_commit      text        not null,
    at             timestamptz not null default clock_timestamp()
);
create trigger rollback_append_only before update or delete or truncate on rollback
    for each statement execute function refuse_change();

create or replace function approval_matches(a approval, r workflow_run) returns boolean language sql stable as $$
    select a.requirement_sha256 = r.requirement_sha256
       and a.patch_sha256 = r.patch_sha256
       and a.candidate_sha256 = r.candidate_sha256
       and a.evidence_sha256 = r.evidence_sha256
       and a.candidate_commit = r.candidate_commit
       and a.plan_revision = r.plan_revision
       and person_of(a.approver) <> person_of(r.worker)
       and approval_authority(a) is not null
$$;

-- The state graph for the task-graph engine.
create or replace function check_transition() returns trigger language plpgsql as $$
declare
    tech approval%rowtype;
    owner approval%rowtype;
    replan boolean := new.plan_revision = old.plan_revision + 1;
begin
    if new.id <> old.id or new.scenario <> old.scenario or new.requirement_text <> old.requirement_text
       or new.requirement_sha256 <> old.requirement_sha256 or new.fixture_path <> old.fixture_path
       or new.worker <> old.worker or new.created_at <> old.created_at
       or new.scenario_dir is distinct from old.scenario_dir
       or new.scenario_spec is distinct from old.scenario_spec then
        raise exception 'run % identity columns are immutable', old.id;
    end if;
    if new.plan_revision <> old.plan_revision and not replan then
        raise exception 'run % plan revision only moves up by one', old.id;
    end if;
    if replan then
        -- A re-plan clears everything bound to the old revision and goes back to work.
        if new.state <> 'EXECUTING'
           or old.state not in ('EXECUTING', 'AWAITING_CLARIFICATION', 'STOPPED', 'AWAITING_TECHNICAL_REVIEW',
                                'AWAITING_OWNER_APPROVAL', 'APPROVED', 'REJECTED')
           or (old.state = 'REJECTED' and exists (select 1 from approval a where a.run_id = old.id and a.decision = 'REJECT'))
           or new.patch_sha256 is not null or new.candidate_sha256 is not null or new.evidence_sha256 is not null
           or new.candidate_commit is not null or new.base_commit is not null then
            raise exception 'run % re-plan must clear bound digests and return to EXECUTING from a re-plannable state', old.id;
        end if;
    end if;
    -- The pre-graph columns stay write-once for historical runs (V1's rule, kept).
    if (old.plan is not null and new.plan is distinct from old.plan)
       or (old.proposal_sha256 is not null and new.proposal_sha256 is distinct from old.proposal_sha256) then
        raise exception 'run % bound values are write-once', old.id;
    end if;
    if replan then
        null;
    elsif (old.patch_sha256 is not null and new.patch_sha256 is distinct from old.patch_sha256)
       or (old.candidate_sha256 is not null and new.candidate_sha256 is distinct from old.candidate_sha256)
       or (old.evidence_sha256 is not null and new.evidence_sha256 is distinct from old.evidence_sha256)
       or (old.base_commit is not null and new.base_commit is distinct from old.base_commit)
       or (old.candidate_commit is not null and new.candidate_commit is distinct from old.candidate_commit) then
        raise exception 'run % bound values are write-once within a plan revision', old.id;
    end if;
    if old.clarification is not null and new.clarification is distinct from old.clarification and not replan then
        raise exception 'run % changing the clarification requires a re-plan', old.id;
    end if;
    new.version := old.version + 1;
    new.updated_at := now();
    if old.state = new.state or replan then
        return new;
    end if;
    if new.state = 'FAILED' and old.state not in ('PROMOTED', 'REJECTED', 'ROLLED_BACK', 'FAILED') then
        return new;
    end if;
    if (old.state, new.state) not in (
        ('RECEIVED', 'EXECUTING'),
        ('EXECUTING', 'AWAITING_CLARIFICATION'), ('AWAITING_CLARIFICATION', 'EXECUTING'),
        ('EXECUTING', 'STOPPED'), ('AWAITING_CLARIFICATION', 'STOPPED'), ('STOPPED', 'EXECUTING'),
        ('EXECUTING', 'REJECTED'), ('EXECUTING', 'AWAITING_TECHNICAL_REVIEW'),
        ('AWAITING_TECHNICAL_REVIEW', 'AWAITING_OWNER_APPROVAL'), ('AWAITING_TECHNICAL_REVIEW', 'REJECTED'),
        ('AWAITING_OWNER_APPROVAL', 'APPROVED'), ('AWAITING_OWNER_APPROVAL', 'REJECTED'),
        ('APPROVED', 'PROMOTED'), ('PROMOTED', 'ROLLED_BACK')) then
        raise exception 'illegal transition % -> % for run %', old.state, new.state, old.id;
    end if;
    if new.state = 'AWAITING_TECHNICAL_REVIEW' and (new.candidate_sha256 is null or new.evidence_sha256 is null
            or new.patch_sha256 is null or new.candidate_commit is null or new.base_commit is null
            or not exists (select 1 from task t where t.run_id = new.id and t.key = 'release'
                           and t.status = 'SUCCEEDED' and t.plan_revision = new.plan_revision
                           and t.output->>'evidenceSha256' = new.evidence_sha256
                           and t.output->>'candidateSha256' = new.candidate_sha256
                           and t.output->>'patchSha256' = new.patch_sha256
                           and t.output->>'baseCommit' = new.base_commit
                           and t.output->>'candidateCommit' = new.candidate_commit
                           -- the release result is the output of a succeeded attempt at this revision
                           and exists (select 1 from task_attempt a where a.run_id = t.run_id and a.key = 'release'
                                        and a.status = 'SUCCEEDED' and a.plan_revision = new.plan_revision
                                        and a.output = t.output and a.output_sha256 = t.output_sha256))
            -- and it was released from a verified test result for the same revision, candidate and patch
            or not exists (select 1 from task v join task r on r.run_id = v.run_id and r.key = 'release'
                           where v.run_id = new.id and v.key = 'test' and v.status = 'SUCCEEDED'
                             and v.plan_revision = new.plan_revision and v.output->>'verdict' = 'verified'
                             and v.output->>'candidateSha256' = new.candidate_sha256
                             and v.output->>'patchSha256' = new.patch_sha256
                             and r.output->>'receiptSha256' = v.output->>'evidenceSha256'
                             -- any revision: a re-plan may reuse a verification whose input digest is unchanged
                             and exists (select 1 from task_attempt a where a.run_id = v.run_id and a.key = 'test'
                                         and a.status = 'SUCCEEDED'
                                         and a.output = v.output and a.output_sha256 = v.output_sha256))) then
        raise exception 'run % cannot await review without bound digests from a verified test and a release task of this revision', old.id;
    end if;
    if new.state = 'EXECUTING' and old.state = 'AWAITING_CLARIFICATION' and new.clarification is null then
        raise exception 'run % needs a clarification to continue', old.id;
    end if;
    if new.state in ('AWAITING_OWNER_APPROVAL', 'APPROVED', 'PROMOTED') then
        select * into tech from approval where run_id = new.id and role = 'TECHNICAL' and plan_revision = new.plan_revision;
        if not found or tech.decision <> 'APPROVE' or not approval_matches(tech, new) then
            raise exception 'run % has no matching technical approval', old.id;
        end if;
    end if;
    if new.state in ('APPROVED', 'PROMOTED') then
        select * into owner from approval where run_id = new.id and role = 'OWNER' and plan_revision = new.plan_revision;
        if not found or owner.decision <> 'APPROVE' or not approval_matches(owner, new)
           or owner.decided_at <= tech.decided_at or person_of(owner.approver) = person_of(tech.approver) then
            raise exception 'run % has no matching owner approval after the technical review', old.id;
        end if;
    end if;
    if new.state = 'PROMOTED' and not exists (select 1 from promotion where run_id = new.id) then
        raise exception 'run % has no promotion record', old.id;
    end if;
    if new.state = 'ROLLED_BACK' and not exists (select 1 from rollback where run_id = new.id) then
        raise exception 'run % has no rollback record', old.id;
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
    if new.plan_revision <> r.plan_revision then
        raise exception 'approval for run % names plan revision %, current is %', r.id, new.plan_revision, r.plan_revision;
    end if;
    new.decided_at := clock_timestamp();
    if not approval_matches(new, r) or not exists (
        select 1 from authorized_approver z where z.approver = new.approver and z.role = new.role and z.retired_at is null
    ) then
        raise exception 'approval for run % does not match its digests or comes from its worker or an unauthorized approver', r.id;
    end if;
    if new.role = 'OWNER' and not exists (select 1 from approval t where t.run_id = r.id and t.role = 'TECHNICAL'
            and t.plan_revision = r.plan_revision and t.decision = 'APPROVE' and person_of(t.approver) <> person_of(new.approver)) then
        raise exception 'owner approval for run % needs a technical approval from someone else first', r.id;
    end if;
    return new;
end $$;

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

-- promotion stays append-only except for marking it rolled back, once.
drop trigger promotion_append_only on promotion;
create function check_promotion_update() returns trigger language plpgsql as $$
begin
    if tg_op <> 'UPDATE' or old.rolled_back_at is not null or new.rolled_back_at is null
       or (new.run_id, new.target_ref, new.previous_commit, new.candidate_commit, new.candidate_sha256,
           new.evidence_sha256, new.promoted_at)
          is distinct from (old.run_id, old.target_ref, old.previous_commit, old.candidate_commit,
                            old.candidate_sha256, old.evidence_sha256, old.promoted_at) then
        raise exception 'promotion rows are append-only (only rolled_back_at may be set, once)';
    end if;
    return new;
end $$;
create trigger promotion_update_once before update or delete on promotion
    for each row execute function check_promotion_update();
create trigger promotion_no_truncate before truncate on promotion
    for each statement execute function refuse_change();

-- Reliability metrics, computed only from recorded rows. Units are in the column names.
create view workflow_metrics as
with finished as (
    -- A promotion counts as a success only once its smoke check passed.
    select r.id, case when r.state = 'PROMOTED' and not exists (select 1 from task t where t.run_id = r.id and t.key = 'smoke'
                                                               and t.status = 'SUCCEEDED') then 'UNCONFIRMED' else r.state end as state
    from workflow_run r where r.state in ('PROMOTED', 'ROLLED_BACK', 'REJECTED', 'FAILED')
), attempts as (
    select count(*) filter (where status <> 'ABANDONED') as attempts,
           count(distinct (run_id, key, plan_revision)) as task_runs,
           count(*) filter (where status = 'BLOCKED') as blocked,
           count(*) filter (where status = 'UNAVAILABLE') as fallbacks,
           count(*) filter (where recovered) as recovered
    from task_attempt
), recoveries as (
    -- Time from a failed, blocked or crashed attempt to the next success of the same task.
    select extract(epoch from (s.finished_at - f.finished_at)) as seconds
    from task_attempt f
    join lateral (select finished_at from task_attempt s
                   where s.run_id = f.run_id and s.key = f.key and s.status = 'SUCCEEDED' and s.attempt > f.attempt
                   order by s.attempt limit 1) s on true
    where f.status in ('BLOCKED', 'FAILED', 'UNAVAILABLE') and f.finished_at is not null
    union all
    select extract(epoch from (s.finished_at - s.started_at)) from task_attempt s where s.recovered and s.status = 'SUCCEEDED'
    union all
    -- A rollback restores the last good state: time from promotion to rollback.
    select extract(epoch from (b.at - p.promoted_at)) from rollback b join promotion p on p.run_id = b.run_id
), latency as (
    select extract(epoch from (p.promoted_at - r.created_at)) as seconds
    from promotion p join workflow_run r on r.id = p.run_id
)
select
    (select count(*) from finished)                                           as finished_runs,
    (select count(*) from finished where state = 'PROMOTED')                  as promoted_runs,
    (select round(count(*) filter (where state = 'PROMOTED')::numeric / nullif(count(*), 0), 4)
       from finished)                                                         as success_rate,
    a.task_runs                                                               as task_runs,
    a.attempts - a.task_runs                                                  as retries,
    round((a.attempts - a.task_runs)::numeric / nullif(a.task_runs, 0), 4)    as retries_per_task_run,
    a.fallbacks                                                               as fallbacks,
    a.recovered                                                               as crash_recoveries,
    (select count(*) from rollback)                                           as rollbacks,
    (select count(*) from promotion)                                          as promotions,
    round((select count(*) from rollback)::numeric / nullif((select count(*) from promotion), 0), 4) as rollbacks_per_promotion,
    (select count(*) from recoveries)                                         as recoveries,
    round((select avg(seconds) from recoveries)::numeric, 3)                  as mttr_seconds,
    (select count(*) from latency)                                            as latency_samples,
    round((select avg(seconds) from latency)::numeric, 3)                     as mean_end_to_end_seconds,
    round((select percentile_cont(0.5) within group (order by seconds) from latency)::numeric, 3) as median_end_to_end_seconds
from attempts a;

-- One role per approver, enforced by the index rather than a racy trigger lookup
-- (two concurrent enrolments of the same approver in different roles).
create unique index authorized_approver_one_role_idx on authorized_approver (approver);
