package com.example.configcenter;

import com.example.configcenter.config.TraceIdFilter;
import com.example.configcenter.controller.ConfigController;
import com.example.configcenter.dto.ApiResponse;
import com.example.configcenter.dto.response.ConfigWatchDto;
import com.example.configcenter.exception.GlobalExceptionHandler;
import jakarta.servlet.DispatcherType;
import jakarta.servlet.http.HttpServletRequest;
import org.springframework.boot.test.context.TestComponent;
import org.springframework.core.MethodParameter;
import org.springframework.http.MediaType;
import org.springframework.http.converter.HttpMessageConverter;
import org.springframework.http.server.ServerHttpRequest;
import org.springframework.http.server.ServerHttpResponse;
import org.springframework.http.server.ServletServerHttpRequest;
import org.springframework.http.server.ServletServerHttpResponse;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.springframework.web.servlet.mvc.method.annotation.ResponseBodyAdvice;

import java.util.List;
import java.util.concurrent.ConcurrentLinkedQueue;

@TestComponent
@RestControllerAdvice(assignableTypes = {ConfigController.class, GlobalExceptionHandler.class})
class WatchReplyFault implements ResponseBodyAdvice<Object> {
    static final String FAULT_HEADER = "X-Test-Watch-Reply-Failure";
    static final String INTERNAL_FAILURE = "synthetic Watch reply failure for original trace ";
    private static final String INJECTED = WatchReplyFault.class.getName() + ".injected";
    private final ConcurrentLinkedQueue<FailedReply> failedReplies = new ConcurrentLinkedQueue<>();
    private volatile Scope blocked;

    void failChangedReplies(String app, String env) {
        failedReplies.clear();
        blocked = new Scope(app, env);
    }

    void restoreReplies() {
        blocked = null;
    }

    List<FailedReply> failedReplies() {
        return List.copyOf(failedReplies);
    }

    @Override
    public boolean supports(MethodParameter returnType, Class<? extends HttpMessageConverter<?>> converterType) {
        return true;
    }

    @Override
    public Object beforeBodyWrite(Object body, MethodParameter returnType, MediaType contentType,
            Class<? extends HttpMessageConverter<?>> converterType, ServerHttpRequest request, ServerHttpResponse response) {
        if (!(request instanceof ServletServerHttpRequest servlet) || !(body instanceof ApiResponse<?> reply)) {
            return body;
        }
        HttpServletRequest http = servlet.getServletRequest();
        if (http.getDispatcherType() != DispatcherType.ASYNC) {
            return body;
        }
        if (Boolean.TRUE.equals(http.getAttribute(INJECTED)) && response instanceof ServletServerHttpResponse outgoing) {
            var wire = outgoing.getServletResponse();
            failedReplies.add(new FailedReply(http.getParameter("sinceVersion"), wire.getStatus(), reply.getCode(),
                    wire.getHeader(TraceIdFilter.HEADER), reply.getTraceId()));
        } else if (reply.getData() instanceof ConfigWatchDto watch
                && ("true".equals(http.getHeader(FAULT_HEADER)) || (watch.isChanged() && blocks(http)))) {
            http.setAttribute(INJECTED, true);
            throw new IllegalStateException(INTERNAL_FAILURE + reply.getTraceId());
        }
        return body;
    }

    private boolean blocks(HttpServletRequest request) {
        var scope = blocked;
        return scope != null && scope.app().equals(request.getParameter("app"))
                && scope.env().equals(request.getParameter("env"));
    }

    record FailedReply(String sinceVersion, int status, int code, String headerTrace, String bodyTrace) {}

    private record Scope(String app, String env) {}
}
