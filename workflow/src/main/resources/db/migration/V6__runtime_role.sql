-- Least-privilege runtime role (GitHub review of a1aa48e, finding 2).
-- Migrations run as the owner (WORKFLOW_DB_MIGRATION_USER); the engine connects as WORKFLOW_DB_USER.
-- When WORKFLOW_DB_RUNTIME_ROLE names an existing role, that role gets only what the engine needs:
-- read, insert and update rows. It owns nothing, so it cannot alter tables, drop or disable the
-- triggers that enforce transitions, approvals and append-only history, truncate, or delete.
-- Without a runtime role (single-user local demo) this migration changes nothing.
do $$
declare
    r text := '${runtimeRole}';
begin
    if r = '' then
        return;
    end if;
    if not exists (select 1 from pg_roles where rolname = r) then
        raise exception 'WORKFLOW_DB_RUNTIME_ROLE % does not exist', r;
    end if;
    if exists (select 1 from pg_roles where rolname = r and (rolsuper or rolbypassrls or rolcreaterole or rolcreatedb))
       or pg_has_role(r, current_user, 'MEMBER') then
        raise exception 'runtime role % must be independent of the migration owner and unprivileged', r;
    end if;

    -- Grant only on the engine's own objects. Other application tables in this
    -- schema and the authority to configure reviewers belong to their owners.
    execute format('grant usage on schema public to %I', r);
    execute format('revoke create on schema public from %I', r);
    execute format('grant select, insert, update on workflow_run, task, task_attempt to %I', r);
    execute format('grant select, insert on approval, workflow_event, rollback, promotion to %I', r);
    execute format('grant update (rolled_back_at) on promotion to %I', r);
    execute format('grant select on identity_alias, authorized_approver, workflow_metrics, step_execution, flyway_schema_history to %I', r);
    execute format('grant usage on sequence approval_id_seq, workflow_event_id_seq, rollback_id_seq to %I', r);
    if has_table_privilege(r, 'authorized_approver', 'INSERT, UPDATE, DELETE, TRUNCATE, TRIGGER')
       or has_any_column_privilege(r, 'authorized_approver', 'INSERT, UPDATE')
       or has_table_privilege(r, 'identity_alias', 'INSERT, UPDATE, DELETE, TRUNCATE, TRIGGER')
       or has_any_column_privilege(r, 'identity_alias', 'INSERT, UPDATE')
       or has_schema_privilege(r, 'public', 'CREATE') then
        raise exception 'runtime role % already holds incompatible schema or reviewer administration privileges', r;
    end if;
end
$$;
