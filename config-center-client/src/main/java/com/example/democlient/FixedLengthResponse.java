package com.example.democlient;

import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatusCode;
import org.springframework.http.client.ClientHttpResponse;

import java.io.EOFException;
import java.io.FilterInputStream;
import java.io.IOException;
import java.io.InputStream;

record FixedLengthResponse(ClientHttpResponse response, InputStream body) implements ClientHttpResponse {
    static ClientHttpResponse verify(ClientHttpResponse response) throws IOException {
        HttpHeaders headers = response.getHeaders();
        long length = headers.getContentLength();
        if (length <= 0 || headers.containsKey(HttpHeaders.TRANSFER_ENCODING)) {
            return response;
        }

        InputStream checked = new FilterInputStream(response.getBody()) {
            private long remaining = length;

            @Override
            public int read() throws IOException {
                int value = in.read();
                recordRead(value < 0 ? -1 : 1);
                return value;
            }

            @Override
            public int read(byte[] bytes, int offset, int count) throws IOException {
                return recordRead(in.read(bytes, offset, count));
            }

            @Override
            public boolean markSupported() {
                // Spring can peek with pushback without counting the same byte twice.
                return false;
            }

            private int recordRead(int count) throws EOFException {
                if (count < 0 && remaining > 0) {
                    throw new EOFException("Response body ended before Content-Length");
                }
                if (count > 0) {
                    remaining -= count;
                }
                return count;
            }
        };
        return new FixedLengthResponse(response, checked);
    }

    @Override
    public HttpStatusCode getStatusCode() throws IOException {
        return response.getStatusCode();
    }

    @Override
    public String getStatusText() throws IOException {
        return response.getStatusText();
    }

    @Override
    public HttpHeaders getHeaders() {
        return response.getHeaders();
    }

    @Override
    public InputStream getBody() {
        return body;
    }

    @Override
    public void close() {
        response.close();
    }
}
