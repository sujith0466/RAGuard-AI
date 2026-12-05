import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { useAuthStore } from '@/stores/authStore'
import { useChatStore } from '@/stores/chatStore'
import { useInAppNotificationStore } from '@/stores/inAppNotificationStore'
import { ProtectedRoute } from '@/routes'
import { apiClient } from '@/api/client'
import '@/api/interceptors'
import { authService } from '@/services/auth/authService'
import { ApiError } from '@/types'

describe('WP-P1-4 Frontend Auth & Session Security', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    useAuthStore.setState({ status: 'UNAUTHENTICATED', user: null, token: null, error: undefined })
    sessionStorage.clear()
  })

  it('clearAuth purges chat, notifications, and join_intent session state', () => {
    useAuthStore.getState().setAuth(
      { id: 'u-1', email: 'u1@example.com', role: 'member', tenant_id: 'ws-1' } as any,
      'tok-1',
    )
    useChatStore.setState({ activeSession: { id: 'conv-secret' } as any })
    useInAppNotificationStore.setState({ unreadCount: 5 } as any)
    sessionStorage.setItem('join_intent', 'secret-intent')

    useAuthStore.getState().clearAuth()

    expect(useAuthStore.getState().status).toBe('UNAUTHENTICATED')
    expect(useAuthStore.getState().token).toBeNull()
    expect(useChatStore.getState().activeSession).toBeNull()
    expect(useInAppNotificationStore.getState().unreadCount).toBe(0)
    expect(sessionStorage.getItem('join_intent')).toBeNull()
  })

  it('setAuth purges prior user state when user identity changes', () => {
    useAuthStore.getState().setAuth(
      { id: 'u-1', email: 'u1@example.com', role: 'owner', tenant_id: 'ws-1' } as any,
      'tok-1',
    )
    useChatStore.setState({ activeSession: { id: 'conv-u1' } as any })

    useAuthStore.getState().setAuth(
      { id: 'u-2', email: 'u2@example.com', role: 'member', tenant_id: 'ws-2' } as any,
      'tok-2',
    )

    expect(useChatStore.getState().activeSession).toBeNull()
    expect(useAuthStore.getState().user?.id).toBe('u-2')
  })

  it('ProtectedRoute platformAdminOnly blocks owner/admin/member and allows platform_admin', () => {
    for (const role of ['owner', 'admin', 'member']) {
      useAuthStore.setState({
        status: 'AUTHENTICATED',
        user: { id: 'u-1', email: 'u@x.com', role, tenant_id: 'ws-1' } as any,
        token: 'tok',
      })
      const { unmount } = render(
        <MemoryRouter initialEntries={['/admin/platform']}>
          <Routes>
            <Route path="/dashboard" element={<div>DashboardPage</div>} />
            <Route
              path="/admin/platform"
              element={
                <ProtectedRoute platformAdminOnly requireWorkspace={false}>
                  <div>PlatformAdminSecret</div>
                </ProtectedRoute>
              }
            />
          </Routes>
        </MemoryRouter>,
      )
      expect(screen.queryByText('PlatformAdminSecret')).not.toBeInTheDocument()
      expect(screen.getByText('DashboardPage')).toBeInTheDocument()
      unmount()
    }

    useAuthStore.setState({
      status: 'AUTHENTICATED',
      user: { id: 'u-pa', email: 'pa@x.com', role: 'platform_admin' } as any,
      token: 'tok-pa',
    })
    render(
      <MemoryRouter initialEntries={['/admin/platform']}>
        <Routes>
          <Route path="/dashboard" element={<div>DashboardPage</div>} />
          <Route
            path="/admin/platform"
            element={
              <ProtectedRoute platformAdminOnly requireWorkspace={false}>
                <div>PlatformAdminSecret</div>
              </ProtectedRoute>
            }
          />
        </Routes>
      </MemoryRouter>,
    )
    expect(screen.getByText('PlatformAdminSecret')).toBeInTheDocument()
  })

  it('interceptor preserves auth on transient 503 refresh failure and clears on 401 refresh failure', async () => {
    useAuthStore.getState().setAuth(
      { id: 'u-1', email: 'u@x.com', role: 'member', tenant_id: 'ws-1' } as any,
      'tok-initial',
    )

    const responseHandler = (apiClient.interceptors.response as any).handlers[0].rejected

    vi.spyOn(authService, 'refresh').mockRejectedValueOnce(
      new ApiError('Service Unavailable', 'SERVICE_UNAVAILABLE', 503, 'req-1'),
    )
    await expect(
      responseHandler({
        config: { url: '/documents', headers: {}, method: 'GET' },
        response: { status: 401, data: {} },
      }),
    ).rejects.toThrow()
    expect(useAuthStore.getState().status).toBe('AUTHENTICATED')

    vi.spyOn(authService, 'refresh').mockRejectedValueOnce(
      new ApiError('Unauthorized', 'UNAUTHORIZED', 401, 'req-2'),
    )
    await expect(
      responseHandler({
        config: { url: '/documents', headers: {}, method: 'GET' },
        response: { status: 401, data: {} },
      }),
    ).rejects.toThrow()
    expect(useAuthStore.getState().status).toBe('UNAUTHENTICATED')
  })
})
