package com.example.democlient;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.CommandLineRunner;
import org.springframework.boot.DefaultApplicationArguments;
import org.springframework.stereotype.Component;
import org.springframework.web.util.UriComponents;
import org.springframework.web.util.UriComponentsBuilder;

import java.net.URI;
import java.util.List;

@Component
public class DemoRunner implements CommandLineRunner {

    private static final String INVALID_BASE_ADDRESS = "Invalid --demo.baseUrl. Use an HTTP or HTTPS address "
            + "with a host and a valid port, for example http://127.0.0.1:8080.";

    private final ConfigClient configClient;
    private final HttpFetcher standardHttp;
    private final HttpFetcher exportFeatureHttp;
    private final ObjectMapper mapper;
    private final WatchSession.Timing watchTiming;

    @Value("${demo.baseUrl}")
    private String baseUrl;

    @Value("${demo.app}")
    private String app;

    @Value("${demo.env}")
    private String env;

    @Value("${demo.featureName}")
    private String featureName;

    @Value("${demo.userId}")
    private String userId;

    @Value("${demo.watch.enabled:true}")
    private boolean watchEnabled;

    @Value("${demo.watch.timeoutSeconds:10}")
    private int timeoutSeconds;

    @Value("${demo.watch.rounds:5}")
    private int rounds;

    @Value("${demo.watch.recheckOnIdle:false}")
    private boolean recheckOnIdle;

    public DemoRunner(ConfigClient configClient,
                      @Qualifier("standardHttp") HttpFetcher standardHttp,
                      @Qualifier("exportFeatureHttp") HttpFetcher exportFeatureHttp,
                      ObjectMapper mapper,
                      WatchSession.Timing watchTiming) {
        this.configClient = configClient;
        this.standardHttp = standardHttp;
        this.exportFeatureHttp = exportFeatureHttp;
        this.mapper = mapper;
        this.watchTiming = watchTiming;
    }

    @Override
    public void run(String... args) throws Exception {
        var options = exportOptions(args);
        String configUrl;
        try {
            configUrl = buildConfigUrl(baseUrl, app, env);
        } catch (IllegalArgumentException invalidAddress) {
            System.err.println("ERROR: " + invalidAddress.getMessage());
            throw invalidAddress;
        }
        if (options.key() != null) {
            String flag = options.deduplicateFlag();
            ExportDeduplication deduplication = flag == null ? null
                    : new ExportDeduplication(flag, exportFeatureHttp, configClient,
                            user -> buildEvaluationUrl(baseUrl, app, env, flag, user));
            var exporter = new RecordExporter(options.key(), mapper, System.out, deduplication);
            try {
                exporter.printScope(app, env);
                exporter.run(watchSession(configUrl, exporter), System.in);
            } catch (RecordExporter.OutputFailure failure) {
                System.err.println("ERROR: " + failure.getCause().getMessage());
                throw failure;
            }
            return;
        }

        FetchOutput output = new FetchOutput();
        System.out.println("=== Config Center Client ===");

        try {
            if (watchEnabled && rounds > 0) {
                watchSession(configUrl, output::print).run(rounds);
            } else {
                var read = configClient.readConfigs(configUrl);
                output.print("initial fetch", read.result());
                var fallback = read.fallbackFailure();
                if (fallback != null && fallback.traceId() != null) {
                    System.err.println("WARN: configuration read used cached data: " + fallback.displayMessage());
                }
            }
            evaluateFeature();
        } catch (HttpRequestFailedException failure) {
            System.err.println("ERROR: " + failure.displayMessage());
            throw failure;
        } catch (InterruptedException cancelled) {
            Thread.currentThread().interrupt();
            throw cancelled;
        } finally {
            output.printMetrics();
        }
    }

    private WatchSession watchSession(String configUrl, WatchSession.ConfigOutput output) {
        return new WatchSession(configClient, configUrl,
                cursor -> buildWatchUrl(baseUrl, app, env, cursor, timeoutSeconds), watchTiming, recheckOnIdle, output);
    }

    static ExportOptions exportOptions(String... args) {
        var arguments = new DefaultApplicationArguments(args);
        String key = exportOption(arguments, "demo.export.key");
        String flag = exportOption(arguments, "demo.export.deduplicateFlag");
        if (key == null && flag != null) {
            throw new IllegalArgumentException("--demo.export.deduplicateFlag requires --demo.export.key");
        }
        return new ExportOptions(key, flag);
    }

    private static String exportOption(DefaultApplicationArguments arguments, String option) {
        List<String> values = arguments.getOptionValues(option);
        if (values == null) return null;
        if (values.size() != 1 || values.get(0).isBlank()) {
            throw new IllegalArgumentException("pass one nonblank --" + option + "=<name>");
        }
        return values.get(0);
    }

    record ExportOptions(String key, String deduplicateFlag) {}

    private void evaluateFeature() throws InterruptedException {
        ReliableHttp.checkInterrupted();
        System.out.println("\nEvaluating feature...");
        String evalUrl = buildEvaluationUrl(baseUrl, app, env, featureName, userId);
        try {
            var response = standardHttp.getWithRetry(evalUrl, null);
            ReliableHttp.checkInterrupted();
            configClient.requireFeatureEvaluation(response, featureName, userId);
            System.out.println(mapper.readTree(response.getBody()).toPrettyString());
        } catch (InterruptedException cancelled) {
            throw cancelled;
        } catch (Exception failure) {
            ReliableHttp.checkInterrupted();
            System.out.println("ERROR: evaluate failed: " + HttpRequestFailedException.displayMessage(failure));
        }
    }

    private final class FetchOutput {
        private int cacheHit;
        private int etagHit304;

        void print(String label, ConfigClient.FetchResult result) throws JsonProcessingException {
            if (result.fromCache()) cacheHit++;
            if (result.notModified()) etagHit304++;
            System.out.println(label + ": fromCache=" + result.fromCache()
                    + ", notModified=" + result.notModified() + ", source=" + result.source());
            System.out.println(mapper.readTree(result.body()).toPrettyString());
        }

        void printMetrics() {
            System.out.println("\n=== Metrics Summary ===");
            System.out.println("cacheHit=" + cacheHit + ", etag304=" + etagHit304);
        }
    }

    static String buildConfigUrl(String baseUrl, String app, String env) {
        return buildUrl(baseUrl, UriComponentsBuilder.newInstance()
                .pathSegment("api", "configs")
                .queryParam("app", "{app}")
                .queryParam("env", "{env}"), app, env);
    }

    static String buildWatchUrl(
            String baseUrl, String app, String env, long sinceVersion, int timeoutSeconds) {
        return buildUrl(baseUrl, UriComponentsBuilder.newInstance()
                .pathSegment("api", "configs", "watch")
                .queryParam("app", "{app}")
                .queryParam("env", "{env}")
                .queryParam("sinceVersion", "{sinceVersion}")
                .queryParam("timeoutSeconds", "{timeoutSeconds}"), app, env, sinceVersion, timeoutSeconds);
    }

    static String buildEvaluationUrl(
            String baseUrl, String app, String env, String featureName, String userId) {
        return buildUrl(baseUrl, UriComponentsBuilder.newInstance()
                .pathSegment("api", "features", "evaluate")
                .queryParam("app", "{app}")
                .queryParam("env", "{env}")
                .queryParam("name", "{featureName}")
                .queryParam("userId", "{userId}"), app, env, featureName, userId);
    }

    private static String buildUrl(String baseUrl, UriComponentsBuilder endpoint, Object... variables) {
        return UriComponentsBuilder.newInstance()
                .uriComponents(encodeBaseAddress(baseUrl))
                .uriComponents(endpoint.encode().buildAndExpand(variables))
                .build(true)
                .toUriString();
    }

    private static UriComponents encodeBaseAddress(String baseUrl) {
        try {
            var base = UriComponentsBuilder.fromUriString(baseUrl);
            UriComponents encoded;
            try {
                encoded = base.build(true);
            } catch (IllegalArgumentException requiresEncoding) {
                encoded = base.build().encode();
            }
            String scheme = encoded.getScheme();
            String host = encoded.getHost();
            int port = encoded.getPort();
            if (("http".equalsIgnoreCase(scheme) || "https".equalsIgnoreCase(scheme))
                    && host != null && !host.isBlank() && (port == -1 || (port > 0 && port <= 65535))) {
                URI.create(encoded.toUriString());
                return encoded;
            }
        } catch (IllegalArgumentException | IllegalStateException invalidAddress) {
            // The parser's exception may include the supplied address.
        }
        throw new IllegalArgumentException(INVALID_BASE_ADDRESS);
    }
}
