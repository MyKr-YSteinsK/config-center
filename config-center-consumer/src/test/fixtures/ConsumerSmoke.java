import com.example.configcenter.consumer.ConfigCenterReader;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.net.URI;
import java.time.Duration;

public class ConsumerSmoke {
    public static void main(String[] args) throws Exception {
        URI address = URI.create(args[0]);
        String app = args[1];
        String flag = args[4];
        String user = args[5];
        var primary = new ConfigCenterReader(address, app, args[2], Duration.ofSeconds(3));
        var secondary = new ConfigCenterReader(address, app, args[3], Duration.ofSeconds(3));

        var original = primary.read();
        var other = secondary.read();
        requireSetting(original, "10", 1);
        requireSetting(other, "99", 1);
        require(primary.refresh(original) == original, "unchanged configuration should reuse the snapshot on 304");
        require(primary.evaluate(flag, user).enabled(), "the primary scope should allow the named user");
        require(!primary.evaluate(flag, "ordinary-user").enabled(), "a user outside the allowlist should stay disabled");
        require(!secondary.evaluate(flag, user).enabled(), "the second scope should keep the flag disabled");
        System.out.println("FIRST_READ_CONFIRMED values=10,99 same-snapshot-on-304=true rollout=enabled,disabled,disabled");

        require(new BufferedReader(new InputStreamReader(System.in)).readLine() != null, "expected update signal");
        var updated = primary.refresh(original);
        requireSetting(updated, "20", 2);
        requireSetting(original, "10", 1);
        require(secondary.refresh(other) == other, "another environment should still validate its own snapshot");
        System.out.println("UPDATE_CONFIRMED value=20 version=2 other-scope-value=99");

        try {
            primary.evaluate("unconfigured", user);
            throw new AssertionError("a missing flag must be an error");
        } catch (ConfigCenterReader.ResponseException expected) {
            require(expected.status() == 404 && expected.traceId() != null && !expected.traceId().isBlank(),
                    "a missing flag should preserve the 404 and trace ID");
            System.out.println("MISSING_FLAG_CONFIRMED status=404 trace-present=true");
        }
    }

    private static void requireSetting(ConfigCenterReader.Snapshot snapshot, String value, long version) {
        require(snapshot.settings().size() == 1
                        && new ConfigCenterReader.Setting(value, version).equals(snapshot.settings().get("batch.limit")),
                "unexpected configuration snapshot");
    }

    private static void require(boolean condition, String description) {
        if (!condition) {
            throw new AssertionError(description);
        }
    }
}
