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
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Properties;
import java.util.function.Function;
import java.util.regex.Pattern;

import static org.springframework.dao.support.DataAccessUtils.singleResult;

/** Local operator command for inspecting an original rollback without submitting it. */
public final class RollbackRecoveryCheck {
    private static final String USAGE = "Arguments: <MySQL port> <database> <Idempotency-Key> <original rollback JSON file>";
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
            System.out.println("Use key for a configuration rollback or name for a feature flag rollback.");
            System.out.println("Use a non-root MySQL reader via " + USER + " and " + PASSWORD + ".");
            return;
        }
        // Keep validation diagnostics on stderr so stdout holds a single JSON report.
        System.setProperty("org.jboss.logging.provider", "jdk");
        Options options;
        try {
            options = options(args, System.getenv());
        } catch (IOException | IllegalArgumentException failure) {
            System.err.println(USAGE + ". Supply a valid request file and the non-root reader credentials.");
            System.exit(1);
            return;
        }

        try {
            Report report = read(options);
            System.out.write(JSON.writeValueAsBytes(report));
            System.out.println();
            if (report.status() != Status.MATCHING_RECEIPT) {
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
        if (args.length != 4 || !DATABASE.matcher(args[1]).matches() || !KEY.matcher(args[2]).matches()) {
            throw new IllegalArgumentException("Invalid arguments");
        }
        int port = Integer.parseInt(args[0]);
        String user = environment.getOrDefault(USER, "");
        String password = environment.getOrDefault(PASSWORD, "");
        if (port < 1 || port > 65535 || user.isBlank() || "root".equalsIgnoreCase(user) || password.isEmpty()) {
            throw new IllegalArgumentException("Invalid port or reader credentials");
        }
        return new Options(port, args[1], user, password, args[2], parseRequest(Files.readString(Path.of(args[3]))));
    }

    static Request parseRequest(String content) throws IOException {
        JsonNode request = JSON.readTree(content);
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
            var body = validatedBody(request, RollbackConfigRequest.class);
            return new Request(WriteIntent.of(body), body.getTargetVersion());
        }
        var body = validatedBody(request, RollbackFeatureRequest.class);
        return new Request(WriteIntent.of(body), body.getTargetVersion());
    }

    private static <T> T validatedBody(JsonNode request, Class<T> type) throws IOException {
        T body = JSON.treeToValue(request, type);
        try (var factory = Validation.buildDefaultValidatorFactory()) {
            if (!factory.getValidator().validate(body).isEmpty()) {
                throw new IllegalArgumentException("Invalid rollback request");
            }
        }
        return body;
    }

    private static Report read(Options options) throws SQLException {
        Properties properties = new Properties();
        properties.setProperty("user", options.user());
        properties.setProperty("password", options.password());
        properties.setProperty("connectTimeout", "5000");
        properties.setProperty("socketTimeout", "8000");
        properties.setProperty("readOnlyPropagatesToServer", "true");
        var intent = options.request().intent();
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
            var stored = new WriteReceiptStore(dataSource).find(intent, options.number().getBytes(StandardCharsets.US_ASCII));
            var report = intent.operation() == WriteIntent.Operation.CONFIG_ROLLBACK
                    ? configReport(options, uuid, jdbc, stored.orElse(null))
                    : flagReport(options, uuid, jdbc, stored.orElse(null));
            connection.rollback();
            return report;
        }
    }

    private static FlagReport flagReport(Options options, String uuid, JdbcTemplate jdbc, WriteReceiptStore.Stored stored) {
        var request = options.request();
        var intent = request.intent();
        var finding = inspectFlagReceipt(stored, intent);
        var current = singleResult(jdbc.query("""
                SELECT id, version, enabled, rollout_percentage, JSON_LENGTH(allowlist_json)
                FROM feature_flag WHERE app=? AND env=? AND name=?
                """, (row, index) -> new CurrentFlag(row.getLong(1), summarizeFlag(row, 2)),
                intent.app(), intent.env(), intent.objectName()));
        FlagSummary target = current == null ? null : singleResult(jdbc.query("""
                SELECT version, enabled, rollout_percentage, JSON_LENGTH(allowlist_json)
                FROM feature_flag_history WHERE owner_id=? AND version=?
                """, (row, index) -> summarizeFlag(row, 1), current.id(), request.targetVersion()));
        return new FlagReport(options.database(), uuid, intent.app(), intent.env(), intent.objectName(), options.number(),
                request.targetVersion(), finding.status(), finding.receipt(), current == null ? null : current.flag(), target);
    }

    static ReceiptFinding<FlagSummary> inspectFlagReceipt(WriteReceiptStore.Stored stored, WriteIntent intent) {
        return inspectReceipt(stored, intent, FeatureFlagDto.class, flag ->
                new FlagSummary(flag.getVersion(), flag.isEnabled(), flag.getRolloutPercentage(),
                        flag.getAllowlist() == null ? null : flag.getAllowlist().size()));
    }

    private static ConfigReport configReport(Options options, String uuid, JdbcTemplate jdbc, WriteReceiptStore.Stored stored) {
        var request = options.request();
        var intent = request.intent();
        var finding = inspectReceipt(stored, intent, ConfigItemDto.class, item -> new ConfigSummary(item.getVersion()));
        var current = singleResult(jdbc.query("""
                SELECT id, version, config_value, description
                FROM config_item WHERE app=? AND env=? AND config_key=?
                """, (row, index) -> new CurrentConfig(row.getLong(1), readConfig(row, 2)),
                intent.app(), intent.env(), intent.objectName()));
        // History belongs to the current row, including entries that keep an older spelling.
        var target = current == null ? null : singleResult(jdbc.query("""
                SELECT version, config_value, description
                FROM config_item_history WHERE owner_id=? AND version=?
                """, (row, index) -> readConfig(row, 1), current.id(), request.targetVersion()));
        Long revision = singleResult(jdbc.query("""
                SELECT revision FROM config_namespace_revision WHERE app=? AND env=?
                """, (row, index) -> row.getLong(1), intent.app(), intent.env()));
        Boolean matches = target == null ? null : current.config().sameSettings(target);
        return new ConfigReport(options.database(), uuid, intent.app(), intent.env(), intent.objectName(),
                options.number(), request.targetVersion(), finding.status(), finding.receipt(),
                current == null ? null : new ConfigSummary(current.config().version()),
                target == null ? null : new ConfigSummary(target.version()), revision == null ? 0L : revision, matches);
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

    enum Status {
        MATCHING_RECEIPT, NO_RECEIPT, DIFFERENT_REQUEST, INVALID_RECEIPT
    }

    record Request(WriteIntent intent, long targetVersion) {}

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

    private record Options(int port, String database, String user, String password, String number,
                           Request request) {
        // Avoid retaining credentials in a printable record representation.
        @Override
        public String toString() {
            return "Options[port=" + port + ", database=" + database + "]";
        }
    }

    private interface Report {
        Status status();
    }

    private record FlagReport(String database, String serverUuid, String app, String env, String name, String number,
                              long targetVersion, Status status, FlagSummary receipt, FlagSummary current,
                              FlagSummary target) implements Report {}

    private record ConfigReport(String database, String serverUuid, String app, String env, String key, String number,
                                long targetVersion, Status status, ConfigSummary receipt, ConfigSummary current,
                                ConfigSummary target, long namespaceRevision, Boolean currentMatchesTarget) implements Report {}
}
