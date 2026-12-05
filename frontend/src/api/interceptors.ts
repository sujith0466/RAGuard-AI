import type { InternalAxiosRequestConfig, AxiosResponse, AxiosError } from 'axios'
import { apiClient } from './client'
import { ApiError } from '@/types'
import type { ErrorResponse, SuccessResponse } from '@/types'
import { useAuthStore } from '@/stores/authStore'
import { authService } from '@/services/auth/authService'

export interface RetryableRequestConfig extends InternalAxiosRequestConfig {
  _requestStartTime?: number
  _absoluteDeadline?: number
  _retryCount?: number
  _retried?: boolean
}

export function isIdempotentMethod(method?: string): boolean {
  if (!method) return false
  const m = method.toUpperCase()
  return m === 'GET' || m === 'HEAD' || m === 'OPTIONS'
}

export function isRetryableError(error: AxiosError<any>): boolean {
  // Respect cancellation and client aborts
  if (
    error.code === 'ERR_CANCELED' ||
    error.name === 'CanceledError' ||
    Boolean(error.config?.signal?.aborted)
  ) {
    return false
  }

  // Eligible HTTP status codes: 502 Bad Gateway, 503 Service Unavailable, 504 Gateway Timeout
  if (error.response) {
    const s = error.response.status
    return s === 502 || s === 503 || s === 504
  }

  // Network failures without HTTP response (e.g. ECONNREFUSED, ERR_NETWORK, timeout)
  return Boolean(!error.response || error.code === 'ERR_NETWORK' || error.code === 'ECONNABORTED')
}

export function calculateBackoffMs(retryCount: number): number {
  if (retryCount === 1) {
    // 500 ± 100 ms (400 - 600 ms)
    return 500 + (Math.random() * 200 - 100)
  }
  // retryCount === 2: 1500 ± 200 ms (1300 - 1700 ms)
  return 1500 + (Math.random() * 400 - 200)
}

export function sleepWithAbort(
  ms: number,
  signal?: { aborted?: boolean; addEventListener?: any; removeEventListener?: any } | null,
): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new Error('Request aborted'))
      return
    }

    let timer: ReturnType<typeof setTimeout> | null = null

    const onAbort = () => {
      if (timer !== null) clearTimeout(timer)
      signal?.removeEventListener('abort', onAbort)
      reject(new Error('Request aborted'))
    }

    timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort)
      resolve()
    }, ms)

    signal?.addEventListener('abort', onAbort)
  })
}

// ─── Request Interceptor ──────────────────────────────────────────────────────

apiClient.interceptors.request.use(
  (config: InternalAxiosRequestConfig) => {
    const retryConfig = config as RetryableRequestConfig
    if (!retryConfig._requestStartTime) {
      retryConfig._requestStartTime = performance.now()
      retryConfig._absoluteDeadline = retryConfig._requestStartTime + 5000
    }

    // Inject Authorization header from Zustand auth store
    const token = useAuthStore.getState().token
    if (token) {
      config.headers.set('Authorization', `Bearer ${token}`)
    }

    // Inject X-Correlation-ID for distributed tracing
    config.headers.set('X-Correlation-ID', crypto.randomUUID())

    return config
  },
  (error: unknown) => Promise.reject(error),
)

// ─── Response Interceptor ─────────────────────────────────────────────────────

let isRefreshing = false
let refreshQueue: Array<(token: string | null) => void> = []

function processRefreshQueue(token: string | null): void {
  refreshQueue.forEach((cb) => cb(token))
  refreshQueue = []
}

apiClient.interceptors.response.use(
  // Success: unwrap SuccessResponse<T> envelope
  (response: AxiosResponse<SuccessResponse<unknown>>) => response,

  // Error: map to ApiError, handle 401 refresh, and execute safe idempotent retries
  async (error: AxiosError<ErrorResponse>) => {
    const originalRequest = error.config as RetryableRequestConfig | undefined
    if (!originalRequest) {
      return Promise.reject(error)
    }

    // 1. Handle 401 — attempt token refresh (only once, never retried via gateway retry)
    const status = error.response ? error.response.status : 0
    if (status === 401) {
      if (originalRequest.url?.includes('/auth/refresh')) {
        processRefreshQueue(null)
        useAuthStore.getState().clearAuth()
        const apiError = error.response?.data?.error
          ? new ApiError(
              error.response.data.error.message,
              error.response.data.error.code,
              401,
              error.response.data.error.request_id ?? 'unknown',
              error.response.data.error.detail as Record<string, unknown> | undefined,
            )
          : new ApiError('Authentication required', 'UNAUTHORIZED', 401, 'unknown')
        return Promise.reject(apiError)
      }

      if (!originalRequest._retried) {
        if (isRefreshing) {
          return new Promise<AxiosResponse>((resolve, reject) => {
            refreshQueue.push((newToken) => {
              if (!newToken) {
                const apiError = error.response?.data?.error
                  ? new ApiError(
                      error.response.data.error.message,
                      error.response.data.error.code,
                      401,
                      error.response.data.error.request_id ?? 'unknown',
                      error.response.data.error.detail as Record<string, unknown> | undefined,
                    )
                  : new ApiError('Authentication required', 'UNAUTHORIZED', 401, 'unknown')
                reject(apiError)
                return
              }
              originalRequest.headers.Authorization = `Bearer ${newToken}`
              resolve(apiClient(originalRequest))
            })
          })
        }

        originalRequest._retried = true
        isRefreshing = true

        try {
          const newToken = await authService.refresh()
          const currentUser = useAuthStore.getState().user
          if (currentUser) {
            useAuthStore.getState().setAuth(currentUser, newToken)
          } else {
            useAuthStore.getState().setToken(newToken)
          }
          processRefreshQueue(newToken)
          originalRequest.headers.Authorization = `Bearer ${newToken}`
          return apiClient(originalRequest)
        } catch (refreshError: unknown) {
          processRefreshQueue(null)
          const isAuthRejection =
            refreshError instanceof ApiError &&
            (refreshError.status === 401 || refreshError.status === 403)
          if (isAuthRejection) {
            useAuthStore.getState().clearAuth()
          }
          if (refreshError instanceof ApiError && !isAuthRejection) {
            return Promise.reject(refreshError)
          }
          const apiError = error.response?.data?.error
            ? new ApiError(
                error.response.data.error.message,
                error.response.data.error.code,
                401,
                error.response.data.error.request_id ?? 'unknown',
                error.response.data.error.detail as Record<string, unknown> | undefined,
              )
            : new ApiError('Authentication required', 'UNAUTHORIZED', 401, 'unknown')
          return Promise.reject(apiError)
        } finally {
          isRefreshing = false
        }
      }
    }

    // 2. Safe API Retry for idempotent GET/HEAD/OPTIONS on 502, 503, 504, or network errors
    const method = originalRequest.method
    const isSafeMethod = isIdempotentMethod(method)
    const isUploadOrStream = Boolean(
      originalRequest.headers?.['Content-Type']?.toString().includes('multipart/form-data') ||
      originalRequest.onUploadProgress ||
      originalRequest.responseType === 'stream'
    )

    if (isSafeMethod && !isUploadOrStream && isRetryableError(error)) {
      const startTime = originalRequest._requestStartTime ?? performance.now()
      originalRequest._requestStartTime = startTime
      const absoluteDeadline = originalRequest._absoluteDeadline ?? (startTime + 5000)
      originalRequest._absoluteDeadline = absoluteDeadline

      const currentRetryCount = originalRequest._retryCount ?? 0
      // Maximum 3 total attempts = 1 initial attempt + up to 2 retries
      if (currentRetryCount < 2) {
        const nextRetryCount = currentRetryCount + 1
        const backoffMs = calculateBackoffMs(nextRetryCount)
        const now = performance.now()
        const remainingBudget = absoluteDeadline - now

        if (remainingBudget > backoffMs && !originalRequest.signal?.aborted) {
          originalRequest._retryCount = nextRetryCount
          try {
            await sleepWithAbort(backoffMs, originalRequest.signal)
            return apiClient(originalRequest)
          } catch (abortErr) {
            return Promise.reject(abortErr)
          }
        }
      }
    }

    // 3. Fall through to error mapping (ApiError)
    if (error.response?.data?.error) {
      const { code, message, detail, request_id } = error.response.data.error
      const apiError = new ApiError(
        message,
        code,
        error.response.status,
        request_id ?? 'unknown',
        detail as Record<string, unknown> | undefined,
      )
      return Promise.reject(apiError)
    }

    // Response returned without structured JSON error envelope (e.g. Nginx 502/503/504 HTML, 401 basic, timeout)
    let code = 'NETWORK_ERROR'
    let message = error.message || 'Network error'

    if (status === 502) {
      code = 'GATEWAY_ERROR'
      message = 'Bad Gateway: Backend server is starting up or temporarily unreachable'
    } else if (status === 503) {
      code = 'SERVICE_UNAVAILABLE'
      message = 'Service Unavailable: Backend is temporarily overloaded'
    } else if (status === 504) {
      code = 'GATEWAY_TIMEOUT'
      message = 'Gateway Timeout: Upstream server took too long to respond'
    } else if (status === 401) {
      code = 'UNAUTHORIZED'
      message = 'Authentication required'
    }

    const networkError = new ApiError(
      message,
      code,
      status,
      'unknown',
    )
    return Promise.reject(networkError)
  },
)
