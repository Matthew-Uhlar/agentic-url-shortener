package dev.shortener.workflow;

import static dev.shortener.workflow.ApprovalGate.Role.OWNER;
import static dev.shortener.workflow.ApprovalGate.Role.TECHNICAL;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.flywaydb.core.Flyway;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.dao.DataAccessException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * Schema upgrades from the released migrations (V1, V2 and main's V3 owner identity) to the
 * task graph (V5, V6). Each test gets its own database next to the shared one,
 * so the released schema can be built first and then upgraded. The database user needs the
 * CREATEDB privilege (true for tools/with-postgres.sh and the CI service container).
 *
 * <p>The former owner identity is read from the released seed; it is never written here.
 */
@EnabledIfEnvironmentVariable(named = "WORKFLOW_DB_URL", matches = ".+")
class MigrationUpgradeTest {
    private static final String RELEASED = "3";
    private static final int RELEASED_V2_CHECKSUM = 264608891;
    private static final int RELEASED_V3_CHECKSUM = -91480308;

    @TempDir Path tmp;
    private JdbcTemplate admin;
    private String dbName;
    private DriverManagerDataSource ds;
    private JdbcTemplate jdbc;
    private TransactionTemplate tx;

    @BeforeEach
    void createDatabase() {
        String url = System.getenv("WORKFLOW_DB_URL");
        // The migration owner creates databases and runs Flyway; the runtime role cannot.
        String user = System.getenv().getOrDefault("WORKFLOW_DB_MIGRATION_USER", System.getenv().getOrDefault("WORKFLOW_DB_USER", "workflow"));
        String password = System.getenv().getOrDefault("WORKFLOW_DB_MIGRATION_PASSWORD", System.getenv().getOrDefault("WORKFLOW_DB_PASSWORD", ""));
        admin = new JdbcTemplate(new DriverManagerDataSource(url, user, password));
        dbName = "upgrade_" + UUID.randomUUID().toString().replace("-", "");
        admin.execute("create database " + dbName);
        ds = new DriverManagerDataSource(ownDatabase(url, dbName), user, password);
        jdbc = new JdbcTemplate(ds);
        tx = new TransactionTemplate(new DataSourceTransactionManager(ds));
        // Never migrate or write fixtures anywhere but the disposable database.
        assertEquals(dbName, jdbc.queryForObject("select current_database()", String.class));
    }

    /**
     * The same JDBC URL with its database component replaced. The database is the path segment
     * after the authority, before any query; a slash inside a query value is not a separator.
     */
    static String ownDatabase(String url, String database) {
        int query = url.indexOf('?');
        String base = query < 0 ? url : url.substring(0, query);
        String rest = query < 0 ? "" : url.substring(query);
        int authority = base.indexOf("//");
        int slash = base.indexOf('/', authority < 0 ? 0 : authority + 2);
        if (authority < 0 || slash < 0) {
            throw new IllegalArgumentException("WORKFLOW_DB_URL has no database component");
        }
        return base.substring(0, slash + 1) + database + rest;
    }

    @Test
    void databaseComponentIsReplacedEvenWithSlashesInTheQuery() {
        assertEquals("jdbc:postgresql://h:5/upgrade_x?ApplicationName=ci/upgrade",
                ownDatabase("jdbc:postgresql://h:5/workflow?ApplicationName=ci/upgrade", "upgrade_x"));
        assertEquals("jdbc:postgresql://h/upgrade_x", ownDatabase("jdbc:postgresql://h/workflow", "upgrade_x"));
        assertEquals("jdbc:postgresql://h/upgrade_x?a=b", ownDatabase("jdbc:postgresql://h/?a=b", "upgrade_x"));
    }

    @AfterEach
    void dropDatabase() {
        admin.execute("drop database if exists " + dbName + " with (force)");
    }

    private Flyway flyway(String target) {
        var config = Flyway.configure().dataSource(ds).locations("classpath:db/migration")
                .placeholders(Map.of("runtimeRole", System.getenv().getOrDefault("WORKFLOW_DB_RUNTIME_ROLE", "workflow_runtime")));
        if (target != null) {
            config.target(target);
        }
        return config.load();
    }

    /**
     * Applied migrations are never edited: Flyway refuses to start on a database whose
     * history disagrees with these checksums. Change the schema with a new version instead.
     */
    @Test
    void releasedMigrationsKeepTheirChecksums() {
        // The source edition uses a pseudonymous initial owner and its own V1 checksum.
        Map<String, Integer> released = Map.of("1", 389437341, "2", RELEASED_V2_CHECKSUM, "3", RELEASED_V3_CHECKSUM);
        for (var m : flyway(null).info().all()) {
            String v = m.getVersion().getVersion();
            if (released.containsKey(v)) {
                assertEquals(released.get(v), m.getChecksum(), "V" + v + " was edited after release");
            }
        }
    }

    @Test
    void freshDatabaseMigratesWithOneActiveNeutralOwner() throws Exception {
        flyway(null).migrate();
        assertTrue(flyway(null).validateWithResult().validationSuccessful);
        assertEquals(List.of("owner"), jdbc.queryForList(
                "select approver from authorized_approver where role = 'OWNER' and retired_at is null", String.class));
        String former = jdbc.queryForObject(
                "select approver from authorized_approver where role = 'OWNER' and retired_at is not null", String.class);
        assertNotEquals("owner", former);

        World w = new World(jdbc, tx, tmp.resolve("fresh"), 3);
        UUID id = w.submit(World.CORRECT, "claude");
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(id));
        assertTrue(w.approve(id, TECHNICAL, "codex").accepted());
        assertFalse(w.approve(id, OWNER, former).accepted(), "the retired seed identity is not configured or active");
        assertTrue(w.approve(id, OWNER, "owner").accepted());
        assertEquals(State.PROMOTED, w.engine().drive(id));
    }

    @Test
    void populatedReleasedDatabaseUpgradesAndKeepsHistory() throws Exception {
        // 1. A run promoted under V1 alone (before demo_mode existed), then V2 and main's V3.
        flyway("1").migrate();
        String former = jdbc.queryForObject("select approver from authorized_approver where role = 'OWNER'", String.class);
        UUID old = releasedRun("before-v2", former, "PROMOTED", false);
        flyway(RELEASED).migrate();
        // 2. Under main's schema: a demo run promoted by the neutral owner and one rejected at review.
        UUID promoted = releasedRun("main-promoted", "owner", "PROMOTED", true);
        UUID rejected = releasedRun("main-rejected", "owner", "REJECTED", true);
        List<Map<String, Object>> history = approvals();
        String promotionRows = jdbc.queryForList("select * from promotion order by run_id").toString();

        // 3. Upgrade to the task graph. Released checksums still validate; nothing is rewritten.
        flyway(null).migrate();
        var validation = flyway(null).validateWithResult();
        assertTrue(validation.validationSuccessful, () -> String.valueOf(validation.getAllErrorMessages()));
        assertEquals(List.of("1", "2", "3", "4", "5", "6", "7", "8", "9"), jdbc.queryForList(
                "select version from flyway_schema_history where success order by installed_rank", String.class));
        assertEquals(history.size(), approvals().size());
        for (int i = 0; i < history.size(); i++) {
            Map<String, Object> before = history.get(i);
            Map<String, Object> after = approvals().get(i);
            for (String k : before.keySet()) {
                assertEquals(before.get(k), after.get(k), "approval column " + k + " unchanged");
            }
            assertEquals("typed-demo-v1", after.get("provenance"), "pre-graph approvals keep their typed provenance");
        }
        assertEquals(promotionRows, jdbc.queryForList("select run_id, target_ref, previous_commit, candidate_commit, candidate_sha256,"
                + " evidence_sha256, promoted_at from promotion order by run_id").toString());

        // 4. Historical runs read back with their provenance: the pre-V2 run shows its typed approvals.
        World w = new World(jdbc, tx, tmp.resolve("after"), 3);
        assertEquals(State.PROMOTED, w.run(old).state());
        assertFalse(w.run(old).demoMode(), "the pre-V2 run predates demo_mode");
        assertTrue(w.store.approvals(old).stream().allMatch(a -> "typed-demo-v1".equals(a.get("provenance"))));
        assertEquals(State.PROMOTED, w.run(promoted).state());
        assertEquals(State.REJECTED, w.run(rejected).state());
        assertEquals(3L, jdbc.queryForObject("select legacy_runs from workflow_metrics", Long.class));
        assertEquals(0L, jdbc.queryForObject("select finished_runs from workflow_metrics", Long.class));
        // V1's write-once rules on the pre-graph columns still hold.
        assertThrows(DataAccessException.class, () -> jdbc.update("update workflow_run set plan = '{}'::jsonb where id = ?", old));
        assertThrows(DataAccessException.class, () -> jdbc.update("update workflow_run set proposal_sha256 = ? where id = ?",
                "f".repeat(64), old));
        assertThrows(DataAccessException.class, () -> jdbc.update("update approval set approver = 'owner' where run_id = ?", old));

        // 5. New work runs on the graph next to the history, approved by the neutral owner.
        UUID id = w.submit(World.CORRECT, "claude");
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(id));
        assertTrue(w.approve(id, TECHNICAL, "codex").accepted());
        assertFalse(w.approve(id, OWNER, former).accepted(), "the retired identity records no new approval");
        assertTrue(w.approve(id, OWNER, "owner").accepted());
        assertEquals(State.PROMOTED, w.engine().drive(id));
    }

    @Test
    void metricsUpgradePreservesColumnsAndGrantAndCountsMeasuredOutcomes() throws Exception {
        flyway("7").migrate();
        String columns = "select column_name from information_schema.columns"
                + " where table_schema = 'public' and table_name = 'workflow_metrics' order by ordinal_position";
        List<String> v7 = jdbc.queryForList(columns, String.class);
        flyway("8").migrate();
        List<String> prior = jdbc.queryForList(columns, String.class);
        assertEquals(v7, prior.subList(0, v7.size()));
        assertEquals(List.of("legacy_runs", "pending_smoke_runs", "unobserved_smoke_runs"), prior.subList(v7.size(), prior.size()));
        String runtime = System.getenv().getOrDefault("WORKFLOW_DB_RUNTIME_ROLE", "workflow_runtime");
        flyway(null).migrate();
        List<String> current = jdbc.queryForList(columns, String.class);
        assertEquals(prior, current.subList(0, prior.size()));
        assertEquals(List.of("repeated_attempts", "clarification_waits"), current.subList(prior.size(), current.size()));
        assertTrue(jdbc.queryForObject("select has_table_privilege(?, 'public.workflow_metrics', 'SELECT')", Boolean.class, runtime));

        String migration;
        String samples;
        try (var sql = getClass().getResourceAsStream("/db/migration/V9__retry_metrics.sql");
             var data = getClass().getResourceAsStream("/metrics-samples.sql")) {
            migration = new String(java.util.Objects.requireNonNull(sql).readAllBytes(), StandardCharsets.UTF_8);
            samples = new String(java.util.Objects.requireNonNull(data).readAllBytes(), StandardCharsets.UTF_8);
        }
        // Exercise the production view over typed fixture rows with fixed clocks in an isolated schema.
        tx.executeWithoutResult(status -> {
            jdbc.execute("create schema metrics_sample");
            jdbc.execute("set local search_path = metrics_sample, public");
            for (String table : List.of("workflow_run", "task", "task_attempt", "workflow_event", "promotion", "rollback")) {
                jdbc.execute("create table metrics_sample." + table + " as table public." + table + " with no data");
            }
            jdbc.execute(samples);
            jdbc.execute(migration);
            Map<String, Object> row = jdbc.queryForMap("select * from metrics_sample.workflow_metrics");
            assertEquals(1L, row.get("legacy_runs"));
            assertEquals(1L, row.get("pending_smoke_runs"));
            assertEquals(1L, row.get("unobserved_smoke_runs"));
            jdbc.update("update metrics_sample.task set status = 'RUNNING' where status = 'PENDING'");
            assertEquals(1L, jdbc.queryForObject("select pending_smoke_runs from metrics_sample.workflow_metrics", Long.class));
            jdbc.update("update metrics_sample.task set status = 'SUCCEEDED' where status = 'RUNNING'");
            assertEquals(2L, jdbc.queryForObject("select unobserved_smoke_runs from metrics_sample.workflow_metrics", Long.class));
            assertEquals(3L, row.get("finished_runs"));
            assertEquals(1L, row.get("promoted_runs"));
            assertEquals("0.3333", row.get("success_rate").toString());
            assertEquals(7L, row.get("task_runs"));
            assertEquals(4L, row.get("repeated_attempts"));
            assertEquals(1L, row.get("clarification_waits"));
            assertEquals(1L, row.get("retries"));
            assertEquals("0.1429", row.get("retries_per_task_run").toString());
            jdbc.update("delete from metrics_sample.workflow_event where kind = 'TASK_RETRY'");
            assertEquals(0L, jdbc.queryForObject("select retries from metrics_sample.workflow_metrics", Long.class));
            assertEquals(1L, row.get("fallbacks"));
            jdbc.update("delete from metrics_sample.workflow_event where kind = 'TASK_FALLBACK'");
            assertEquals(0L, jdbc.queryForObject("select fallbacks from metrics_sample.workflow_metrics", Long.class));
            assertEquals(2L, row.get("recoveries"));
            assertEquals("9.000", row.get("mttr_seconds").toString());
            assertEquals(3L, row.get("latency_samples"));
            assertEquals("30.000", row.get("mean_end_to_end_seconds").toString());
            assertEquals("30.000", row.get("median_end_to_end_seconds").toString());
            assertEquals(4L, row.get("promotions"));
            assertEquals(1L, row.get("rollbacks"));
            String restoration = " where key = 'smoke' and status = 'FAILED'";
            jdbc.update("update metrics_sample.task_attempt set plan_revision = 2" + restoration);
            assertEquals(1L, jdbc.queryForObject("select recoveries from metrics_sample.workflow_metrics", Long.class));
            jdbc.update("update metrics_sample.task_attempt set plan_revision = 1,"
                    + " output = jsonb_set(output, '{targetSettled}', to_jsonb('true'::text))" + restoration);
            assertEquals(1L, jdbc.queryForObject("select recoveries from metrics_sample.workflow_metrics", Long.class));
            jdbc.update("update metrics_sample.task_attempt set output = '{}'::jsonb" + restoration);
            assertEquals(1L, jdbc.queryForObject("select recoveries from metrics_sample.workflow_metrics", Long.class));
            jdbc.update("delete from metrics_sample.workflow_event where kind = 'TASK_RESULT_DISCARDED'");
            assertEquals(2L, jdbc.queryForObject("select recoveries from metrics_sample.workflow_metrics", Long.class));
            status.setRollbackOnly();
        });
    }

    @Test
    void bulkRewrittenOwnerRowsStayRetiredWhenTheirOriginIsUncertain() {
        flyway("2").migrate();
        jdbc.update("insert into authorized_approver (approver, role) values ('additional-owner', 'OWNER')");
        flyway("3").migrate();
        jdbc.update("insert into authorized_approver (approver, role, retired_at) "
                + "select 'removed-owner', 'OWNER', retired_at from authorized_approver "
                + "where approver = 'additional-owner'");

        // Preserve the logical values while giving every restored row one new writing transaction.
        jdbc.update("update authorized_approver set retired_at = retired_at");
        flyway(null).migrate();
        assertEquals(List.of("owner"), jdbc.queryForList(
                "select approver from authorized_approver where role = 'OWNER' and retired_at is null", String.class));
    }

    @Test
    void retiredOwnerAndCurrentLabelCannotApproveTheSamePersonsWork() throws Exception {
        flyway(null).migrate();
        String former = jdbc.queryForObject("select label from identity_alias where person='owner'", String.class);
        World w = new World(jdbc, tx, tmp.resolve("aliased-worker"), 3);
        UUID run = w.submit(World.CORRECT, former);
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(run));
        assertTrue(w.approve(run, TECHNICAL, "codex").accepted());
        assertFalse(w.approve(run, OWNER, "owner").accepted());
        assertEquals(State.AWAITING_OWNER_APPROVAL, w.run(run).state());
    }

    @Test
    void lostAuthorityAfterGitCommitQuarantinesTheTargetOnce() throws Exception {
        flyway(null).migrate();
        World w = new World(jdbc, tx, tmp.resolve("authority-loss"), 3);
        UUID id = w.submit(World.CORRECT, "claude");
        UUID next = w.submit(World.CORRECT, "claude");
        for (UUID run : List.of(id, next)) {
            assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(run));
            assertTrue(w.approve(run, TECHNICAL, "codex").accepted());
            assertTrue(w.approve(run, OWNER, "owner").accepted());
        }
        assertTrue(w.store.claim(id, "interrupted", java.time.Duration.ofMinutes(1)));
        var started = w.store.begin(id, "promote", "interrupted", 100);
        assertNotNull(started);
        RunRecord run = w.run(id);
        String target = w.store.output(id, "release").path("target").asText();
        var move = new TargetOperation(Path.of(target), run, TargetOperation.Kind.PROMOTE,
                run.baseCommit(), run.candidateCommit());
        // Crash after the Git transaction but before the SQL event, then retire the technical reviewer.
        assertThrows(IllegalStateException.class, () -> w.store.fencedRefMove(id, "interrupted", () -> {
            move.apply();
            throw new IllegalStateException("lost SQL commit");
        }, "TARGET_REF_UPDATED", State.APPROVED, Map.of()));
        jdbc.update("update authorized_approver set retired_at = clock_timestamp() where role = 'TECHNICAL' and approver = 'codex'");
        w.store.release(id, "interrupted");

        assertEquals(State.FAILED, w.engine().drive(id));
        assertEquals(State.FAILED, w.engine().drive(id));
        assertEquals(run.candidateCommit(), w.targetMain());
        assertTrue(move.applied());
        assertEquals(0, w.promotions(id));
        assertEquals(1, w.events(id, "TARGET_REF_UPDATED"));
        assertEquals(1, w.events(id, "PROMOTION_RECONCILIATION_REQUIRED"));
        assertEquals(0, jdbc.queryForObject("select count(*) from task_attempt where run_id = ? and status='STARTED'", Integer.class, id));
        assertFalse(w.store.resumable().contains(id));
        assertFalse(w.control().replan(id, "owner", null, null, "operator check").accepted());
        assertTrue(w.store.claim(next, "other", java.time.Duration.ofMinutes(1)));
        assertFalse(w.store.reserveTarget(target, next, "other"));
        assertEquals(id, jdbc.queryForObject("select run_id from target_reservation where target = ?", UUID.class, target));
    }

    @Test
    void runsPausedAtAGateOrBeforePromotionBlockTheCutover() {
        flyway(RELEASED).migrate();
        UUID atTechnical = releasedRun("at-technical", "owner", "AWAITING_TECHNICAL_REVIEW", true);
        UUID atOwner = releasedRun("at-owner", "owner", "AWAITING_OWNER_APPROVAL", true);
        UUID approved = releasedRun("approved", "owner", "APPROVED", true);
        List<Map<String, Object>> history = approvals();
        // A run APPROVED but not promoted may already have moved its target ref (an unresolved Git
        // effect); the graph engine cannot finish a step-pipeline promotion, so the cutover refuses.
        var e = assertThrows(org.flywaydb.core.api.FlywayException.class, () -> flyway(null).migrate());
        String message = String.valueOf(e.getMessage()) + e.getCause();
        assertTrue(message.contains("cutover refused"), message);
        for (UUID id : List.of(atTechnical, atOwner, approved)) {
            assertTrue(message.contains(id.toString()), "the refusal names run " + id);
        }
        assertEquals(List.of("1", "2", "3", "4"), jdbc.queryForList(
                "select version from flyway_schema_history where success order by installed_rank", String.class));
        assertEquals(history, approvals(), "a refused cutover changes nothing");
        assertEquals("APPROVED", jdbc.queryForObject("select state from workflow_run where id = ?", String.class, approved));
    }

    @Test
    void anAdditionalOwnerKeepsItsAuthorityAcrossTheRename() throws Exception {
        flyway("2").migrate();
        // An owner added by a later reviewed migration, before this upgrade.
        jdbc.update("insert into authorized_approver (approver, role) values ('second-owner', 'OWNER')");
        flyway(null).migrate();
        assertEquals(List.of("owner", "second-owner"), jdbc.queryForList(
                "select approver from authorized_approver where role = 'OWNER' and retired_at is null order by approver", String.class));

        World w = new World(jdbc, tx, tmp.resolve("second"), java.util.Set.of("owner", "second-owner"));
        UUID id = w.submit(World.CORRECT, "claude");
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(id));
        assertTrue(w.approve(id, TECHNICAL, "codex").accepted());
        assertTrue(w.approve(id, OWNER, "second-owner").accepted());
        assertEquals(State.PROMOTED, w.engine().drive(id));
    }

    @Test
    void anOwnerRetiredOnPurposeAfterTheRenameStaysRetired() throws Exception {
        flyway("2").migrate();
        jdbc.update("insert into authorized_approver (approver, role) values ('pre-rename-owner', 'OWNER')");
        flyway("3").migrate();
        jdbc.update("insert into authorized_approver (approver, role) values ('removed-owner', 'OWNER')");
        jdbc.update("update authorized_approver set retired_at = clock_timestamp() where approver = 'removed-owner'");
        flyway(null).migrate();
        assertEquals(List.of("owner", "pre-rename-owner"), jdbc.queryForList(
                "select approver from authorized_approver where role = 'OWNER' and retired_at is null order by approver", String.class));

        World w = new World(jdbc, tx, tmp.resolve("removed"), java.util.Set.of("owner", "removed-owner"));
        UUID id = w.submit(World.CORRECT, "claude");
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(id));
        assertTrue(w.approve(id, TECHNICAL, "codex").accepted());
        assertFalse(w.approve(id, OWNER, "removed-owner").accepted(), "a deliberately removed owner");
    }

    @Test
    void identityAndRetirementRecordsCannotBeRewritten() throws Exception {
        flyway("2").migrate();
        String former = jdbc.queryForObject("select approver from authorized_approver where role = 'OWNER'", String.class);
        flyway(null).migrate();
        assertThrows(DataAccessException.class, () -> jdbc.update("delete from authorized_approver where approver = ?", former));
        assertThrows(DataAccessException.class, () -> jdbc.update("update authorized_approver set approver = 'renamed' where approver = ?", former));
        assertThrows(DataAccessException.class, () -> jdbc.update("delete from authorized_approver where approver = 'owner'"));
        assertThrows(DataAccessException.class, () -> jdbc.update("update identity_alias set person = 'someone-else'"));
        assertThrows(DataAccessException.class, () -> jdbc.update("delete from identity_alias"));
        assertEquals(1, jdbc.queryForObject("select count(*) from authorized_approver where approver = ? and retired_at is not null",
                Integer.class, former));
    }

    @Test
    void futureWorkerResolvesToTheOwnerEvenIfNoEarlierRowNamesIt() throws Exception {
        flyway("3").migrate();
        String former = jdbc.queryForObject(
                "select approver from authorized_approver where role = 'OWNER' and retired_at is not null", String.class);
        jdbc.update("delete from authorized_approver where approver = ?", former);
        flyway(null).migrate();
        assertThrows(DataAccessException.class, () -> jdbc.update("delete from authorized_approver where approver = 'owner'"));
        assertThrows(DataAccessException.class, () -> jdbc.update(
                "insert into authorized_approver (approver, role) values (?, 'OWNER')", former));
        jdbc.update("insert into authorized_approver (approver, role, retired_at) values (?, 'OWNER', clock_timestamp())", former);
        assertThrows(DataAccessException.class, () -> jdbc.update("delete from authorized_approver where approver = ?", former));
        World w = new World(jdbc, tx, tmp.resolve("future-worker"), 3);
        UUID run = w.submit(World.CORRECT, former);
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(run));
        assertTrue(w.approve(run, TECHNICAL, "codex").accepted());
        assertFalse(w.approve(run, OWNER, "owner").accepted());
        assertEquals(State.AWAITING_OWNER_APPROVAL, w.run(run).state());
    }

    @Test
    void retiredUnmappedOwnerLosesEligibilityBeforeTheRefMoves() throws Exception {
        flyway(null).migrate();
        jdbc.update("insert into authorized_approver (approver, role) values ('additional-owner', 'OWNER')");
        World w = new World(jdbc, tx, tmp.resolve("retired"), java.util.Set.of("additional-owner"));
        UUID run = w.submit(World.CORRECT, "claude");
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(run));
        assertTrue(w.approve(run, TECHNICAL, "codex").accepted());
        assertTrue(w.approve(run, OWNER, "additional-owner").accepted());
        String before = w.targetMain();
        jdbc.update("update authorized_approver set retired_at = clock_timestamp() where approver = 'additional-owner'");
        assertFalse(jdbc.queryForObject("select approval_matches(a, r) from approval a join workflow_run r on r.id = a.run_id"
                + " where r.id = ? and a.role = 'OWNER'", Boolean.class, run));
        assertEquals(State.FAILED, w.engine().drive(run));
        assertEquals(before, w.targetMain());
        assertEquals(0, w.promotions(run));
    }

    @Test
    void promotionChecksTheBoundOrderAndBothPeopleBeforeMovingTheRef() throws Exception {
        flyway(null).migrate();
        World w = new World(jdbc, tx, tmp.resolve("paired"), 3);
        UUID run = w.submit(World.CORRECT, "claude");
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(run));
        assertTrue(w.approve(run, TECHNICAL, "codex").accepted());
        assertTrue(w.approve(run, OWNER, "owner").accepted());
        assertFalse(jdbc.queryForObject("select ordered_approvals(t, jsonb_populate_record(o,"
                + " jsonb_build_object('decided_at', t.decided_at)), r) from workflow_run r"
                + " join approval t on t.run_id = r.id and t.role = 'TECHNICAL'"
                + " join approval o on o.run_id = r.id and o.role = 'OWNER' where r.id = ?", Boolean.class, run));
        String before = w.targetMain();
        jdbc.update("insert into identity_alias(label, person) values ('codex', 'owner')");
        assertEquals(State.FAILED, w.engine().drive(run));
        assertEquals(before, w.targetMain());
        assertEquals(0, w.promotions(run));
    }

    @Test
    void firstApprovalSerializesWithConcurrentAuthorityRemoval() throws Exception {
        flyway(null).migrate();
        jdbc.update("insert into authorized_approver (approver, role) values ('extra-reviewer', 'TECHNICAL')");
        World w = new World(jdbc, tx, tmp.resolve("concurrent-authority"), 3);
        UUID id = w.submit(World.CORRECT, "claude");
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(id));
        try (var insert = ds.getConnection(); var removal = ds.getConnection()) {
            insert.setAutoCommit(false);
            try (var row = insert.prepareStatement("insert into approval (run_id, role, approver, decision,"
                    + " requirement_sha256, patch_sha256, candidate_sha256, evidence_sha256, candidate_commit)"
                    + " select id, 'TECHNICAL', 'extra-reviewer', 'APPROVE', requirement_sha256, patch_sha256,"
                    + " candidate_sha256, evidence_sha256, candidate_commit from workflow_run where id = ?")) {
                row.setObject(1, id);
                assertEquals(1, row.executeUpdate());
            }
            try (var deletion = removal.createStatement()) {
                deletion.execute("set lock_timeout = '500ms'");
                var waiting = assertThrows(java.sql.SQLException.class, () -> deletion.executeUpdate(
                        "delete from authorized_approver where approver = 'extra-reviewer'"));
                assertEquals("55P03", waiting.getSQLState(), "uncommitted first approval holds the authority key");
                insert.commit();
                assertThrows(java.sql.SQLException.class, () -> deletion.executeUpdate(
                        "delete from authorized_approver where approver = 'extra-reviewer'"));
            }
        }
    }

    @Test
    void theFormerIdentityIsAliasedEvenWithoutItsAllowListRow() throws Exception {
        flyway("2").migrate();
        String former = jdbc.queryForObject("select approver from authorized_approver where role = 'OWNER'", String.class);
        assertEquals(1, jdbc.update("delete from authorized_approver where approver = ? and role = 'OWNER'", former));
        jdbc.update("insert into authorized_approver (approver, role) values ('kept-owner', 'OWNER')");
        flyway(null).migrate();

        assertEquals("owner", jdbc.queryForObject("select person_of(?)", String.class, former));
        World w = new World(jdbc, tx, tmp.resolve("missing-row"), 3);
        UUID own = w.submit(World.CORRECT, former);
        assertEquals(State.AWAITING_TECHNICAL_REVIEW, w.engine().drive(own));
        assertTrue(w.approve(own, TECHNICAL, "codex").accepted());
        assertFalse(w.approve(own, OWNER, "owner").accepted(), "the same person under the new label");
        assertEquals(State.AWAITING_OWNER_APPROVAL, w.run(own).state());
        // With no seed row there is no evidence of what V3 retired, so no other owner is restored.
        assertEquals(List.of("owner"), jdbc.queryForList(
                "select approver from authorized_approver where role = 'OWNER' and retired_at is null order by approver", String.class));
    }

    @Test
    void releasedApprovalsSurviveTheV4CutoverBeforeTheGraphStarts() {
        flyway("2").migrate();
        String former = jdbc.queryForObject("select approver from authorized_approver where role='OWNER'", String.class);
        UUID waiting = releasedRun("pending-owner", former, "AWAITING_OWNER_APPROVAL", true);
        UUID approved = releasedRun("pending-promotion", former, "APPROVED", true);
        var history = approvals();
        flyway("4").migrate();
        assertEquals(history, approvals());
        assertEquals("owner", jdbc.queryForObject("select approval_authority(a) from approval a"
                + " where run_id=? and role='OWNER'", String.class, approved));
        assertThrows(DataAccessException.class, () -> approveReleased(waiting, "OWNER", former));
        approveReleased(waiting, "OWNER", "owner");
        jdbc.update("update workflow_run set state='APPROVED' where id=?", waiting);
        for (UUID id : List.of(waiting, approved)) {
            jdbc.update("insert into promotion(run_id,target_ref,previous_commit,candidate_commit,candidate_sha256,evidence_sha256)"
                    + " select id,'refs/heads/main',base_commit,candidate_commit,candidate_sha256,evidence_sha256"
                    + " from workflow_run where id=?", id);
            jdbc.update("update workflow_run set state='PROMOTED' where id=?", id);
        }
        flyway(null).migrate();
        assertEquals(2, jdbc.queryForObject("select count(*) from promotion", Integer.class));
        assertEquals(former, jdbc.queryForObject("select approver from approval where run_id=? and role='OWNER'",
                String.class, approved));
    }

    /**
     * One run written with the released schema's own rules (no engine code): it walks the
     * released state graph and the approval and promotion triggers check every step.
     */
    private UUID releasedRun(String name, String owner, String upTo, boolean demo) {
        UUID id = UUID.randomUUID();
        String text = "released run " + name;
        String sha = Digests.sha256(text.getBytes(java.nio.charset.StandardCharsets.UTF_8));
        String hex = Digests.sha256(name.getBytes(java.nio.charset.StandardCharsets.UTF_8));
        boolean hasDemo = jdbc.queryForObject("select count(*) from information_schema.columns where table_name = 'workflow_run'"
                + " and column_name = 'demo_mode'", Integer.class) == 1;
        if (hasDemo) {
            jdbc.update("insert into workflow_run (id, scenario, requirement_text, requirement_sha256, fixture_path, worker, demo_mode)"
                    + " values (?, 'greenfield-short-code', ?, ?, '/released/fixture.json', 'claude', ?)", id, text, sha, demo);
        } else {
            jdbc.update("insert into workflow_run (id, scenario, requirement_text, requirement_sha256, fixture_path, worker)"
                    + " values (?, 'greenfield-short-code', ?, ?, '/released/fixture.json', 'claude')", id, text, sha);
        }
        List<String> path = List.of("PLANNED", "PROPOSED", "VERIFIED", "AWAITING_TECHNICAL_REVIEW", "AWAITING_OWNER_APPROVAL",
                "APPROVED", "PROMOTED");
        for (String state : path) {
            if (upTo.equals("REJECTED") && state.equals("AWAITING_OWNER_APPROVAL")) {
                jdbc.update("insert into approval (run_id, role, approver, decision, requirement_sha256, patch_sha256, candidate_sha256,"
                        + " evidence_sha256, candidate_commit) select id, 'TECHNICAL', 'codex', 'REJECT', requirement_sha256, patch_sha256,"
                        + " candidate_sha256, evidence_sha256, candidate_commit from workflow_run where id = ?", id);
                jdbc.update("update workflow_run set state = 'REJECTED', failure_reason = 'rejected at review' where id = ?", id);
                return id;
            }
            switch (state) {
                case "PLANNED" -> jdbc.update("update workflow_run set state = 'PLANNED', plan = '{\"released\": true}'::jsonb where id = ?", id);
                case "PROPOSED" -> jdbc.update("update workflow_run set state = 'PROPOSED', proposal_sha256 = ? where id = ?", hex, id);
                case "AWAITING_TECHNICAL_REVIEW" -> jdbc.update("update workflow_run set state = ?, patch_sha256 = ?, candidate_sha256 = ?,"
                        + " evidence_sha256 = ?, base_commit = ?, candidate_commit = ? where id = ?", state, hex, hex, hex,
                        "a".repeat(40), "b".repeat(40), id);
                case "AWAITING_OWNER_APPROVAL" -> {
                    approveReleased(id, "TECHNICAL", "codex");
                    jdbc.update("update workflow_run set state = ? where id = ?", state, id);
                }
                case "APPROVED" -> {
                    approveReleased(id, "OWNER", owner);
                    jdbc.update("update workflow_run set state = ? where id = ?", state, id);
                }
                case "PROMOTED" -> {
                    jdbc.update("insert into promotion (run_id, target_ref, previous_commit, candidate_commit, candidate_sha256,"
                            + " evidence_sha256) select id, 'refs/heads/main', base_commit, candidate_commit, candidate_sha256,"
                            + " evidence_sha256 from workflow_run where id = ?", id);
                    jdbc.update("update workflow_run set state = ? where id = ?", state, id);
                }
                default -> jdbc.update("update workflow_run set state = ? where id = ?", state, id);
            }
            if (state.equals(upTo)) {
                return id;
            }
        }
        return id;
    }

    private void approveReleased(UUID id, String role, String approver) {
        jdbc.update("insert into approval (run_id, role, approver, decision, requirement_sha256, patch_sha256, candidate_sha256,"
                + " evidence_sha256, candidate_commit) select id, ?, ?, 'APPROVE', requirement_sha256, patch_sha256, candidate_sha256,"
                + " evidence_sha256, candidate_commit from workflow_run where id = ?", role, approver, id);
    }

    private List<Map<String, Object>> approvals() {
        return jdbc.queryForList("select id, run_id, role, approver, decision, requirement_sha256, patch_sha256,"
                + " candidate_sha256, evidence_sha256, candidate_commit, decided_at"
                + (jdbc.queryForObject("select count(*) from information_schema.columns where table_name = 'approval'"
                        + " and column_name = 'provenance'", Integer.class) == 1 ? ", provenance" : "")
                + " from approval order by id");
    }
}
