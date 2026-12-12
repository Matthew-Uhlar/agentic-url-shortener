-- Deterministic observations for the metrics view. Numeric IDs map directly to fixture run IDs.
insert into workflow_run (id, created_at, scenario_spec, state, plan_revision)
select lpad(n::text, 32, '0')::uuid, to_timestamp(0),
       case when n <> 4 then '{}'::jsonb end, state, case when n = 2 then 2 else 1 end
from (values (1,'PROMOTED'), (2,'PROMOTED'), (3,'PROMOTED'), (4,'PROMOTED'), (5,'REJECTED'), (6,'ROLLED_BACK')) s(n,state);

insert into task (run_id, key, status, plan_revision)
select lpad(n::text,32,'0')::uuid, 'smoke', status, 1
from (values (1,'SUCCEEDED'), (2,'PENDING'), (6,'FAILED')) s(n,status);

insert into task_attempt (run_id, key, attempt, plan_revision, input_sha256, status, recovered, started_at, finished_at, output)
select lpad(n::text,32,'0')::uuid, key, attempt, revision, input, status, false,
       to_timestamp(finish - 1), to_timestamp(finish),
       case when n = 6 then '{"priorService":"last-known-good","restoredSmoke":"PASSED","targetSettled":true}'::jsonb end
from (values
    (1,'smoke',1,1,'a','SUCCEEDED',20),
    (1,'check',1,1,'a','BLOCKED',3), (1,'check',2,1,'a','BLOCKED',7), (1,'check',3,1,'a','SUCCEEDED',13),
    (1,'clarify',1,1,'q','WAITING',2), (1,'clarify',2,1,'q','SUCCEEDED',3),
    (1,'rewrite',1,1,'x','UNAVAILABLE',5), (1,'rewrite',2,2,'y','SUCCEEDED',15),
    (1,'superseded',1,1,'v','BLOCKED',3), (1,'superseded',2,1,'v','SUCCEEDED',4),
    (1,'stopped',1,1,'z','ABANDONED',18), (6,'smoke',1,1,'s','FAILED',30)
) s(n,key,attempt,revision,input,status,finish);

insert into workflow_event (run_id, at, from_state, to_state)
select lpad(n::text,32,'0')::uuid, to_timestamp(at_second), prior, next
from (values (5,40,'EXECUTING','REJECTED'), (5,47,'REJECTED','REJECTED'), (6,30,'PROMOTED','ROLLED_BACK')) s(n,at_second,prior,next);

-- The primary retried once and then switched handlers. A clarification resumed after an answer.
insert into workflow_event (run_id, at, kind, detail)
values (lpad('1',32,'0')::uuid, to_timestamp(2), 'TASK_WAITING', '{"task":"clarify","attempt":1}'),
       (lpad('1',32,'0')::uuid, to_timestamp(3), 'TASK_RETRY', '{"task":"check","attempt":1}'),
       (lpad('1',32,'0')::uuid, to_timestamp(8), 'TASK_FALLBACK', '{"task":"check","attempt":2}');

insert into workflow_event (run_id, at, kind, detail)
values (lpad('1',32,'0')::uuid, to_timestamp(4), 'TASK_RESULT_DISCARDED', '{"task":"superseded","attempt":2}');

insert into promotion (run_id, promoted_at, rolled_back_at)
select lpad(n::text,32,'0')::uuid, to_timestamp(at_second), case when n = 6 then to_timestamp(30) end
from (values (1,12),(2,12),(3,12),(4,12),(6,22)) s(n,at_second);

insert into rollback (run_id, at) values (lpad('6',32,'0')::uuid, to_timestamp(30));
