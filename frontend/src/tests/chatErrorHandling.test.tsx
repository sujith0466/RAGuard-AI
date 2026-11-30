import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react'
import { AIChatPage, getDraftStorageKey, getSessionDraft } from '@/pages/chat'
import { useAuthStore } from '@/stores/authStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useChatStore } from '@/stores/chatStore'
import { authService } from '@/services/auth/authService'

class MockResizeObserver {
  observe = vi.fn()
  unobserve = vi.fn()
  disconnect = vi.fn()
}
window.ResizeObserver = MockResizeObserver as any

class MockIntersectionObserver {
  observe = vi.fn()
  unobserve = vi.fn()
  disconnect = vi.fn()
}
window.IntersectionObserver = MockIntersectionObserver as any

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((query) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })),
})

vi.mock('react-router-dom', () => ({
  useParams: () => ({ sessionId: 'session-err-1' }),
  useNavigate: () => vi.fn(),
  useLocation: () => ({ pathname: '/chat/session-err-1', state: {} }),
}))

vi.mock('@/api/wrapper', () => ({
  get: vi.fn().mockResolvedValue({ items: [] }),
  post: vi.fn(),
  del: vi.fn(),
}))

vi.mock('@/services/documentService', () => ({
  documentService: {
    listDocuments: vi.fn().mockResolvedValue({ items: [] }),
  },
}))

vi.mock('@/hooks/useVoiceInput', () => ({
  useVoiceInput: () => ({
    isListening: false,
    isSupported: false,
    interimTranscript: '',
    error: null,
    analyserNode: null,
    startListening: vi.fn(),
    stopListening: vi.fn(),
  }),
}))

const mockToast = vi.fn()
vi.mock('@/hooks/useToast', () => ({
  useToast: () => ({ toast: mockToast }),
}))

vi.mock('@/services/auth/authService', () => ({
  authService: {
    refresh: vi.fn(),
  },
}))

function makeSSEResponse(events: string[]) {
  const encoder = new TextEncoder()
  const stream = new ReadableStream({
    start(controller) {
      for (const ev of events) {
        controller.enqueue(encoder.encode(ev))
      }
      controller.close()
    },
  })
  return { ok: true, status: 200, body: stream } as any
}

describe('Batch 4 Closure: AIChatPage SSE Error Handling, 401 Refresh & Rewind Restoration', () => {
  const originalFetch = global.fetch

  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    useAuthStore.setState({
      token: 'stale-token',
      user: { id: 'u1', email: 'u1@example.com', role: 'MEMBER', tenant_id: 'ws1' } as any,
    })
    useWorkspaceStore.setState({
      currentWorkspace: { id: 'ws1', name: 'WS 1' } as any,
    })
    useChatStore.setState({
      sessions: [],
      activeSession: {
        id: 'session-err-1',
        title: 'Test Chat',
        messages: [
          { id: 'msg-u1', role: 'user', message: 'Original question', created_at: '2026-01-01T00:00:00Z' },
          { id: 'msg-a1', role: 'assistant', message: 'Original answer', created_at: '2026-01-01T00:00:01Z' },
        ],
      } as any,
      isLoading: false,
      fetchSession: vi.fn().mockResolvedValue(undefined),
      fetchSessions: vi.fn().mockResolvedValue(undefined),
      rewindSession: vi.fn().mockResolvedValue(undefined),
    } as any)
  })

  afterEach(() => {
    global.fetch = originalFetch
  })

  it('refreshes token on HTTP 401, persists new token in authStore, and retries stream', async () => {
    vi.mocked(authService.refresh).mockResolvedValueOnce('fresh-token-2')
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({ ok: false, status: 401, json: async () => ({ detail: 'Expired' }) })
      .mockResolvedValueOnce(
        makeSSEResponse([
          'event: chunk\ndata: {"chunk_index":0,"text_delta":"Recovered answer","is_final":true}\n\n',
          'event: done\ndata: {}\n\n',
        ])
      )
    global.fetch = fetchMock as any

    render(<AIChatPage />)
    const input = screen.getByPlaceholderText(/Message Veritas RAG/i)
    await act(async () => {
      fireEvent.change(input, { target: { value: 'Hello after 401' } })
      fireEvent.submit(input.closest('form')!)
    })

    await waitFor(() => {
      expect(authService.refresh).toHaveBeenCalledTimes(1)
      expect(useAuthStore.getState().token).toBe('fresh-token-2')
      expect(fetchMock).toHaveBeenCalledTimes(2)
      expect(screen.getByText('Recovered answer')).toBeInTheDocument()
    })
  })

  it.each([
    [403, { detail: 'Workspace permission denied' }, 'Workspace permission denied'],
    [422, { detail: [{ msg: 'Query too short' }] }, 'Query too short'],
    [429, {}, 'Rate limit or token quota exceeded. Please try again shortly.'],
    [503, {}, 'Service temporarily unavailable. Please try again shortly.'],
  ])('handles HTTP %i non-2xx JSON responses and preserves draft', async (statusCode, body, expectedText) => {
    global.fetch = vi.fn().mockResolvedValueOnce({
      ok: false,
      status: statusCode,
      json: async () => body,
    }) as any

    render(<AIChatPage />)
    const input = screen.getByPlaceholderText(/Message Veritas RAG/i)
    await act(async () => {
      fireEvent.change(input, { target: { value: 'Draft query preserved' } })
      fireEvent.submit(input.closest('form')!)
    })

    await waitFor(() => {
      expect(screen.getByText(expectedText)).toBeInTheDocument()
    })

    const draftKey = getDraftStorageKey({ userId: 'u1', workspaceId: 'ws1', sessionId: 'session-err-1' })!
    expect(getSessionDraft(draftKey)).toBe('Draft query preserved')
    expect(screen.getByText('Original question')).toBeInTheDocument()
  })

  it('restores conversation messages and composer input if replacement stream fails during rewind', async () => {
    global.fetch = vi.fn().mockResolvedValueOnce({
      ok: false,
      status: 503,
      json: async () => ({ detail: 'Backend overloaded' }),
    }) as any

    render(<AIChatPage />)

    // Click Edit on the first user message
    const editBtn = screen.getByRole('button', { name: /Edit message/i })
    await act(async () => {
      fireEvent.click(editBtn)
    })

    const editBox = screen.getByDisplayValue('Original question')
    await act(async () => {
      fireEvent.change(editBox, { target: { value: 'Edited question' } })
      fireEvent.click(screen.getByRole('button', { name: /^Send$/i }))
    })

    // Confirm rewind dialog
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Confirm/i })).toBeInTheDocument()
    })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /Confirm/i }))
    })

    await waitFor(() => {
      expect(screen.getByText('Original question')).toBeInTheDocument()
      expect(screen.getByText('Original answer')).toBeInTheDocument()
      expect(screen.getByPlaceholderText(/Message Veritas RAG/i)).toHaveValue('Edited question')
    })
  })
})
