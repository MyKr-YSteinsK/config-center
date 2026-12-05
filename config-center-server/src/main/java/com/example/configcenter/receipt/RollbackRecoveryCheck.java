package com.example.configcenter.receipt;

import com.example.configcenter.dto.request.RollbackConfigRequest;
import com.example.configcenter.dto.request.RollbackFeatureRequest;
import com.example.configcenter.dto.response.ConfigItemDto;
import com.example.configcenter.dto.response.FeatureFlagDto;
import com.example.configcenter.web.WriteHttpAdapter;
import com.fasterxml.jackson.core.StreamReadFeature;
import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.json.JsonMapper;
import jakarta.validation.Validation;
import jakarta.validation.Validator;
import org.springframework.dao.DataAccessException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.SingleConnectionDataSource;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import java.util.Properties;
import java.util.Set;
import java.util.function.Function;
import java.util.regex.Pattern;

import static org.springframework.dao.support.DataAccessUtils.singleResult;

/** Local operator command for inspecting original rollbacks without submitting them. */
public final class RollbackRecoveryCheck {
    private static final String USAGE = "Arguments: <MySQL port> <database> <Idempotency-Key> <original rollback JSON file>";
    private static final String BATCH_USAGE = "Batch arguments: --batch <MySQL port> <database> <JSON file of number/request pairs>";
    private static final String USER = "CONFIG_CENTER_READONLY_USER";
    private static final String PASSWORD = "CONFIG_CENTER_READONLY_PASSWORD";
    private static final Pattern DATABASE = Pattern.compile("[A-Za-z0-9_]{1,64}");
    private static final Pattern KEY = Pattern.compile(WriteHttpAdapter.KEY_PATTERN);
    private static final JsonMapper JSON = JsonMapper.builder()
            .enable(StreamReadFeature.STRICT_DUPLICATE_DETECTION)
            .enable(DeserializationFeature.FAIL_ON_TRAILING_TOKENS)
            .build();
    private static final WriteReceiptCodec CODEC = new WriteReceiptCodec(JSON);

    private RollbackRecoveryCheck() {}

    public static void main(String[] args) {
        if (args.length == 1 && "--help".equals(args[0])) {
            System.out.println(USAGE);
            System.out.println(BATCH_USAGE);
            System.out.println("Use key for a configuration rollback or name for a feature flag rollback.");
            System.out.println("Use a non-root MySQL reader via " + USER + " and " + PASSWORD + ".");
            return;
        }
        // Keep validation diagnostics on stderr so stdout holds a single JSON report.
        System.setProperty("org.jboss.logging.provider", "jdk");
        Options options;
        try {
            options = options(args, System.getenv());
        } catch (InvalidBatchEntry invalid) {
            System.err.println(invalid.getMessage());
            System.exit(1);
            return;
        } catch (IOException | IllegalArgumentException failure) {
            System.err.println("Supply valid arguments, a request file and non-root reader credentials.");
            System.err.println(USAGE);
            System.err.println(BATCH_USAGE);
            System.exit(1);
            return;
        }

        try {
            List<Report> reports = read(options);
            int matched = (int) reports.stream().filter(item -> item.status() == Status.MATCHING_RECEIPT).count();
            int needsReview = reports.size() - matched;
            Object result = options.batch() ? new BatchReport(reports.size(), matched, needsReview, reports) : reports.get(0);
            System.out.write(JSON.writeValueAsBytes(result));
            System.out.println();
            if (needsReview != 0) {
                System.exit(2);
            }
        } catch (SQLException failure) {
            System.err.printf("Could not read the MySQL snapshot (SQLSTATE %s, vendor code %d).%n",
                    failure.getSQLState(), failure.getErrorCode());
            System.exit(1);
        } catch (DataAccessException | IllegalStateException | IOException failure) {
            System.err.println("Could not verify the read-only MySQL snapshot. Check the V5 schema and SELECT access.");
            System.exit(1);
        }
    }

    private static Options options(String[] args, Map<String, String> environment) throws IOException {
        if (args.length != 4) {
            throw new IllegalArgumentException("Invalid arguments");
        }
        boolean batch = "--batch".equals(args[0]);
        int port = Integer.parseInt(batch ? args[1] : args[0]);
        String database = batch ? args[2] : args[1];
        String user = environment.getOrDefault(USER, "");
        String password = environment.getOrDefault(PASSWORD, "");
        if (port < 1 || port > 65535 || !DATABASE.matcher(database).matches()
                || user.isBlank() || "root".equalsIgnoreCase(user) || password.isEmpty()) {
            throw new IllegalArgumentException("Invalid database, port or reader credentials");
        }
        String content = Files.readString(Path.of(args[3]));
        List<Lookup> lookups = batch ? parseBatch(content) : List.of(new Lookup(number(args[2]), parseRequest(content)));
        return new Options(port, database, user, password, batch, lookups);
    }

    private static String number(String number) {
        if (!KEY.matcher(number).matches()) {
            throw new IllegalArgumentException("Invalid request number");
        }
        return number;
    }

    static List<Lookup> parseBatch(String content) throws IOException {
        JsonNode batch = JSON.readTree(content);
        if (batch == null || !batch.isArray() || batch.isEmpty()) {
            throw new IllegalArgumentException("Expected a non-empty array of rollback requests");
        }
        var lookups = new ArrayList<Lookup>(batch.size());
        try (var factory = Validation.buildDefaultValidatorFactory()) {
            var validator = factory.getValidator();
            for (JsonNode entry : batch) {
                try {
                    if (!entry.isObject() || entry.size() != 2 || !entry.path("number").isTextual()
                            || !entry.has("request")) {
                        throw new IllegalArgumentException("Expected number and request");
                    }
                    lookups.add(new Lookup(number(entry.get("number").textValue()), parseRequest(entry.get("request"), validator)));
                } catch (IOException | IllegalArgumentException invalid) {
                    throw new InvalidBatchEntry(lookups.size() + 1);
                }
            }
        }
        return List.copyOf(lookups);
    }

    static Request parseRequest(String content) throws IOException {
        JsonNode request = JSON.readTree(content);
        try (var factory = Validation.buildDefaultValidatorFactory()) {
            return parseRequest(request, factory.getValidator());
        }
    }

    private static Request parseRequest(JsonNode request, Validator validator) throws IOException {
        if (request == null || !request.isObject() || !request.path("targetVersion").isIntegralNumber()
                || !request.path("targetVersion").canConvertToLong()) {
            throw new IllegalArgumentException("Expected a rollback request with an integer target version");
        }
        boolean config = request.has("key");
        if (config == request.has("name")) {
            throw new IllegalArgumentException("Expected exactly one of key or name");
        }
        for (String field : List.of("app", "env", config ? "key" : "name", "operator", "reason")) {
            JsonNode value = request.get(field);
            if (value != null && !value.isNull() && !value.isTextual()) {
                throw new IllegalArgumentException("Unexpected rollback field type");
            }
        }
        if (config) {
            var body = validatedBody(request, RollbackConfigRequest.class, validator);
            return new Request(WriteIntent.of(body), body.getTargetVersion());
        }
        var body = validatedBody(request, RollbackFeatureRequest.class, validator);
        return new Request(WriteIntent.of(body), body.getTargetVersion());
    }

    private static <T> T validatedBody(JsonNode request, Class<T> type, Validator validator) throws IOException {
        T body = JSON.treeToValue(request, type);
        if (!validator.validate(body).isEmpty()) {
            throw new IllegalArgumentException("Invalid rollback request");
        }
        return body;
    }

    private static List<Report> read(Options options) throws SQLException {
        Properties properties = new Properties();
        properties.setProperty("user", options.user());
        properties.setProperty("password", options.password());
        properties.setProperty("connectTimeout", "5000");
        properties.setProperty("socketTimeout", "8000");
        properties.setProperty("readOnlyPropagatesToServer", "true");
        String url = "jdbc:mysql://127.0.0.1:" + options.port() + "/" + options.database();
        try (Connection connection = DriverManager.getConnection(url, properties)) {
            connection.setTransactionIsolation(Connection.TRANSACTION_REPEATABLE_READ);
            connection.setReadOnly(true);
            connection.setAutoCommit(false);
            var dataSource = new SingleConnectionDataSource(connection, true);
            var jdbc = new JdbcTemplate(dataSource);
            jdbc.setQueryTimeout(5);
            String uuid = jdbc.queryForObject("""
                    SELECT @@server_uuid FROM DUAL
                    WHERE DATABASE() = ? AND @@session.transaction_read_only = 1
                      AND @@session.transaction_isolation = 'REPEATABLE-READ'
                    """, String.class, options.database());
            var snapshot = new Snapshot(jdbc, new WriteReceiptStore(dataSource), options.lookups());
            var reports = new ArrayList<Report>(options.lookups().size());
            for (Lookup lookup : options.lookups()) {
                var intent = lookup.request().intent();
                var stored = snapshot.receipt(lookup);
                Report report = intent.operation() == WriteIntent.Operation.CONFIG_ROLLBACK
                        ? configReport(options.database(), uuid, snapshot, lookup, stored)
                        : flagReport(options.database(), uuid, snapshot, lookup, stored);
                reports.add(report);
            }
            connection.rollback();
            return reports;
        }
    }

    private static FlagReport flagReport(String database, String uuid, Snapshot snapshot, Lookup lookup,
                                         WriteReceiptStore.Stored stored) {
        var request = lookup.request();
        var intent = request.intent();
        var finding = inspectFlagReceipt(stored, intent);
        var state = snapshot.flag(new ObjectTarget(intent, request.targetVersion()));
        return new FlagReport(database, uuid, intent.app(), intent.env(), intent.objectName(), lookup.number(),
                request.targetVersion(), finding.status(), finding.receipt(), state.current(), state.target());
    }

    static ReceiptFinding<FlagSummary> inspectFlagReceipt(WriteReceiptStore.Stored stored, WriteIntent intent) {
        return inspectReceipt(stored, intent, FeatureFlagDto.class, flag ->
                new FlagSummary(flag.getVersion(), flag.isEnabled(), flag.getRolloutPercentage(),
                        flag.getAllowlist() == null ? null : flag.getAllowlist().size()));
    }

    private static ConfigReport configReport(String database, String uuid, Snapshot snapshot, Lookup lookup,
                                             WriteReceiptStore.Stored stored) {
        var request = lookup.request();
        var intent = request.intent();
        var finding = inspectReceipt(stored, intent, ConfigItemDto.class, item -> new ConfigSummary(item.getVersion()));
        var state = snapshot.config(new ObjectTarget(intent, request.targetVersion()));
        long revision = snapshot.revision(new Scope(intent.app(), intent.env()));
        return new ConfigReport(database, uuid, intent.app(), intent.env(), intent.objectName(),
                lookup.number(), request.targetVersion(), finding.status(), finding.receipt(),
                state.current(), state.target(), revision, state.currentMatchesTarget());
    }

    static <T, S> ReceiptFinding<S> inspectReceipt(WriteReceiptStore.Stored stored, WriteIntent intent, Class<T> type,
                                                  Function<T, S> summarize) {
        if (stored == null) {
            return new ReceiptFinding<>(Status.NO_RECEIPT, null);
        }
        try {
            if (!IdempotentWrites.matchesReceipt(stored, intent)) {
                return new ReceiptFinding<>(Status.DIFFERENT_REQUEST, null);
            }
            return new ReceiptFinding<>(Status.MATCHING_RECEIPT, summarize.apply(CODEC.decode(stored.snapshot(), intent, type)));
        } catch (IllegalStateException damaged) {
            return new ReceiptFinding<>(Status.INVALID_RECEIPT, null);
        }
    }

    private static FlagSummary summarizeFlag(ResultSet row, int versionColumn) throws SQLException {
        return new FlagSummary(row.getLong(versionColumn), row.getBoolean(versionColumn + 1),
                row.getInt(versionColumn + 2), row.getObject(versionColumn + 3, Integer.class));
    }

    private static ConfigContent readConfig(ResultSet row, int versionColumn) throws SQLException {
        return new ConfigContent(row.getLong(versionColumn), row.getString(versionColumn + 1),
                row.getString(versionColumn + 2));
    }

    // Every entry here was read using the same read-only transaction.
    private static final class Snapshot {
        private final JdbcTemplate jdbc;
        private final WriteReceiptStore store;
        private final Set<ReceiptKey> repeatedReceipts = new HashSet<>();
        private final Map<ReceiptKey, Optional<WriteReceiptStore.Stored>> receipts = new HashMap<>();
        private final Map<ObjectTarget, ConfigState> configs = new HashMap<>();
        private final Map<ObjectTarget, FlagState> flags = new HashMap<>();
        private final Map<Scope, Long> revisions = new HashMap<>();

        private Snapshot(JdbcTemplate jdbc, WriteReceiptStore store, List<Lookup> lookups) {
            this.jdbc = jdbc;
            this.store = store;
            var seen = new HashSet<ReceiptKey>();
            for (Lookup lookup : lookups) {
                var key = new ReceiptKey(lookup);
                if (!seen.add(key)) {
                    repeatedReceipts.add(key);
                }
            }
        }

        WriteReceiptStore.Stored receipt(Lookup lookup) {
            var key = new ReceiptKey(lookup);
            // Retain raw payloads only when another lookup can use the same scoped number.
            if (repeatedReceipts.contains(key)) {
                return receipts.computeIfAbsent(key, ignored -> readReceipt(lookup)).orElse(null);
            }
            return readReceipt(lookup).orElse(null);
        }

        private Optional<WriteReceiptStore.Stored> readReceipt(Lookup lookup) {
            return store.find(lookup.request().intent(), lookup.number().getBytes(StandardCharsets.US_ASCII));
        }

        ConfigState config(ObjectTarget key) {
            return configs.computeIfAbsent(key, this::readConfigState);
        }

        private ConfigState readConfigState(ObjectTarget key) {
            var current = singleResult(jdbc.query("""
                    SELECT id, version, config_value, description
                    FROM config_item WHERE app=? AND env=? AND config_key=?
                    """, (row, index) -> new CurrentConfig(row.getLong(1), readConfig(row, 2)),
                    key.app(), key.env(), key.name()));
            // History belongs to the current row, including entries that keep an older spelling.
            var target = current == null ? null : singleResult(jdbc.query("""
                    SELECT version, config_value, description
                    FROM config_item_history WHERE owner_id=? AND version=?
                    """, (row, index) -> readConfig(row, 1), current.id(), key.version()));
            return new ConfigState(current == null ? null : new ConfigSummary(current.config().version()),
                    target == null ? null : new ConfigSummary(target.version()),
                    target == null ? null : current.config().sameSettings(target));
        }

        FlagState flag(ObjectTarget key) {
            return flags.computeIfAbsent(key, this::readFlagState);
        }

        private FlagState readFlagState(ObjectTarget key) {
            var current = singleResult(jdbc.query("""
                    SELECT id, version, enabled, rollout_percentage, JSON_LENGTH(allowlist_json)
                    FROM feature_flag WHERE app=? AND env=? AND name=?
                    """, (row, index) -> new CurrentFlag(row.getLong(1), summarizeFlag(row, 2)),
                    key.app(), key.env(), key.name()));
            FlagSummary target = current == null ? null : singleResult(jdbc.query("""
                    SELECT version, enabled, rollout_percentage, JSON_LENGTH(allowlist_json)
                    FROM feature_flag_history WHERE owner_id=? AND version=?
                    """, (row, index) -> summarizeFlag(row, 1), current.id(), key.version()));
            return new FlagState(current == null ? null : current.flag(), target);
        }

        long revision(Scope scope) {
            return revisions.computeIfAbsent(scope, key -> {
                Long revision = singleResult(jdbc.query("""
                        SELECT revision FROM config_namespace_revision WHERE app=? AND env=?
                        """, (row, index) -> row.getLong(1), key.app(), key.env()));
                return revision == null ? 0L : revision;
            });
        }
    }

    private record Scope(String app, String env) {}

    private record ReceiptKey(String app, String env, String number) {
        ReceiptKey(Lookup lookup) {
            this(lookup.request().intent().app(), lookup.request().intent().env(), lookup.number());
        }
    }

    private record ObjectTarget(String app, String env, String name, long version) {
        ObjectTarget(WriteIntent intent, long version) {
            this(intent.app(), intent.env(), intent.objectName(), version);
        }
    }

    private record ConfigState(ConfigSummary current, ConfigSummary target, Boolean currentMatchesTarget) {}

    private record FlagState(FlagSummary current, FlagSummary target) {}

    enum Status {
        MATCHING_RECEIPT, NO_RECEIPT, DIFFERENT_REQUEST, INVALID_RECEIPT
    }

    record Request(WriteIntent intent, long targetVersion) {}

    record Lookup(String number, Request request) {}

    record ReceiptFinding<S>(Status status, S receipt) {}

    record FlagSummary(long version, boolean enabled, int rolloutPercentage, Integer allowlistCount) {}

    private record CurrentFlag(long id, FlagSummary flag) {}

    record ConfigSummary(long version) {}

    private record CurrentConfig(long id, ConfigContent config) {}

    private record ConfigContent(long version, String value, String description) {
        boolean sameSettings(ConfigContent other) {
            return Objects.equals(value, other.value) && Objects.equals(description, other.description);
        }
    }

    private record Options(int port, String database, String user, String password, boolean batch, List<Lookup> lookups) {
        // Avoid retaining credentials in a printable record representation.
        @Override
        public String toString() {
            return "Options[port=" + port + ", database=" + database + "]";
        }
    }

    private interface Report {
        Status status();
    }

    private record BatchReport(int total, int matched, int needsReview, List<Report> reports) {}

    private static final class InvalidBatchEntry extends IllegalArgumentException {
        InvalidBatchEntry(int position) {
            super("Invalid rollback request at batch entry " + position + ".");
        }
    }

    private record FlagReport(String database, String serverUuid, String app, String env, String name, String number,
                              long targetVersion, Status status, FlagSummary receipt, FlagSummary current,
                              FlagSummary target) implements Report {}

    private record ConfigReport(String database, String serverUuid, String app, String env, String key, String number,
                                long targetVersion, Status status, ConfigSummary receipt, ConfigSummary current,
                                ConfigSummary target, long namespaceRevision, Boolean currentMatchesTarget) implements Report {}
}
