-- Existing runs lack authenticated approval evidence and stay in normal mode.
alter table workflow_run add column demo_mode boolean not null default false;

create function keep_run_mode() returns trigger language plpgsql as $$
begin
    if new.demo_mode is distinct from old.demo_mode then
        raise exception 'run approval mode is immutable';
    end if;
    return new;
end $$;

create trigger workflow_run_keep_mode before update of demo_mode on workflow_run
    for each row execute function keep_run_mode();

-- All approval records supported by this version come from a typed identity.
create function require_demo_run() returns trigger language plpgsql as $$
begin
    if not exists (select 1 from workflow_run where id = new.run_id and demo_mode) then
        raise exception 'normal runs require verified reviews';
    end if;
    return new;
end $$;

create trigger approval_demo_only before insert on approval
    for each row execute function require_demo_run();
create trigger promotion_demo_only before insert on promotion
    for each row execute function require_demo_run();
