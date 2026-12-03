package com.example.configcenter.exception;

import com.example.configcenter.config.TraceIdFilter;
import com.example.configcenter.dto.ApiResponse;
import com.example.configcenter.dto.ErrorResponse;
import jakarta.servlet.DispatcherType;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.validation.ConstraintViolationException;
import org.apache.catalina.connector.ClientAbortException;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.slf4j.MDC;
import org.springframework.dao.CannotAcquireLockException;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.http.converter.HttpMessageNotReadableException;
import org.springframework.validation.FieldError;
import org.springframework.web.bind.MethodArgumentNotValidException;
import org.springframework.web.bind.MissingServletRequestParameterException;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.springframework.web.context.request.async.AsyncRequestNotUsableException;
import org.springframework.web.method.annotation.MethodArgumentTypeMismatchException;
import org.springframework.web.servlet.HandlerMapping;

import java.util.LinkedHashMap;
import java.util.Map;

/**
 * 全局异常翻译器。
 * 目标很简单：别把框架原生那种又长又碎的异常直接甩给调用方。
 */
@RestControllerAdvice
public class GlobalExceptionHandler {

    private static final Logger log = LoggerFactory.getLogger(GlobalExceptionHandler.class);

    @ExceptionHandler(BizException.class)
    public org.springframework.http.ResponseEntity<ApiResponse<?>> handleBiz(BizException e) {

        ErrorCode ec = e.getErrorCode();
        org.springframework.http.HttpStatus status = org.springframework.http.HttpStatus.BAD_REQUEST;

        if (ec == ErrorCode.NOT_FOUND) {
            status = org.springframework.http.HttpStatus.NOT_FOUND;
        } else if (ec == ErrorCode.FORBIDDEN) {
            status = org.springframework.http.HttpStatus.FORBIDDEN;
        } else if (ec == ErrorCode.CONFLICT) {
            status = org.springframework.http.HttpStatus.CONFLICT;
        } else if (ec == ErrorCode.RATE_LIMIT) {
            status = org.springframework.http.HttpStatus.TOO_MANY_REQUESTS;
        }

        ApiResponse<?> body = ApiResponse.fail(ec.getCode(), e.getMessage());
        return org.springframework.http.ResponseEntity.status(status).body(body);
    }

    // @Valid 校验请求体失败时，把字段名一并带回去，调用方更容易定位是哪一项没填对。
    @ExceptionHandler(MethodArgumentNotValidException.class)
    public org.springframework.http.ResponseEntity<ApiResponse<ErrorResponse>> handleBodyValidation(MethodArgumentNotValidException e) {
        Map<String, String> map = new LinkedHashMap<>();
        for (FieldError fe : e.getBindingResult().getFieldErrors()) {
            map.put(fe.getField(), fe.getDefaultMessage());
        }
        ApiResponse<ErrorResponse> resp = ApiResponse.fail(ErrorCode.PARAM_INVALID.getCode(), "参数校验失败");
        resp.setData(new ErrorResponse(map));
        return org.springframework.http.ResponseEntity.badRequest().body(resp);
    }

    @ExceptionHandler(ConstraintViolationException.class)
    public org.springframework.http.ResponseEntity<ApiResponse<?>> handleConstraint(ConstraintViolationException e) {
        return org.springframework.http.ResponseEntity.badRequest()
                .body(ApiResponse.fail(ErrorCode.PARAM_INVALID.getCode(), "请求参数错误: " + e.getMessage()));
    }

    @ExceptionHandler(MissingServletRequestParameterException.class)
    public org.springframework.http.ResponseEntity<ApiResponse<?>> handleMissingParam(MissingServletRequestParameterException e) {
        return org.springframework.http.ResponseEntity.badRequest()
                .body(ApiResponse.fail(ErrorCode.PARAM_INVALID.getCode(), "缺少参数: " + e.getParameterName()));
    }

    @ExceptionHandler(HttpMessageNotReadableException.class)
    public org.springframework.http.ResponseEntity<ApiResponse<?>> handleBadJson(HttpMessageNotReadableException e) {
        return org.springframework.http.ResponseEntity.badRequest()
                .body(ApiResponse.fail(ErrorCode.PARAM_INVALID.getCode(), "请求体 JSON 解析失败"));
    }

    @ExceptionHandler(MethodArgumentTypeMismatchException.class)
    public org.springframework.http.ResponseEntity<ApiResponse<?>> handleTypeMismatch(
            MethodArgumentTypeMismatchException e) {
        return org.springframework.http.ResponseEntity.badRequest()
                .body(ApiResponse.fail(
                        ErrorCode.PARAM_INVALID.getCode(),
                        "请求参数类型错误: " + e.getName()));
    }

    @ExceptionHandler(DataIntegrityViolationException.class)
    public org.springframework.http.ResponseEntity<ApiResponse<?>> handleConflict(DataIntegrityViolationException e) {
        return org.springframework.http.ResponseEntity.status(org.springframework.http.HttpStatus.CONFLICT)
                .body(ApiResponse.fail(ErrorCode.CONFLICT.getCode(), "数据冲突，可能是唯一键重复或并发写入导致"));
    }

    @ExceptionHandler(CannotAcquireLockException.class)
    public org.springframework.http.ResponseEntity<ApiResponse<?>> handleLockConflict() {
        return org.springframework.http.ResponseEntity.status(org.springframework.http.HttpStatus.CONFLICT)
                .body(ApiResponse.fail(ErrorCode.CONFLICT.getCode(), "写入锁冲突，请刷新后再决定是否重试"));
    }

    @ExceptionHandler({
            org.springframework.orm.ObjectOptimisticLockingFailureException.class,
            org.springframework.dao.OptimisticLockingFailureException.class
    })
    public org.springframework.http.ResponseEntity<ApiResponse<?>> handleOptimisticLock(Exception e) {
        return org.springframework.http.ResponseEntity.status(org.springframework.http.HttpStatus.CONFLICT)
                .body(ApiResponse.fail(
                        ErrorCode.CONFLICT.getCode(),
                        "并发更新冲突（optimistic lock），请刷新后重试"
                ));
    }

    @ExceptionHandler(org.springframework.web.servlet.resource.NoResourceFoundException.class)
    public org.springframework.http.ResponseEntity<ApiResponse<?>> handleNoResource(
            org.springframework.web.servlet.resource.NoResourceFoundException e) {
        ApiResponse<?> body = ApiResponse.fail(ErrorCode.NOT_FOUND.getCode(), "资源不存在: " + e.getResourcePath());
        return org.springframework.http.ResponseEntity.status(org.springframework.http.HttpStatus.NOT_FOUND).body(body);
    }

    @ExceptionHandler(AsyncRequestNotUsableException.class)
    public org.springframework.http.ResponseEntity<ApiResponse<?>> handleAsyncResponseUnavailable(
            AsyncRequestNotUsableException e, HttpServletRequest request) {
        if (request.getDispatcherType() == DispatcherType.ASYNC
                && "/api/configs/watch".equals(request.getAttribute(HandlerMapping.BEST_MATCHING_PATTERN_ATTRIBUTE))
                && causedByClientAbort(e)) {
            log.debug("Watch response discarded after client disconnect, traceId={}",
                    request.getAttribute(TraceIdFilter.REQUEST_ATTRIBUTE));
            // Spring treats a null ResponseEntity as handled without writing a body.
            return null;
        }
        return handleOthers(e, request);
    }

    private boolean causedByClientAbort(AsyncRequestNotUsableException failure) {
        for (Throwable cause = failure.getCause(); cause != null; cause = cause.getCause()) {
            if (cause instanceof ClientAbortException) {
                return true;
            }
        }
        return false;
    }

    // 最后一层兜底，至少保证返回结构别突然变形。
    @ExceptionHandler(Exception.class)
    public org.springframework.http.ResponseEntity<ApiResponse<?>> handleOthers(Exception e, HttpServletRequest request) {
        // Async dispatch can run after the original request thread has cleared its MDC.
        String traceId = request.getAttribute(TraceIdFilter.REQUEST_ATTRIBUTE) instanceof String originalTrace
                ? originalTrace : MDC.get(TraceIdFilter.MDC_KEY);
        log.error("Unhandled server exception, traceId={}", traceId, e);
        ApiResponse<?> body = new ApiResponse<>(
                ErrorCode.SYSTEM_ERROR.getCode(),
                ErrorCode.SYSTEM_ERROR.getDefaultMessage(),
                null,
                traceId
        );
        return org.springframework.http.ResponseEntity
                .status(org.springframework.http.HttpStatus.INTERNAL_SERVER_ERROR)
                .body(body);
    }
}
