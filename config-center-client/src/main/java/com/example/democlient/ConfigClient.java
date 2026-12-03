package com.example.democlient;

import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.ObjectReader;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.http.HttpHeaders;
import org.springframework.http.ResponseEntity;
import org.springframework.stereotype.Component;

import java.util.regex.Pattern;

@Component
public class ConfigClient {

    private static final Pattern ENTITY_TAG = Pattern.compile("(?:W/)?\"[\\x21\\x23-\\x7e\\x80-\\xff]*\"");

    private final HttpFetcher standardHttp;
    private final HttpFetcher watchHttp;
    private final ConfigCache cache;
    private final ObjectReader json;

    public ConfigClient(
            @Qualifier("standardHttp") HttpFetcher standardHttp,
            @Qualifier("watchHttp") HttpFetcher watchHttp,
            ConfigCache cache,
            ObjectMapper mapper) {
        this.standardHttp = standardHttp;
        this.watchHttp = watchHttp;
        this.cache = cache;
        this.json = mapper.reader().with(DeserializationFeature.FAIL_ON_TRAILING_TOKENS);
    }

    public FetchResult fetchConfigs(String url) throws InterruptedException {
        return readConfigs(url).result();
    }

    ReadResult readConfigs(String url) throws InterruptedException {
        ReliableHttp.checkInterrupted();
        HttpDiskCache.Entry cached = usableCachedConfig(cache.get(url));
        String validator = cached == null ? null : entityTag(cached.etag);

        ResponseEntity<String> response;
        try {
            response = standardHttp.getWithRetry(url, validator);
        } catch (HttpRequestFailedException e) {
            ReliableHttp.checkInterrupted();
            if (e.isCacheFallbackAllowed() && cached != null) {
                return new ReadResult(new FetchResult(cached.body, true, false), e);
            }
            throw e;
        }
        ReliableHttp.checkInterrupted();

        int status = response.getStatusCode().value();
        if (status == 304) {
            if (cached == null) {
                throw HttpRequestFailedException.forResponse("HTTP_304_WITHOUT_VALID_CACHE", response, false);
            }
            if (validator == null) {
                throw HttpRequestFailedException.forResponse("HTTP_304_WITHOUT_REQUEST_VALIDATOR", response, false);
            }
            String responseTag = response.getHeaders().getFirst(HttpHeaders.ETAG);
            if (responseTag != null && !weakTagMatches(validator, entityTag(responseTag))) {
                throw HttpRequestFailedException.forResponse("HTTP_304_ETAG_MISMATCH", response, false);
            }
            return new ReadResult(new FetchResult(cached.body, true, true), null);
        }
        if (status != 200) {
            throw HttpRequestFailedException.forResponse("HTTP_" + status, response, false);
        }

        String body = response.getBody();
        requireConfigList(body, response.getHeaders());
        ReliableHttp.checkInterrupted();
        cache.put(url, response.getHeaders().getETag(), body);
        return new ReadResult(new FetchResult(body, false, false), null);
    }

    private static String entityTag(String value) {
        if (value == null) {
            return null;
        }
        String tag = value.trim();
        return ENTITY_TAG.matcher(tag).matches() ? tag : null;
    }

    private static boolean weakTagMatches(String validator, String responseTag) {
        return responseTag != null && validator.substring(validator.indexOf('"'))
                .equals(responseTag.substring(responseTag.indexOf('"')));
    }

    private HttpDiskCache.Entry usableCachedConfig(HttpDiskCache.Entry cached) {
        if (cached == null || cached.body == null) {
            return null;
        }

        try {
            requireConfigList(cached.body, HttpHeaders.EMPTY);
            return cached;
        } catch (HttpRequestFailedException ignored) {
            return null;
        }
    }

    private void requireConfigList(String body, HttpHeaders headers) {
        JsonNode rows = requireSuccessfulData(body, "CONFIG", headers);
        if (!rows.isArray()) {
            throw protocolError("CONFIG_DATA_TYPE", headers);
        }
        for (JsonNode row : rows) {
            if (!row.isObject()) {
                throw protocolError("CONFIG_ROW_TYPE", headers);
            }
        }
    }

    public WatchResult watchOnce(String watchUrl, String configUrl)
            throws Exception {
        WatchObservation observation = observeWatch(watchUrl);
        FetchResult refreshed = observation.changed() ? fetchConfigs(configUrl) : null;
        return new WatchResult(observation.changed(), observation.latestVersion(), refreshed);
    }

    WatchObservation observeWatch(String url) throws InterruptedException {
        ReliableHttp.checkInterrupted();
        var result = watchHttp instanceof RetryReportingFetcher reporting
                ? reporting.getWithRetryResult(url, null)
                : new RetryReportingFetcher.Result(watchHttp.getWithRetry(url, null), false);
        ResponseEntity<String> response = result.response();
        ReliableHttp.checkInterrupted();
        int status = response.getStatusCode().value();
        if (status != 200) {
            throw HttpRequestFailedException.forResponse("HTTP_" + status + "_UNEXPECTED_WATCH_STATUS", response, false);
        }
        HttpHeaders headers = response.getHeaders();
        JsonNode data = requireSuccessfulData(response.getBody(), "WATCH", headers);
        if (!data.isObject()) {
            throw protocolError("WATCH_DATA_TYPE", headers);
        }

        JsonNode changedNode = data.get("changed");
        JsonNode latestVersionNode = data.get("latestVersion");
        if (changedNode == null || !changedNode.isBoolean()) {
            throw protocolError("WATCH_CHANGED_TYPE", headers);
        }
        if (latestVersionNode == null || !latestVersionNode.isIntegralNumber()
                || !latestVersionNode.canConvertToLong() || latestVersionNode.longValue() < 0) {
            throw protocolError("WATCH_LATEST_VERSION_TYPE", headers);
        }

        return new WatchObservation(changedNode.booleanValue(), latestVersionNode.longValue(), result.retried());
    }

    JsonNode requireFeatureEvaluation(ResponseEntity<String> response, String name, String userId) {
        int status = response.getStatusCode().value();
        if (status != 200) {
            throw HttpRequestFailedException.forResponse("HTTP_" + status + "_UNEXPECTED_FEATURE_STATUS", response, false);
        }

        JsonNode data = requireSuccessfulData(response.getBody(), "FEATURE_EVALUATION", response.getHeaders());
        JsonNode enabled = data.path("enabled");
        JsonNode bucket = data.path("bucket");
        JsonNode decision = data.path("decision");
        if (!name.equals(data.path("name").textValue()) || !userId.equals(data.path("userId").textValue())
                || !enabled.isBoolean() || !bucket.isIntegralNumber() || !bucket.canConvertToInt()
                || bucket.intValue() < -1 || bucket.intValue() > 99
                || !decision.isTextual() || decision.textValue().isBlank()) {
            throw HttpRequestFailedException.forResponse("invalid feature evaluation", response, false);
        }
        return data;
    }

    private JsonNode requireSuccessfulData(String body, String responseType, HttpHeaders headers) {
        if (body == null) {
            throw protocolError(responseType + "_WITHOUT_BODY", headers);
        }

        JsonNode root;
        try {
            root = json.readTree(body);
        } catch (Exception e) {
            throw protocolError(responseType + "_INVALID_JSON", headers, e);
        }

        if (root == null || !root.isObject()) {
            throw protocolError(responseType + "_ROOT_TYPE", headers);
        }

        JsonNode code = root.get("code");
        JsonNode data = root.get("data");
        if (code == null || !code.isIntegralNumber()
                || !code.canConvertToInt() || code.intValue() != 0) {
            throw protocolError(responseType + "_CODE", headers);
        }
        if (data == null || data.isNull()) {
            throw protocolError(responseType + "_DATA_MISSING", headers);
        }
        return data;
    }

    private HttpRequestFailedException protocolError(String detail, HttpHeaders headers) {
        return protocolError(detail, headers, null);
    }

    private HttpRequestFailedException protocolError(String detail, HttpHeaders headers, Throwable cause) {
        return new HttpRequestFailedException(
                "HTTP_200_PROTOCOL_ERROR: " + detail, 200, false, cause, headers);
    }

    public record FetchResult(String body, boolean fromCache, boolean notModified) {
        String source() {
            if (notModified) {
                return "etag-304";
            }
            return fromCache ? "stale-cache" : "http-200";
        }
    }

    record ReadResult(FetchResult result, HttpRequestFailedException fallbackFailure) {}

    record WatchObservation(boolean changed, long latestVersion, boolean retried) {}

    public record WatchResult(boolean changed, long latestVersion, FetchResult refreshed) {}
}
