-- Keep V8's column order and SELECT grant. Each TASK_RETRY records a retry
-- decision. A repeated attempt can instead follow a question or a fallback.
create or replace view workflow_metrics as
with runs as (
    select r.id, r.created_at, r.plan_revision, r.scenario_spec is null as legacy,
           case when r.scenario_spec is null then 'LEGACY'
                when r.state = 'PROMOTED' and smoke.status = 'SUCCEEDED' and smoke.plan_revision = r.plan_revision then 'PROMOTED'
                when r.state = 'PROMOTED' and smoke.status in ('PENDING', 'RUNNING') then 'PENDING_SMOKE'
                when r.state = 'PROMOTED' then 'UNOBSERVED_SMOKE'
                else r.state end as outcome
    from workflow_run r left join task smoke on smoke.run_id = r.id and smoke.key = 'smoke'
), finished as (
    select * from runs where outcome in ('PROMOTED', 'ROLLED_BACK', 'REJECTED', 'FAILED')
), attempts as (
    select count(*) as attempts, count(distinct (run_id, key, plan_revision)) as task_runs,
           count(*) filter (where recovered) as recovered
    from task_attempt where status <> 'ABANDONED'
), decisions as (
    select count(*) filter (where e.kind = 'TASK_RETRY') as retries,
           count(*) filter (where e.kind = 'TASK_WAITING' and e.detail ->> 'task' = 'clarify') as clarification_waits,
           count(*) filter (where e.kind = 'TASK_FALLBACK') as fallbacks
    from workflow_event e join runs w on w.id = e.run_id where not w.legacy
), applied_attempts as (
    -- A discarded result consumed an attempt but never changed the graph.
    select a.* from task_attempt a
    where a.status <> 'ABANDONED' and not exists (
        select 1 from workflow_event e where e.run_id = a.run_id and e.kind = 'TASK_RESULT_DISCARDED'
          and e.detail ->> 'task' = a.key and e.detail ->> 'attempt' = a.attempt::text
    )
), episodes as (
    -- An incident ends once, at the next success for the same task, revision and inputs.
    select a.*, count(*) filter (where status = 'SUCCEEDED') over (
        partition by run_id, key, plan_revision, input_sha256 order by attempt
        rows between unbounded preceding and 1 preceding) as episode
    from applied_attempts a
), recoveries as (
    select extract(epoch from (
               max(finished_at) filter (where status = 'SUCCEEDED')
               - min(case when status in ('BLOCKED', 'FAILED', 'UNAVAILABLE') then finished_at
                          when recovered and status = 'SUCCEEDED' then started_at end)
           )) as seconds
    from episodes group by run_id, key, plan_revision, input_sha256, episode
    having bool_or(status = 'SUCCEEDED') and bool_or(status in ('BLOCKED', 'FAILED', 'UNAVAILABLE') or recovered)
    union all
    -- A ref move alone does not establish service recovery. Count a rollback when
    -- the previous service passed its restoration smoke on the settled target.
    select extract(epoch from (b.at - p.promoted_at))
    from rollback b join promotion p using (run_id)
    join workflow_run w on w.id = b.run_id
    where w.state = 'ROLLED_BACK' and w.scenario_spec is not null
      and exists (select 1 from applied_attempts s where s.run_id = b.run_id and s.key = 'smoke'
                  and s.plan_revision = w.plan_revision and s.status = 'FAILED'
                  and s.output -> 'targetSettled' = 'true'::jsonb
                  and s.output ->> 'priorService' = 'last-known-good' and s.output ->> 'restoredSmoke' = 'PASSED')
), latency as (
    -- Intake through recorded outcome: passed smoke, rollback, rejection or failure.
    select extract(epoch from (case when f.outcome = 'PROMOTED' then (
        select max(a.finished_at) from applied_attempts a where a.run_id = f.id and a.key = 'smoke'
          and a.plan_revision = f.plan_revision and a.status = 'SUCCEEDED')
        else (select max(e.at) from workflow_event e where e.run_id = f.id and e.to_state = f.outcome
              and e.from_state is distinct from e.to_state) end - f.created_at)) as seconds
    from finished f
), releases as (
    select count(*) as promotions, count(p.rolled_back_at) as rollbacks
    from promotion p join runs r on r.id = p.run_id where not r.legacy
)
select
    (select count(*) from finished) as finished_runs,
    (select count(*) from finished where outcome = 'PROMOTED') as promoted_runs,
    (select round(count(*) filter (where outcome = 'PROMOTED')::numeric / nullif(count(*), 0), 4) from finished) as success_rate,
    a.task_runs, d.retries,
    round(d.retries::numeric / nullif(a.task_runs, 0), 4) as retries_per_task_run,
    d.fallbacks,
    a.recovered as crash_recoveries, r.rollbacks, r.promotions,
    round(r.rollbacks::numeric / nullif(r.promotions, 0), 4) as rollbacks_per_promotion,
    (select count(seconds) from recoveries) as recoveries,
    round((select avg(seconds) from recoveries)::numeric, 3) as mttr_seconds,
    (select count(seconds) from latency) as latency_samples,
    round((select avg(seconds) from latency)::numeric, 3) as mean_end_to_end_seconds,
    round((select percentile_cont(0.5) within group (order by seconds) from latency)::numeric, 3) as median_end_to_end_seconds,
    (select count(*) from runs where legacy) as legacy_runs,
    (select count(*) from runs where outcome = 'PENDING_SMOKE') as pending_smoke_runs,
    (select count(*) from runs where outcome = 'UNOBSERVED_SMOKE') as unobserved_smoke_runs,
    a.attempts - a.task_runs as repeated_attempts, d.clarification_waits
from attempts a cross join decisions d cross join releases r;
