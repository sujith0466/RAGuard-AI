import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react'
import { AIChatPage } from '@/pages/chat'
import { useAuthStore } from '@/stores/authStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useChatStore, isDefaultChatTitle } from '@/stores/chatStore'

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

const mockNavigate = vi.fn()
let mockSessionId = 'session-auto-1'

vi.mock('react-router-dom', () => ({
  useParams: () => ({ sessionId: mockSessionId }),
  useNavigate: () => mockNavigate,
  useLocation: () => ({ pathname: `/chat/${mockSessionId}`, state: {} }),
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
    startListening: vi.fn(),
    stopListening: vi.fn(),
    resetTranscript: vi.fn(),
  }),
}))

function createMockSseResponse(events: Array<{ event: string; data: unknown }>) {
  const encoder = new TextEncoder()
  const payload = events
    .map((e) => `event: ${e.event}\ndata: ${typeof e.data === 'string' ? e.data : JSON.stringify(e.data)}\n\n`)
    .join('')
  const stream = new ReadableStream({
    start(controller) {
      controller.enqueue(encoder.encode(payload))
      controller.close()
    },
  })
  return {
    ok: true,
    status: 200,
    body: stream,
  } as unknown as Response
}

describe('isDefaultChatTitle', () => {
  it('identifies default chat titles', () => {
    expect(isDefaultChatTitle('New Chat')).toBe(true)
    expect(isDefaultChatTitle('Untitled Chat')).toBe(true)
    expect(isDefaultChatTitle('   ')).toBe(true)
    expect(isDefaultChatTitle(null)).toBe(true)
    expect(isDefaultChatTitle('API Authentication Standards')).toBe(false)
  })
})

describe('AIChatPage intelligent AI chat naming', () => {
  const mockAutoNameSession = vi.fn()
  const mockFetchSessions = vi.fn()
  const mockFetchSession = vi.fn()

  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    mockSessionId = 'session-auto-1'

    useAuthStore.setState({
      user: { id: 'user-1', tenant_id: 'ws-1', email: 'test@example.com' } as any,
      token: 'token-123',
    })
    useWorkspaceStore.setState({
      currentWorkspace: { id: 'ws-1', name: 'Test Workspace' } as any,
    })

    mockAutoNameSession.mockImplementation(async (id: string) => {
      const aiTitle = 'API Authentication Standards'
      useChatStore.setState((state) => ({
        sessions: state.sessions.map((s) => (s.id === id ? { ...s, title: aiTitle } : s)),
        activeSession: state.activeSession?.id === id ? { ...state.activeSession, title: aiTitle } : state.activeSession,
      }))
      return true
    })
    mockFetchSessions.mockResolvedValue(undefined)
    mockFetchSession.mockResolvedValue(undefined)

    useChatStore.setState({
      sessions: [
        {
          id: 'session-auto-1',
          tenant_id: 'ws-1',
          user_id: 'user-1',
          title: 'New Chat',
          pinned: false,
          archived: false,
          created_at: new Date().toISOString(),
          updated_at: new Date().toISOString(),
        },
      ],
      activeSession: {
        id: 'session-auto-1',
        tenant_id: 'ws-1',
        user_id: 'user-1',
        title: 'New Chat',
        pinned: false,
        archived: false,
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
        messages: [],
      },
      fetchSessions: mockFetchSessions,
      fetchSession: mockFetchSession,
      autoNameSession: mockAutoNameSession,
    } as any)
  })

  it('calls autoNameSession once after the first successful exchange and never on follow-up messages', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation(() =>
        Promise.resolve(
          createMockSseResponse([
            { event: 'chunk', data: { text_delta: 'Internal APIs use short-lived JWTs.', is_final: true } },
            { event: 'done', data: {} },
          ])
        )
      )
    )

    render(<AIChatPage />)

    const textarea = screen.getByPlaceholderText(/Message Veritas RAG/i)
    await act(async () => {
      fireEvent.change(textarea, { target: { value: 'Retrieve internal API authentication and token lifecycle standards.' } })
    })
    await act(async () => {
      fireEvent.submit(textarea.closest('form')!)
    })

    await waitFor(() => {
      expect(mockAutoNameSession).toHaveBeenCalledTimes(1)
    })
    expect(mockAutoNameSession).toHaveBeenCalledWith('session-auto-1')
    expect(useChatStore.getState().activeSession?.title).toBe('API Authentication Standards')
    expect(useChatStore.getState().sessions[0].title).toBe('API Authentication Standards')

    // Follow-up message must NOT trigger autoNameSession again
    await act(async () => {
      fireEvent.change(textarea, { target: { value: 'What is the token TTL?' } })
    })
    await act(async () => {
      fireEvent.submit(textarea.closest('form')!)
    })

    await waitFor(() => {
      expect(mockFetchSessions).toHaveBeenCalledTimes(2)
    })
    expect(mockAutoNameSession).toHaveBeenCalledTimes(1)
  })

  it('does not overwrite a manually renamed chat title', async () => {
    useChatStore.setState((state) => ({
      sessions: state.sessions.map((s) => ({ ...s, title: 'Custom Legal Review' })),
      activeSession: state.activeSession ? { ...state.activeSession, title: 'Custom Legal Review' } : null,
    }))

    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        createMockSseResponse([
          { event: 'chunk', data: { text_delta: 'Answer here.', is_final: true } },
          { event: 'done', data: {} },
        ])
      )
    )

    render(<AIChatPage />)

    const textarea = screen.getByPlaceholderText(/Message Veritas RAG/i)
    await act(async () => {
      fireEvent.change(textarea, { target: { value: 'Summarize clause 4' } })
    })
    await act(async () => {
      fireEvent.submit(textarea.closest('form')!)
    })

    await waitFor(() => {
      expect(mockFetchSessions).toHaveBeenCalledTimes(1)
    })
    expect(mockAutoNameSession).not.toHaveBeenCalled()
    expect(useChatStore.getState().activeSession?.title).toBe('Custom Legal Review')
  })

  it('does not auto-name when stream fails with no generated response', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        createMockSseResponse([{ event: 'error', data: { message: 'Model unavailable' } }])
      )
    )

    render(<AIChatPage />)

    const textarea = screen.getByPlaceholderText(/Message Veritas RAG/i)
    await act(async () => {
      fireEvent.change(textarea, { target: { value: 'Why did this fail?' } })
    })
    await act(async () => {
      fireEvent.submit(textarea.closest('form')!)
    })

    await waitFor(() => {
      expect(mockFetchSessions).toHaveBeenCalledTimes(1)
    })
    expect(mockAutoNameSession).not.toHaveBeenCalled()
    expect(useChatStore.getState().activeSession?.title).toBe('New Chat')
  })

  it('auto-names a reopened historical New Chat session when a completed exchange exists', async () => {
    useChatStore.setState((state) => ({
      activeSession: {
        ...state.activeSession!,
        title: 'New Chat',
        messages: [
          {
            id: 'msg-1',
            session_id: 'session-auto-1',
            role: 'user',
            message: 'Explain our SOC2 audit logging retention rules',
            created_at: new Date().toISOString(),
          },
          {
            id: 'msg-2',
            session_id: 'session-auto-1',
            role: 'assistant',
            message: 'Audit logs are retained for 7 years.',
            created_at: new Date().toISOString(),
          },
        ],
      },
    }))

    render(<AIChatPage />)

    await waitFor(() => {
      expect(mockAutoNameSession).toHaveBeenCalledWith('session-auto-1')
    })
    expect(useChatStore.getState().sessions[0].title).toBe('API Authentication Standards')
  })

  it('retries auto-naming gracefully if an earlier autoNameSession call returned false', async () => {
    mockAutoNameSession
      .mockResolvedValueOnce(false)
      .mockImplementationOnce(async (id: string) => {
        useChatStore.setState((state) => ({
          sessions: state.sessions.map((s) => (s.id === id ? { ...s, title: 'Token Lifecycle Policy' } : s)),
          activeSession: state.activeSession?.id === id ? { ...state.activeSession, title: 'Token Lifecycle Policy' } : state.activeSession,
        }))
        return true
      })

    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        createMockSseResponse([
          { event: 'chunk', data: { text_delta: 'Answer.', is_final: true } },
          { event: 'done', data: {} },
        ])
      )
    )

    render(<AIChatPage />)

    const textarea = screen.getByPlaceholderText(/Message Veritas RAG/i)
    await act(async () => {
      fireEvent.change(textarea, { target: { value: 'First query fails title update' } })
    })
    await act(async () => {
      fireEvent.submit(textarea.closest('form')!)
    })

    await waitFor(() => {
      expect(mockAutoNameSession).toHaveBeenCalledTimes(2)
    })
    expect(useChatStore.getState().activeSession?.title).toBe('Token Lifecycle Policy')
  })
})
