import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react'
import { AIChatPage, getDraftStorageKey, getSessionDraft } from '@/pages/chat'
import { useAuthStore } from '@/stores/authStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useChatStore } from '@/stores/chatStore'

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

vi.mock('react-router-dom', () => ({
  useParams: () => ({}),
  useNavigate: () => mockNavigate,
  useLocation: () => ({ pathname: '/chat', state: {} }),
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
    volumes: [],
    startRecording: vi.fn(),
    stopRecording: vi.fn(),
    cancelRecording: vi.fn(),
  }),
}))

vi.mock('@/components/common/Toast', () => ({
  useToast: () => ({ toast: vi.fn() }),
}))

describe('Suggested Question Submission & Composer Isolation', () => {
  const mockCreateSession = vi.fn().mockResolvedValue({ id: 'new-sess-1', title: 'New Chat' })

  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    useAuthStore.setState({ token: 'tok', user: { id: 'u1', email: 'u1@test.com' } as any })
    useWorkspaceStore.setState({ currentWorkspace: { id: 'ws1', name: 'WS1' } as any })
    useChatStore.setState({
      sessions: [],
      activeSession: null,
      fetchSession: vi.fn().mockResolvedValue(undefined),
      fetchSessions: vi.fn().mockResolvedValue(undefined),
      createSession: mockCreateSession,
    } as any)
  })

  it('submits suggested question once without duplicating it in composer or new session draft', async () => {
    render(<AIChatPage />)

    const suggestedBtn = screen.getByRole('button', {
      name: /Summarize data retention and encryption controls across active policies\./i,
    })

    // Rapid double-click should still only submit once
    await act(async () => {
      fireEvent.click(suggestedBtn)
      fireEvent.click(suggestedBtn)
    })

    await waitFor(() => {
      expect(mockCreateSession).toHaveBeenCalledTimes(1)
      expect(mockNavigate).toHaveBeenCalledWith('/chat/new-sess-1', {
        replace: true,
        state: {
          initialQuery: 'Summarize data retention and encryption controls across active policies.',
        },
      })
    })

    // Composer remains empty and new session draft must NOT hold the submitted suggested question
    const composer = screen.getByPlaceholderText(/Message Veritas RAG/i)
    expect(composer).toHaveValue('')
    const newKey = getDraftStorageKey({ userId: 'u1', workspaceId: 'ws1', sessionId: 'new-sess-1' })!
    expect(getSessionDraft(newKey)).toBe('')
  })

  it('preserves manually typed unsent text when a suggested question is clicked', async () => {
    render(<AIChatPage />)

    const composer = screen.getByPlaceholderText(/Message Veritas RAG/i)
    await act(async () => {
      fireEvent.change(composer, { target: { value: 'My unsent manual question' } })
    })
    expect(composer).toHaveValue('My unsent manual question')

    const suggestedBtn = screen.getByRole('button', {
      name: /Retrieve internal API authentication and token lifecycle standards\./i,
    })
    await act(async () => {
      fireEvent.click(suggestedBtn)
    })

    await waitFor(() => {
      expect(mockCreateSession).toHaveBeenCalledTimes(1)
    })
    expect(composer).toHaveValue('My unsent manual question')
  })
})
