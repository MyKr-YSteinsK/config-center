package com.example.configcenter.receipt;

import org.junit.jupiter.api.Test;

import static com.example.configcenter.receipt.RollbackRecoveryCheck.Status.*;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class RollbackRecoveryCheckTest {
    private static final String REQUEST = """
            {"app":"Demo","env":"dev","name":"去重-🚀","targetVersion":1,"reason":"保全原设置"}
            """;
    private static final String SNAPSHOT = """
            {"app":"Demo","env":"dev","name":"去重-🚀","enabled":false,"rolloutPercentage":0,
             "allowlist":["private-user"],"updatedAt":"2026-12-05T00:00:00.123456789Z","version":3}
            """;

    @Test
    void matchingReceiptUsesTheWholeOriginalIntentAndRedactsTheAllowlist() throws Exception {
        var intent = WriteIntent.of(RollbackRecoveryCheck.parseRequest(REQUEST));
        var stored = receipt(intent, SNAPSHOT);
        var finding = RollbackRecoveryCheck.inspectReceipt(stored, intent);
        assertThat(finding.status()).isEqualTo(MATCHING_RECEIPT);
        assertThat(finding.receipt()).isEqualTo(new RollbackRecoveryCheck.FlagSummary(3, false, 0, 1));

        var explicitNull = WriteIntent.of(RollbackRecoveryCheck.parseRequest(
                REQUEST.replace("\"targetVersion\":1", "\"targetVersion\":1,\"operator\":null")));
        assertThat(RollbackRecoveryCheck.inspectReceipt(stored, explicitNull).status()).isEqualTo(MATCHING_RECEIPT);
        var changedReason = WriteIntent.of(RollbackRecoveryCheck.parseRequest(REQUEST.replace("保全原设置", "改用另一份设置")));
        assertThat(RollbackRecoveryCheck.inspectReceipt(stored, changedReason).status()).isEqualTo(DIFFERENT_REQUEST);
        var upsert = new WriteReceiptStore.Stored("FEATURE_UPSERT", WriteIntent.VERSION, intent.digest(),
                WriteReceiptCodec.VERSION, SNAPSHOT);
        assertThat(RollbackRecoveryCheck.inspectReceipt(upsert, intent).status()).isEqualTo(DIFFERENT_REQUEST);
        assertThat(RollbackRecoveryCheck.inspectReceipt(null, intent).status()).isEqualTo(NO_RECEIPT);
    }

    @Test
    void malformedOrUnsupportedReceiptsDoNotProduceAMatch() throws Exception {
        var intent = WriteIntent.of(RollbackRecoveryCheck.parseRequest(REQUEST));
        var unknown = new WriteReceiptStore.Stored("FEATURE_ROLLBACK", WriteIntent.VERSION, intent.digest(),
                (short) (WriteReceiptCodec.VERSION + 1), SNAPSHOT);
        assertThat(RollbackRecoveryCheck.inspectReceipt(unknown, intent).status()).isEqualTo(INVALID_RECEIPT);

        assertThat(RollbackRecoveryCheck.inspectReceipt(receipt(intent, "{"), intent).status())
                .isEqualTo(INVALID_RECEIPT);
        assertThat(RollbackRecoveryCheck.inspectReceipt(receipt(intent, SNAPSHOT.replace("\"Demo\"", "\"demo\"")), intent)
                .status()).isEqualTo(INVALID_RECEIPT);
    }

    @Test
    void rejectsAnAmbiguousOrCoercedRequestBeforeAnyLookup() {
        assertThatThrownBy(() -> RollbackRecoveryCheck.parseRequest(REQUEST + "{}"))
                .isInstanceOf(java.io.IOException.class);
        assertThatThrownBy(() -> RollbackRecoveryCheck.parseRequest(
                REQUEST.replace("\"targetVersion\":1", "\"targetVersion\":1,\"targetVersion\":2")))
                .isInstanceOf(java.io.IOException.class);
        assertThatThrownBy(() -> RollbackRecoveryCheck.parseRequest(REQUEST.replace("\"targetVersion\":1", "\"targetVersion\":1.1")))
                .isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> RollbackRecoveryCheck.parseRequest(REQUEST.replace("\"targetVersion\":1", "\"targetVersion\":0")))
                .isInstanceOf(IllegalArgumentException.class);
    }

    private static WriteReceiptStore.Stored receipt(WriteIntent intent, String snapshot) {
        return new WriteReceiptStore.Stored(intent.operation().name(), WriteIntent.VERSION, intent.digest(),
                WriteReceiptCodec.VERSION, snapshot);
    }
}
