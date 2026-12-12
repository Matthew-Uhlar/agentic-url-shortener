-- Existing in-flight moves predate the Git operation markers. Drain them before switching writers.
do $$
begin
    if exists (select 1 from task where key in ('promote', 'smoke') and status = 'RUNNING')
       or exists (select 1 from task s join workflow_run r on r.id = s.run_id
                   where s.key = 'smoke' and s.status = 'PENDING' and r.state = 'PROMOTED') then
        raise exception 'Settle active promotions and smoke checks before installing target reservation';
    end if;
end $$;

create table target_reservation (
    target text primary key,
    run_id uuid not null references workflow_run(id)
);
-- Keep the most recent recorded target deployment blocked if its smoke never established health.
insert into target_reservation(target, run_id)
select target, run_id
from (
    select distinct on (r.output ->> 'target') r.output ->> 'target' as target,
           p.run_id, w.state, s.status, a.output
      from promotion p join workflow_run w on w.id = p.run_id
      join task r on r.run_id = p.run_id and r.key = 'release'
      left join task s on s.run_id = p.run_id and s.key = 'smoke'
      left join lateral (select output from task_attempt where run_id = p.run_id and key = 'smoke'
                         order by attempt desc limit 1) a on true
     where r.output ->> 'target' is not null
     order by r.output ->> 'target', p.promoted_at desc, p.run_id
) latest
where (state = 'PROMOTED' and status is distinct from 'SUCCEEDED')
   or (state = 'ROLLED_BACK' and coalesce(output ->> 'priorService', '') <> 'none'
       and coalesce(output ->> 'restoredSmoke', '') <> 'PASSED');
-- The runtime can request one eligible transfer. It has no direct write privilege on the table.
create function reserve_workflow_target(requested text, claimant uuid, token text) returns boolean
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
    perform 1 from public.workflow_run w join public.task rel on rel.run_id = w.id and rel.key = 'release'
        join public.task p on p.run_id = w.id and p.key = 'promote'
        where w.id = claimant and w.state = 'APPROVED' and w.demo_mode and w.lease_owner = token
          and w.lease_until > clock_timestamp() and rel.status = 'SUCCEEDED'
          and rel.plan_revision = w.plan_revision and rel.output ->> 'target' = requested
          and p.status in ('PENDING', 'RUNNING') for update of w;
    if not found then return false; end if;

    insert into public.target_reservation as held (target, run_id) values (requested, claimant)
    on conflict (target) do update set run_id = excluded.run_id
    where held.run_id = excluded.run_id or exists (
        select 1 from public.workflow_run w left join public.task s on s.run_id = w.id and s.key = 'smoke'
         where w.id = held.run_id and (
             (w.state in ('FAILED', 'REJECTED') and not exists (
                 select 1 from public.workflow_event e where e.run_id = w.id and e.kind = 'TARGET_REF_UPDATED'))
             or (w.state = 'PROMOTED' and s.status = 'SUCCEEDED' and not exists (
                 select 1 from public.workflow_event e where e.run_id = w.id and e.kind = 'PROMOTION_INTEGRITY_INCIDENT'))
             or (w.state = 'ROLLED_BACK' and exists (
                 select 1 from public.task_attempt a where a.run_id = w.id and a.key = 'smoke'
                    and a.plan_revision = w.plan_revision and a.status = 'FAILED'
                    and a.output -> 'targetSettled' = 'true'::jsonb))));
    return found;
end $$;

revoke all on function reserve_workflow_target(text, uuid, text) from public;
do $$
declare runtime_role text := '${runtimeRole}';
begin
    if runtime_role <> '' then
        execute format('grant select on target_reservation to %I', runtime_role);
        execute format('grant execute on function reserve_workflow_target(text, uuid, text) to %I', runtime_role);
        if has_table_privilege(runtime_role, 'target_reservation', 'INSERT, UPDATE, DELETE, TRUNCATE, TRIGGER')
           or has_any_column_privilege(runtime_role, 'target_reservation', 'INSERT, UPDATE') then
            raise exception 'Runtime role must not have direct write access to target_reservation';
        end if;
    end if;
end $$;
