package com.example.configcenter.consumer;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.ObjectReader;

import java.io.IOException;
import java.net.URI;
import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.net.http.HttpTimeoutException;
import java.time.Duration;
import java.util.HashMap;
import java.util.Map;
import java.util.Objects;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.regex.Pattern;

import static java.nio.charset.StandardCharsets.UTF_8;

/** Reads configuration and evaluates flags over the existing HTTP API for one exact namespace. */
public final class ConfigCenterReader {

    private static final ObjectReader JSON = new ObjectMapper().reader()
            .with(DeserializationFeature.FAIL_ON_TRAILING_TOKENS);
    private static final Pattern ENTITY_TAG = Pattern.compile("(?:W/)?\"[!#-~]*\"");

    private final String app;
    private final String env;
    private final URI configUri;
    private final String evaluationUrl;
    private final HttpClient http;
    private final long timeoutNanos;

    public ConfigCenterReader(URI baseUri, String app, String env, Duration timeout) {
        this.app = Objects.requireNonNull(app, "app");
        this.env = Objects.requireNonNull(env, "env");
        String base = baseAddress(baseUri);
        String scope = "?app=" + encode(app) + "&env=" + encode(env);
        configUri = URI.create(base + "/api/configs" + scope);
        evaluationUrl = base + "/api/features/evaluate" + scope;
        timeoutNanos = Objects.requireNonNull(timeout, "timeout").toNanos();
        http = HttpClient.newBuilder()
                .connectTimeout(timeout)
                .followRedirects(HttpClient.Redirect.NEVER)
                .build();
    }

    public Snapshot read() throws IOException, InterruptedException {
        return readSnapshot(null);
    }

    /** Returns the supplied snapshot on a matching 304. Every 200 builds a new snapshot. */
    public Snapshot refresh(Snapshot previous) throws IOException, InterruptedException {
        Objects.requireNonNull(previous, "previous");
        if (!configUri.equals(previous.source)) {
            throw new IllegalArgumentException("Snapshot belongs to a different config endpoint");
        }
        return readSnapshot(previous);
    }

    public Decision evaluate(String flag, String userId) throws IOException, InterruptedException {
        URI uri = URI.create(evaluationUrl + "&name=" + encode(flag) + "&userId=" + encode(userId));
        HttpResponse<String> response = get(uri, null);
        JsonNode data = responseData(response);
        JsonNode enabled = data.path("enabled");
        JsonNode bucket = data.path("bucket");
        String explanation = data.path("decision").textValue();
        if (!flag.equals(data.path("name").textValue()) || !userId.equals(data.path("userId").textValue())
                || !enabled.isBoolean() || !bucket.isIntegralNumber() || !bucket.canConvertToInt()
                || bucket.intValue() < -1 || bucket.intValue() > 99 || explanation == null || explanation.isBlank()) {
            throw failure(response, "Invalid feature evaluation");
        }
        return new Decision(enabled.booleanValue(), bucket.intValue(), explanation);
    }

    private Snapshot readSnapshot(Snapshot previous) throws IOException, InterruptedException {
        String validator = previous == null ? null : previous.etag;
        HttpResponse<String> response = get(configUri, validator);
        String etag = response.headers().firstValue("ETag").orElse(null);
        if (response.statusCode() == 304) {
            if (validator == null || (etag != null && !sameEntityTag(validator, etag))) {
                throw failure(response, "Invalid conditional configuration response");
            }
            return previous;
        }
        JsonNode data = responseData(response);
        if (!data.isArray()) {
            throw failure(response, "Expected a configuration list");
        }
        Map<String, Setting> settings = new HashMap<>();
        for (JsonNode row : data) {
            String key = row.path("key").textValue();
            String value = row.path("value").textValue();
            JsonNode version = row.path("version");
            if (!app.equals(row.path("app").textValue()) || !env.equals(row.path("env").textValue())
                    || key == null || key.isBlank() || value == null || !version.isIntegralNumber()
                    || !version.canConvertToLong() || version.longValue() < 1) {
                throw failure(response, "Invalid configuration entry");
            }
            if (settings.putIfAbsent(key, new Setting(value, version.longValue())) != null) {
                throw failure(response, "Duplicate configuration key");
            }
        }
        return new Snapshot(configUri, entityTag(etag), settings);
    }

    private HttpResponse<String> get(URI uri, String validator) throws IOException, InterruptedException {
        var request = HttpRequest.newBuilder(uri).header("Accept", "application/json").GET();
        if (validator != null) {
            request.header("If-None-Match", validator);
        }
        var pending = http.sendAsync(request.build(), HttpResponse.BodyHandlers.ofString(UTF_8));
        try {
            return pending.get(timeoutNanos, TimeUnit.NANOSECONDS);
        } catch (InterruptedException interrupted) {
            pending.cancel(true);
            throw interrupted;
        } catch (TimeoutException timeout) {
            pending.cancel(true);
            throw new HttpTimeoutException("Configuration center response timed out");
        } catch (ExecutionException failed) {
            if (failed.getCause() instanceof IOException transportFailure) {
                throw transportFailure;
            }
            throw new IOException("Configuration center request failed", failed.getCause());
        }
    }

    private static JsonNode responseData(HttpResponse<String> response) throws ResponseException {
        if (response.statusCode() != 200) {
            throw failure(response, "Configuration center returned HTTP " + response.statusCode());
        }
        JsonNode root;
        try {
            root = JSON.readTree(response.body());
        } catch (JsonProcessingException malformed) {
            throw failure(response, "Invalid configuration center JSON");
        }
        if (root == null || !root.isObject()) {
            throw failure(response, "Invalid configuration center response envelope");
        }
        JsonNode code = root.path("code");
        JsonNode data = root.path("data");
        if (!code.isIntegralNumber() || !code.canConvertToInt() || code.intValue() != 0
                || data.isMissingNode() || data.isNull()) {
            throw failure(response, "Invalid configuration center response envelope");
        }
        return data;
    }

    private static ResponseException failure(HttpResponse<?> response, String message) {
        return new ResponseException(message, response.statusCode(), response.headers().firstValue("X-Trace-Id").orElse(null));
    }

    private static String entityTag(String value) {
        return value != null && ENTITY_TAG.matcher(value).matches() ? value : null;
    }

    private static boolean sameEntityTag(String expected, String actual) {
        return entityTag(actual) != null && expected.substring(expected.indexOf('"'))
                .equals(actual.substring(actual.indexOf('"')));
    }

    private static String baseAddress(URI base) {
        Objects.requireNonNull(base, "baseUri");
        if (base.getHost() == null || !("http".equalsIgnoreCase(base.getScheme())
                || "https".equalsIgnoreCase(base.getScheme())) || base.getPort() == 0 || base.getPort() > 65535
                || base.getRawUserInfo() != null || base.getRawQuery() != null || base.getRawFragment() != null) {
            throw new IllegalArgumentException("Expected an HTTP or HTTPS base URI without credentials, query or fragment");
        }
        return base.toASCIIString().replaceFirst("/+$", "");
    }

    private static String encode(String value) {
        if (value == null || value.isBlank() || !UTF_8.newEncoder().canEncode(value)) {
            throw new IllegalArgumentException("Expected a non-blank, valid Unicode query value");
        }
        return URLEncoder.encode(value, UTF_8);
    }

    public static final class Snapshot {
        private final URI source;
        private final String etag;
        private final Map<String, Setting> settings;

        private Snapshot(URI source, String etag, Map<String, Setting> settings) {
            this.source = source;
            this.etag = etag;
            this.settings = Map.copyOf(settings);
        }

        public Map<String, Setting> settings() {
            return settings;
        }
    }

    public record Setting(String value, long version) {}

    public record Decision(boolean enabled, int bucket, String explanation) {}

    public static final class ResponseException extends IOException {
        private final int status;
        private final String traceId;

        private ResponseException(String message, int status, String traceId) {
            super(message);
            this.status = status;
            this.traceId = traceId;
        }

        public int status() {
            return status;
        }

        public String traceId() {
            return traceId;
        }
    }
}
