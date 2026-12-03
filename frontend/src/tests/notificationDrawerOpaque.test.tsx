import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { NotificationBell } from '@/components/common/NotificationBell'
import { useInAppNotificationStore } from '@/stores/inAppNotificationStore'

vi.mock('@/services/notificationService', () => ({
  notificationService: {
    getUnreadCount: vi.fn().mockResolvedValue({ data: { unread_count: 1 } }),
    listNotifications: vi.fn().mockResolvedValue({
      data: {
        items: [
          {
            id: 'notif-1',
            tenant_id: 'ws-1',
            user_id: 'user-1',
            title: 'Document Indexed',
            message: 'Quarterly report is ready for chat queries.',
            category: 'DOCUMENT',
            severity: 'INFO',
            is_read: false,
            read_at: null,
            payload_json: null,
            action_url: '/documents',
            created_at: new Date().toISOString(),
          },
        ],
        total: 1,
        page: 1,
        page_size: 20,
      },
    }),
    markAsRead: vi.fn().mockResolvedValue({ data: {} }),
    markAllAsRead: vi.fn().mockResolvedValue({ data: {} }),
    dismissNotification: vi.fn().mockResolvedValue({ data: {} }),
  },
}))

describe('NotificationBell opaque drawer', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useInAppNotificationStore.setState({
      notifications: [
        {
          id: 'notif-1',
          tenant_id: 'ws-1',
          user_id: 'user-1',
          title: 'Document Indexed',
          message: 'Quarterly report is ready for chat queries.',
          category: 'DOCUMENT',
          severity: 'INFO',
          is_read: false,
          read_at: null,
          payload_json: null,
          action_url: '/documents',
          created_at: new Date().toISOString(),
        },
      ],
      unreadCount: 1,
      total: 1,
      page: 1,
      pageSize: 20,
      loading: false,
      error: null,
    })
  })

  it('renders an opaque notification drawer without backdrop-blur or transparent background', () => {
    render(
      <MemoryRouter>
        <NotificationBell />
      </MemoryRouter>
    )

    fireEvent.click(screen.getByRole('button', { name: 'Open notifications' }))

    const popover = screen.getByTestId('notification-popover')
    expect(popover).toBeInTheDocument()
    expect(popover.className).not.toMatch(/backdrop-blur/)
    expect(popover.className).not.toMatch(/bg-background\/\d+/)
    expect(popover.className).toContain('bg-surface')
    expect(popover.className).toContain('dark:bg-surface-elevated')

    // Verify header and footer also do not use translucent backgrounds
    const header = screen.getByText('Notifications').closest('div.border-b')
    expect(header?.className).not.toMatch(/bg-card\/\d+/)
    expect(header?.className).toContain('bg-surface')

    const footerLink = screen.getByText(/View all notifications in Settings/i)
    expect(footerLink.closest('div')?.className).not.toMatch(/bg-card\/\d+/)
    expect(footerLink.closest('div')?.className).toContain('bg-surface')
  })

  it('preserves notification actions (mark all read, dismiss, view details)', () => {
    const markAllAsRead = vi.fn().mockResolvedValue(undefined)
    const dismissNotification = vi.fn().mockResolvedValue(undefined)
    useInAppNotificationStore.setState({ markAllAsRead, dismissNotification } as any)

    render(
      <MemoryRouter>
        <NotificationBell />
      </MemoryRouter>
    )

    fireEvent.click(screen.getByRole('button', { name: 'Open notifications' }))

    expect(screen.getByText('Document Indexed')).toBeInTheDocument()
    expect(screen.getByText('1 unread')).toBeInTheDocument()

    fireEvent.click(screen.getByTitle('Mark all as read'))
    expect(markAllAsRead).toHaveBeenCalledTimes(1)

    fireEvent.click(screen.getByTitle('Dismiss'))
    expect(dismissNotification).toHaveBeenCalledWith('notif-1')
  })
})
