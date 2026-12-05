package com.example.configcenter.receipt;

import com.example.configcenter.dto.request.RollbackFeatureRequest;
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
import java.util.Properties;
import java.util.regex.Pattern;

import static org.springframework.dao.support.DataAccessUtils.singleResult;

/** Local operator command for looking up an original feature rollback without submitting it. */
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

    static RollbackFeatureRequest parseRequest(String content) throws IOException {
        JsonNode request = JSON.readTree(content);
        if (request == null || !request.isObject() || !request.path("targetVersion").isIntegralNumber()
                || !request.path("targetVersion").canConvertToLong()) {
            throw new IllegalArgumentException("Expected a rollback request with an integer target version");
        }
        for (String field : List.of("app", "env", "name", "operator", "reason")) {
            JsonNode value = request.get(field);
            if (value != null && !value.isNull() && !value.isTextual()) {
                throw new IllegalArgumentException("Unexpected rollback field type");
            }
        }
        RollbackFeatureRequest body = JSON.treeToValue(request, RollbackFeatureRequest.class);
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
        var body = options.body();
        var intent = WriteIntent.of(body);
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
            var finding = inspectReceipt(stored.orElse(null), intent);
            var current = singleResult(jdbc.query("""
                    SELECT id, version, enabled, rollout_percentage, JSON_LENGTH(allowlist_json)
                    FROM feature_flag WHERE app=? AND env=? AND name=?
                    """, (row, index) -> new CurrentFlag(row.getLong(1), summarize(row, 2)),
                    body.getApp(), body.getEnv(), body.getName()));
            // The current row owns the history, including rows originally written under an older spelling.
            FlagSummary target = current == null ? null : singleResult(jdbc.query("""
                    SELECT version, enabled, rollout_percentage, JSON_LENGTH(allowlist_json)
                    FROM feature_flag_history WHERE owner_id=? AND version=?
                    """, (row, index) -> summarize(row, 1), current.id(), body.getTargetVersion()));
            connection.rollback();
            return new Report(options.database(), uuid, body.getApp(), body.getEnv(), body.getName(), options.number(),
                    body.getTargetVersion(), finding.status(), finding.receipt(), current == null ? null : current.flag(),
                    target);
        }
    }

    static ReceiptFinding inspectReceipt(WriteReceiptStore.Stored stored, WriteIntent intent) {
        if (stored == null) {
            return new ReceiptFinding(Status.NO_RECEIPT, null);
        }
        try {
            if (!IdempotentWrites.matchesReceipt(stored, intent)) {
                return new ReceiptFinding(Status.DIFFERENT_REQUEST, null);
            }
            var flag = CODEC.decode(stored.snapshot(), intent, FeatureFlagDto.class);
            var summary = new FlagSummary(flag.getVersion(), flag.isEnabled(), flag.getRolloutPercentage(),
                    flag.getAllowlist() == null ? null : flag.getAllowlist().size());
            return new ReceiptFinding(Status.MATCHING_RECEIPT, summary);
        } catch (IllegalStateException damaged) {
            return new ReceiptFinding(Status.INVALID_RECEIPT, null);
        }
    }

    private static FlagSummary summarize(ResultSet row, int versionColumn) throws SQLException {
        return new FlagSummary(row.getLong(versionColumn), row.getBoolean(versionColumn + 1),
                row.getInt(versionColumn + 2), row.getObject(versionColumn + 3, Integer.class));
    }

    enum Status {
        MATCHING_RECEIPT, NO_RECEIPT, DIFFERENT_REQUEST, INVALID_RECEIPT
    }

    record ReceiptFinding(Status status, FlagSummary receipt) {}

    record FlagSummary(long version, boolean enabled, int rolloutPercentage, Integer allowlistCount) {}

    private record CurrentFlag(long id, FlagSummary flag) {}

    private record Options(int port, String database, String user, String password, String number,
                           RollbackFeatureRequest body) {
        // Avoid retaining credentials in a printable record representation.
        @Override
        public String toString() {
            return "Options[port=" + port + ", database=" + database + "]";
        }
    }

    private record Report(String database, String serverUuid, String app, String env, String name, String number,
                          long targetVersion, Status status, FlagSummary receipt, FlagSummary current, FlagSummary target) {}
}
