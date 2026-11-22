import React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import type { AxiosError, InternalAxiosRequestConfig } from 'axios'
import { ApiError } from '@/types'
import {
  isIdempotentMethod,
  isRetryableError,
  calculateBackoffMs,
  sleepWithAbort,
  RetryableRequestConfig,
} from '@/api/interceptors'
import { apiClient } from '@/api/client'
import { useAuthStore } from '@/stores/authStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { authService } from '@/services/auth/authService'
import { BackendUnavailableBanner } from '@/components/auth/BackendUnavailableBanner'

vi.mock('@/services/auth/authService', () => ({
  authService: {
    refresh: vi.fn(),
    fetchBackendProfile: vi.fn(),
    logout: vi.fn(),
  },
}))

describe('WP-1: ApiError and HTTP Status Classification', () => {
  it('correctly classifies HTTP 502 Bad Gateway as gateway error', () => {
    const err = new ApiError('Bad Gateway', 'GATEWAY_ERROR', 502, 'req-502')
    expect(err.status).toBe(502)
    expect(err.code).toBe('GATEWAY_ERROR')
    expect(err.isGatewayError()).toBe(true)
    expect(err.isNetworkError()).toBe(true)
    expect(err.isAuthError()).toBe(false)
  })

  it('correctly classifies HTTP 503 and 504 as gateway errors', () => {
    const err503 = new ApiError('Service Unavailable', 'SERVICE_UNAVAILABLE', 503, 'req-503')
    expect(err503.status).toBe(503)
    expect(err503.isGatewayError()).toBe(true)
    expect(err503.isNetworkError()).toBe(true)

    const err504 = new ApiError('Gateway Timeout', 'GATEWAY_TIMEOUT', 504, 'req-504')
    expect(err504.status).toBe(504)
    expect(err504.isGatewayError()).toBe(true)
    expect(err504.isNetworkError()).toBe(true)
  })

  it('correctly classifies HTTP 401 as auth error', () => {
    const err401 = new ApiError('Authentication required', 'UNAUTHORIZED', 401, 'req-401')
    expect(err401.status).toBe(401)
    expect(err401.isAuthError()).toBe(true)
    expect(err401.isGatewayError()).toBe(false)
  })

  it('correctly classifies transport connection failure with status 0', () => {
    const err0 = new ApiError('Network Error', 'NETWORK_ERROR', 0, 'req-0')
    expect(err0.status).toBe(0)
    expect(err0.isNetworkError()).toBe(true)
    expect(err0.isGatewayError()).toBe(false)
    expect(err0.isAuthError()).toBe(false)
  })
})

describe('B6: Idempotent Methods & Retry Eligibility Checks', () => {
  it('identifies GET, HEAD, and OPTIONS as idempotent methods (case-insensitive)', () => {
    expect(isIdempotentMethod('GET')).toBe(true)
    expect(isIdempotentMethod('get')).toBe(true)
    expect(isIdempotentMethod('HEAD')).toBe(true)
    expect(isIdempotentMethod('head')).toBe(true)
    expect(isIdempotentMethod('OPTIONS')).toBe(true)
    expect(isIdempotentMethod('options')).toBe(true)
  })

  it('rejects state-mutating and invalid HTTP methods', () => {
    expect(isIdempotentMethod('POST')).toBe(false)
    expect(isIdempotentMethod('post')).toBe(false)
    expect(isIdempotentMethod('PUT')).toBe(false)
    expect(isIdempotentMethod('PATCH')).toBe(false)
    expect(isIdempotentMethod('DELETE')).toBe(false)
    expect(isIdempotentMethod(undefined)).toBe(false)
    expect(isIdempotentMethod('')).toBe(false)
  })

  it('qualifies 502, 503, and 504 HTTP responses as retryable errors', () => {
    const err502 = { response: { status: 502 } } as AxiosError
    const err503 = { response: { status: 503 } } as AxiosError
    const err504 = { response: { status: 504 } } as AxiosError

    expect(isRetryableError(err502)).toBe(true)
    expect(isRetryableError(err503)).toBe(true)
    expect(isRetryableError(err504)).toBe(true)
  })

  it('qualifies transport/network failures without HTTP response as retryable errors', () => {
    const noResponseErr = {} as AxiosError
    const netErr = { code: 'ERR_NETWORK' } as AxiosError
    const connAbortedErr = { code: 'ECONNABORTED' } as AxiosError

    expect(isRetryableError(noResponseErr)).toBe(true)
    expect(isRetryableError(netErr)).toBe(true)
    expect(isRetryableError(connAbortedErr)).toBe(true)
  })

  it('rejects non-retryable 4xx and 500 HTTP status codes', () => {
    const err400 = { response: { status: 400 } } as AxiosError
    const err401 = { response: { status: 401 } } as AxiosError
    const err403 = { response: { status: 403 } } as AxiosError
    const err404 = { response: { status: 404 } } as AxiosError
    const err500 = { response: { status: 500 } } as AxiosError

    expect(isRetryableError(err400)).toBe(false)
    expect(isRetryableError(err401)).toBe(false)
    expect(isRetryableError(err403)).toBe(false)
    expect(isRetryableError(err404)).toBe(false)
    expect(isRetryableError(err500)).toBe(false)
  })

  it('strictly excludes canceled and client-aborted requests from retry eligibility', () => {
    const errCanceled = { code: 'ERR_CANCELED' } as AxiosError
    const errNameCanceled = { name: 'CanceledError' } as AxiosError
    const controller = new AbortController()
    controller.abort()
    const errWithAbortedSignal = {
      config: { signal: controller.signal } as unknown as InternalAxiosRequestConfig,
    } as AxiosError

    expect(isRetryableError(errCanceled)).toBe(false)
    expect(isRetryableError(errNameCanceled)).toBe(false)
    expect(isRetryableError(errWithAbortedSignal)).toBe(false)
  })
})

describe('B6: Backoff Calculation & Sleep With Abort Guard', () => {
  it('calculates jittered backoff within defined ranges', () => {
    for (let i = 0; i < 20; i++) {
      const backoff1 = calculateBackoffMs(1)
      expect(backoff1).toBeGreaterThanOrEqual(400)
      expect(backoff1).toBeLessThanOrEqual(600)

      const backoff2 = calculateBackoffMs(2)
      expect(backoff2).toBeGreaterThanOrEqual(1300)
      expect(backoff2).toBeLessThanOrEqual(1700)
    }
  })

  it('sleepWithAbort resolves normally when signal is not aborted', async () => {
    const start = performance.now()
    await sleepWithAbort(20, null)
    expect(performance.now() - start).toBeGreaterThanOrEqual(15)
  })

  it('sleepWithAbort rejects immediately if signal is already aborted', async () => {
    const controller = new AbortController()
    controller.abort()
    await expect(sleepWithAbort(50, controller.signal)).rejects.toThrow('Request aborted')
  })

  it('sleepWithAbort aborts during sleep when signal is triggered', async () => {
    const controller = new AbortController()
    const promise = sleepWithAbort(500, controller.signal)
    setTimeout(() => controller.abort(), 10)
    await expect(promise).rejects.toThrow('Request aborted')
  })
})

describe('B6: Axios Interceptor Retry & Budget Enforcement', () => {
  let originalAdapter: any

  beforeEach(() => {
    originalAdapter = apiClient.defaults.adapter
    vi.clearAllMocks()
  })

  afterEach(() => {
    apiClient.defaults.adapter = originalAdapter
  })

  it('retries idempotent GET request on 503 and succeeds on subsequent attempt', async () => {
    let callCount = 0
    apiClient.defaults.adapter = vi.fn().mockImplementation(async (config) => {
      callCount++
      if (callCount === 1) {
        const error = new Error('Service Unavailable') as any
        error.config = config
        error.response = { status: 503, data: {}, statusText: 'Service Unavailable', headers: {}, config }
        throw error
      }
      return {
        data: { success: true, data: { message: 'recovered' } },
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
      }
    })

    const response = await apiClient.get('/test-retry-success')
    expect(response.status).toBe(200)
    expect(callCount).toBe(2)
  })

  it('retries at most 2 times (3 total attempts) before rejecting with GATEWAY_ERROR', async () => {
    let callCount = 0
    apiClient.defaults.adapter = vi.fn().mockImplementation(async (config) => {
      callCount++
      const error = new Error('Bad Gateway') as any
      error.config = config
      error.response = { status: 502, data: {}, statusText: 'Bad Gateway', headers: {}, config }
      throw error
    })

    await expect(apiClient.get('/test-max-retries')).rejects.toMatchObject({
      code: 'GATEWAY_ERROR',
      status: 502,
    })
    expect(callCount).toBe(3)
  })

  it('does NOT retry non-idempotent POST requests on 503', async () => {
    let callCount = 0
    apiClient.defaults.adapter = vi.fn().mockImplementation(async (config) => {
      callCount++
      const error = new Error('Service Unavailable') as any
      error.config = config
      error.response = { status: 503, data: {}, statusText: 'Service Unavailable', headers: {}, config }
      throw error
    })

    await expect(apiClient.post('/test-no-post-retry', { data: 'test' })).rejects.toMatchObject({
      code: 'SERVICE_UNAVAILABLE',
      status: 503,
    })
    expect(callCount).toBe(1)
  })

  it('does NOT retry 401 errors through gateway retry loop', async () => {
    let callCount = 0
    apiClient.defaults.adapter = vi.fn().mockImplementation(async (config) => {
      callCount++
      const error = new Error('Unauthorized') as any
      error.config = config
      error.response = { status: 401, data: {}, statusText: 'Unauthorized', headers: {}, config }
      throw error
    })

    vi.mocked(authService.refresh).mockRejectedValueOnce(new Error('Refresh failed'))

    await expect(apiClient.get('/test-no-401-gateway-retry')).rejects.toMatchObject({
      code: 'UNAUTHORIZED',
      status: 401,
    })
    // 401 attempt 1 -> refresh fails -> clearAuth and reject
    expect(callCount).toBe(1)
  })

  it('does NOT retry multipart/form-data upload requests', async () => {
    let callCount = 0
    apiClient.defaults.adapter = vi.fn().mockImplementation(async (config) => {
      callCount++
      const error = new Error('Gateway Timeout') as any
      error.config = config
      error.response = { status: 504, data: {}, statusText: 'Gateway Timeout', headers: {}, config }
      throw error
    })

    await expect(
      apiClient.get('/test-upload-no-retry', {
        headers: { 'Content-Type': 'multipart/form-data' },
      })
    ).rejects.toMatchObject({
      code: 'GATEWAY_TIMEOUT',
      status: 504,
    })
    expect(callCount).toBe(1)
  })

  it('halts retry loop immediately if monotonic budget deadline is exceeded', async () => {
    let callCount = 0
    apiClient.defaults.adapter = vi.fn().mockImplementation(async (config) => {
      callCount++
      const retryConfig = config as RetryableRequestConfig
      // Simulate budget expiration
      retryConfig._absoluteDeadline = performance.now() - 100
      const error = new Error('Service Unavailable') as any
      error.config = config
      error.response = { status: 503, data: {}, statusText: 'Service Unavailable', headers: {}, config }
      throw error
    })

    await expect(apiClient.get('/test-budget-expired')).rejects.toMatchObject({
      code: 'SERVICE_UNAVAILABLE',
      status: 503,
    })
    expect(callCount).toBe(1)
  })
})

describe('B6: BackendUnavailableBanner Workspace Rehydration', () => {
  const mockUserWithWorkspace = {
    id: 'user-123',
    email: 'user@example.com',
    role: 'owner',
    tenant_id: 'ws-789',
    workspace_name: 'Alpha Workspace',
  }

  const mockUserWithoutWorkspace = {
    id: 'user-456',
    email: 'newuser@example.com',
    role: 'member',
  }

  beforeEach(() => {
    vi.clearAllMocks()
    useAuthStore.setState({
      status: 'LOADING',
      user: null,
      token: 'valid-test-token',
      error: undefined,
    })
    useWorkspaceStore.setState({
      currentWorkspace: null,
      isResolvingWorkspace: false,
    })
  })

  it('rehydrates workspace via fetchCurrentWorkspace on successful retry when workspace is present', async () => {
    vi.mocked(authService.fetchBackendProfile).mockResolvedValueOnce(mockUserWithWorkspace as any)
    const fetchWorkspaceSpy = vi.spyOn(useWorkspaceStore.getState(), 'fetchCurrentWorkspace').mockResolvedValueOnce({
      id: 'ws-789',
      name: 'Alpha Workspace',
      slug: 'alpha',
      status: 'ACTIVE',
      provisioning_status: 'READY',
      updated_at: new Date().toISOString(),
    })

    render(React.createElement(BackendUnavailableBanner))

    const retryButton = screen.getByRole('button', { name: /Try Again Now/i })
    await act(async () => {
      fireEvent.click(retryButton)
    })

    expect(authService.fetchBackendProfile).toHaveBeenCalledTimes(1)
    expect(fetchWorkspaceSpy).toHaveBeenCalledTimes(1)
    expect(useAuthStore.getState().user?.workspace_name).toBe('Alpha Workspace')
  })

  it('resets workspace resolution when recovered user has no active workspace context', async () => {
    vi.mocked(authService.fetchBackendProfile).mockResolvedValueOnce(mockUserWithoutWorkspace as any)
    const resetWorkspaceSpy = vi.spyOn(useWorkspaceStore.getState(), 'resetWorkspaceResolution')
    const fetchWorkspaceSpy = vi.spyOn(useWorkspaceStore.getState(), 'fetchCurrentWorkspace')

    render(React.createElement(BackendUnavailableBanner))

    const retryButton = screen.getByRole('button', { name: /Try Again Now/i })
    await act(async () => {
      fireEvent.click(retryButton)
    })

    expect(authService.fetchBackendProfile).toHaveBeenCalledTimes(1)
    expect(fetchWorkspaceSpy).not.toHaveBeenCalled()
    expect(resetWorkspaceSpy).toHaveBeenCalledTimes(1)
  })

  it('clears auth if server definitively rejects token with 401 during retry', async () => {
    vi.mocked(authService.fetchBackendProfile).mockRejectedValueOnce({ status: 401, message: 'Token revoked' })
    const clearAuthSpy = vi.spyOn(useAuthStore.getState(), 'clearAuth')

    render(React.createElement(BackendUnavailableBanner))

    const retryButton = screen.getByRole('button', { name: /Try Again Now/i })
    await act(async () => {
      fireEvent.click(retryButton)
    })

    expect(clearAuthSpy).toHaveBeenCalledTimes(1)
  })
})
