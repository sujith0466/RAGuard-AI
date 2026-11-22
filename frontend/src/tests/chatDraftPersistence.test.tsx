import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react'
import {
  getDraftStorageKey,
  getSessionDraft,
  setSessionDraft,
  clearSessionDraft,
  AIChatPage,
} from '@/pages/chat'
import { useAuthStore } from '@/stores/authStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useChatStore } from '@/stores/chatStore'
import { apiClient } from '@/api/client'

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

// Mock react-router-dom
const mockNavigate = vi.fn()
let mockSessionId: string | undefined = 'session-123'
let mockLocationState: any = {}

vi.mock('react-router-dom', () => ({
  useParams: () => ({ sessionId: mockSessionId }),
  useNavigate: () => mockNavigate,
  useLocation: () => ({ pathname: `/chat/${mockSessionId || ''}`, state: mockLocationState }),
}))

// Mock documentService & api wrapper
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

// Mock voice input hook
vi.mock('@/hooks/useVoiceInput', () => ({
  useVoiceInput: () => ({
    isListening: false,
    isSupported: true,
    volumes: [],
    startRecording: vi.fn(),
    stopRecording: vi.fn(),
    cancelRecording: vi.fn(),
  }),
}))

describe('B6 Phase 3: Chat Draft Storage & Isolation Primitives', () => {
  beforeEach(() => {
    sessionStorage.clear()
    vi.clearAllMocks()
  })

  it('builds compound identity key with user, workspace, and session ID', () => {
    const key = getDraftStorageKey({
      userId: 'user-001',
      workspaceId: 'ws-abc',
      sessionId: 'session-xyz',
    })
    expect(key).toBe('raguard_chat_draft:user-001:ws-abc:session-xyz')
  })

  it('uses "new" as session identifier when sessionId is omitted or null', () => {
    const key = getDraftStorageKey({
      userId: 'user-001',
      workspaceId: 'ws-abc',
      sessionId: null,
    })
    expect(key).toBe('raguard_chat_draft:user-001:ws-abc:new')
  })

  it('returns null and prohibits draft key generation before user hydration', () => {
    const keyNoUser = getDraftStorageKey({
      userId: null,
      workspaceId: 'ws-abc',
      sessionId: 'session-1',
    })
    expect(keyNoUser).toBeNull()
  })

  it('returns null and prohibits draft key generation before workspace hydration', () => {
    const keyNoWs = getDraftStorageKey({
      userId: 'user-001',
      workspaceId: null,
      sessionId: 'session-1',
    })
    expect(keyNoWs).toBeNull()
  })

  it('stores and retrieves drafts safely via getSessionDraft and setSessionDraft', () => {
    const testKey = 'raguard_chat_draft:u1:w1:s1'
    expect(getSessionDraft(testKey)).toBe('')

    setSessionDraft(testKey, 'Unsubmitted draft analysis')
    expect(getSessionDraft(testKey)).toBe('Unsubmitted draft analysis')
    expect(sessionStorage.getItem(testKey)).toBe('Unsubmitted draft analysis')

    // Setting empty string removes draft
    setSessionDraft(testKey, '')
    expect(getSessionDraft(testKey)).toBe('')
    expect(sessionStorage.getItem(testKey)).toBeNull()
  })

  it('safely handles null or undefined keys without throwing exceptions', () => {
    expect(getSessionDraft(null)).toBe('')
    expect(() => setSessionDraft(null, 'Some text')).not.toThrow()
    expect(() => clearSessionDraft(null)).not.toThrow()
  })
})

describe('B6 Phase 3: AIChatPage Component Draft Lifecycle & Persistence', () => {
  const mockUserA = {
    id: 'user-A',
    email: 'userA@veritas.internal',
    tenant_id: 'ws-1',
    role: 'member',
  }

  const mockUserB = {
    id: 'user-B',
    email: 'userB@veritas.internal',
    tenant_id: 'ws-1',
    role: 'member',
  }

  const mockWorkspace1 = {
    id: 'ws-1',
    name: 'Workspace 1',
    slug: 'ws-1',
    status: 'ACTIVE' as const,
    provisioning_status: 'READY' as const,
    updated_at: new Date().toISOString(),
  }

  const mockWorkspace2 = {
    id: 'ws-2',
    name: 'Workspace 2',
    slug: 'ws-2',
    status: 'ACTIVE' as const,
    provisioning_status: 'READY' as const,
    updated_at: new Date().toISOString(),
  }

  beforeEach(() => {
    sessionStorage.clear()
    vi.clearAllMocks()
    vi.useFakeTimers()
    mockSessionId = 'session-123'
    mockLocationState = {}

    vi.spyOn(apiClient, 'get').mockResolvedValue({
      data: { items: [] },
      status: 200,
      statusText: 'OK',
      headers: {},
      config: {} as any,
    })

    vi.spyOn(useChatStore.getState(), 'fetchSession').mockResolvedValue(undefined as any)
    vi.spyOn(useChatStore.getState(), 'fetchSessions').mockResolvedValue(undefined as any)

    useAuthStore.setState({
      status: 'AUTHENTICATED',
      user: mockUserA as any,
      token: 'valid-test-token',
    })

    useWorkspaceStore.setState({
      currentWorkspace: mockWorkspace1,
      isResolvingWorkspace: false,
    })

    useChatStore.setState({
      activeSession: {
        id: 'session-123',
        tenant_id: 'ws-1',
        user_id: 'user-A',
        title: 'Test Session',
        messages: [],
        pinned: false,
        archived: false,
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
      } as any,
    })
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('Requirement 1 & 17: persists draft after 300ms debounce and cleans up timer', () => {
    render(<AIChatPage />)

    const textarea = screen.getByPlaceholderText(/Message Veritas RAG/i)
    fireEvent.change(textarea, { target: { value: 'Draft query under composition' } })

    const expectedKey = 'raguard_chat_draft:user-A:ws-1:session-123'

    // At 100ms, draft must NOT yet be persisted (debouncing active)
    act(() => {
      vi.advanceTimersByTime(100)
    })
    expect(sessionStorage.getItem(expectedKey)).toBeNull()

    // At 300ms, debounce fires and persists draft
    act(() => {
      vi.advanceTimersByTime(200)
    })
    expect(sessionStorage.getItem(expectedKey)).toBe('Draft query under composition')
  })

  it('Requirement 2: restores pre-existing draft from sessionStorage on component remount', () => {
    const key = 'raguard_chat_draft:user-A:ws-1:session-123'
    sessionStorage.setItem(key, 'Restored message content from previous visit')

    render(<AIChatPage />)

    const textarea = screen.getByPlaceholderText(/Message Veritas RAG/i) as HTMLTextAreaElement
    expect(textarea.value).toBe('Restored message content from previous visit')
  })

  it('Requirement 3 & 4: guarantees strict user and workspace isolation', () => {
    // User A has draft in ws-1
    const keyUserAWs1 = 'raguard_chat_draft:user-A:ws-1:session-123'
    sessionStorage.setItem(keyUserAWs1, 'User A Private Research')

    // Switch to User B in same workspace
    useAuthStore.setState({ user: mockUserB as any })

    const { unmount } = render(<AIChatPage />)
    const textareaB = screen.getByPlaceholderText(/Message Veritas RAG/i) as HTMLTextAreaElement
    // User B must NOT see User A's draft
    expect(textareaB.value).toBe('')
    unmount()

    // Switch back to User A, but in Workspace 2
    useAuthStore.setState({ user: mockUserA as any })
    useWorkspaceStore.setState({ currentWorkspace: mockWorkspace2 })

    render(<AIChatPage />)
    const textareaWs2 = screen.getByPlaceholderText(/Message Veritas RAG/i) as HTMLTextAreaElement
    // User A in Workspace 2 must NOT see Workspace 1's draft
    expect(textareaWs2.value).toBe('')
  })

  it('Requirement 6: does NOT persist or read drafts before identity/workspace hydration', () => {
    useAuthStore.setState({ user: null })
    useWorkspaceStore.setState({ currentWorkspace: null })

    render(<AIChatPage />)

    const textarea = screen.getByPlaceholderText(/Message Veritas RAG/i)
    fireEvent.change(textarea, { target: { value: 'Pre-hydration typing' } })

    act(() => {
      vi.advanceTimersByTime(500)
    })

    // Zero items written to sessionStorage
    expect(sessionStorage.length).toBe(0)
  })

  it('Requirement 7: handles workspace switching by cancelling pending debounces and switching drafts', () => {
    render(<AIChatPage />)

    const textarea = screen.getByPlaceholderText(/Message Veritas RAG/i)
    fireEvent.change(textarea, { target: { value: 'Workspace 1 incomplete query' } })

    // Workspace changes before 300ms debounce fires
    act(() => {
      useWorkspaceStore.setState({ currentWorkspace: mockWorkspace2 })
      vi.advanceTimersByTime(350)
    })

    // Workspace 2 must have no draft
    const ws2Key = 'raguard_chat_draft:user-A:ws-2:session-123'
    expect(sessionStorage.getItem(ws2Key)).toBeNull()
  })

  it('Requirement 8, 11, 12, 13, 14, 15: preserves draft and shows manual recovery on unknown persistence (network error)', async () => {
    vi.useRealTimers()

    // Mock global fetch to simulate network error during stream
    const originalFetch = global.fetch
    global.fetch = vi.fn().mockRejectedValue(new Error('Network disconnected (503 / timeout)'))

    const key = 'raguard_chat_draft:user-A:ws-1:session-123'
    sessionStorage.setItem(key, 'Critical user submission')

    render(<AIChatPage />)

    const textarea = screen.getByPlaceholderText(/Message Veritas RAG/i) as HTMLTextAreaElement
    expect(textarea.value).toBe('Critical user submission')

    const form = textarea.closest('form')!
    await act(async () => {
      fireEvent.submit(form)
    })

    // Composer must be emptied after submission
    expect(textarea.value).toBe('')

    // Draft MUST still be preserved in sessionStorage
    expect(sessionStorage.getItem(key)).toBe('Critical user submission')

    // Unknown persistence banner must appear
    const banner = await screen.findByTestId('unknown-persistence-banner')
    expect(banner).toBeInTheDocument()
    expect(screen.getByText(/Submission status unknown/i)).toBeInTheDocument()

    // Clicking "Restore Draft" puts it back in textarea without auto-resend
    const restoreBtn = screen.getByTestId('restore-draft-button')
    fireEvent.click(restoreBtn)

    expect(textarea.value).toBe('Critical user submission')

    global.fetch = originalFetch
  })

  it('Requirement 9: clears draft from sessionStorage when verified post-commit event arrives', async () => {
    vi.useRealTimers()

    // Mock fetch with continuous SSE stream returning progress event
    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(
          new TextEncoder().encode('event: progress\ndata: {"stage": "retrieving", "message": "Searching..."}\n\n')
        )
        controller.enqueue(
          new TextEncoder().encode('event: done\ndata: {}\n\n')
        )
        controller.close()
      },
    })

    const originalFetch = global.fetch
    global.fetch = vi.fn().mockResolvedValue({
      ok: true,
      body: stream,
    } as any)

    const key = 'raguard_chat_draft:user-A:ws-1:session-123'
    sessionStorage.setItem(key, 'Confirmed message prompt')

    render(<AIChatPage />)

    const textarea = screen.getByPlaceholderText(/Message Veritas RAG/i)
    const form = textarea.closest('form')!

    await act(async () => {
      fireEvent.submit(form)
    })

    await waitFor(() => {
      // Confirmed post-commit event received: draft cleared from sessionStorage
      expect(sessionStorage.getItem(key)).toBeNull()
    })

    // Unknown persistence banner must NOT appear
    expect(screen.queryByTestId('unknown-persistence-banner')).toBeNull()

    global.fetch = originalFetch
  })

  it('Requirement 10: out-of-continuity and generic SSE errors do NOT confirm persistence', async () => {
    vi.useRealTimers()

    // Stream returns generic error event without valid progress/chunk
    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(
          new TextEncoder().encode('event: error\ndata: {"detail": "Internal inference worker failed"}\n\n')
        )
        controller.close()
      },
    })

    const originalFetch = global.fetch
    global.fetch = vi.fn().mockResolvedValue({
      ok: true,
      body: stream,
    } as any)

    const key = 'raguard_chat_draft:user-A:ws-1:session-123'
    sessionStorage.setItem(key, 'Prompt that encounters server error')

    render(<AIChatPage />)

    const textarea = screen.getByPlaceholderText(/Message Veritas RAG/i)
    const form = textarea.closest('form')!

    await act(async () => {
      fireEvent.submit(form)
    })

    // Draft is NOT cleared
    expect(sessionStorage.getItem(key)).toBe('Prompt that encounters server error')

    // Banner indicates unknown persistence
    const banner = await screen.findByTestId('unknown-persistence-banner')
    expect(banner).toBeInTheDocument()

    // Test discard button removes draft and dismisses banner
    const discardBtn = screen.getByTestId('discard-draft-button')
    fireEvent.click(discardBtn)

    expect(sessionStorage.getItem(key)).toBeNull()
    await waitFor(() => {
      expect(screen.queryByTestId('unknown-persistence-banner')).toBeNull()
    })

    global.fetch = originalFetch
  })

  it('Requirement 16: explicit message edit triggers rewind confirmation warning dialog with message count', async () => {
    vi.useRealTimers()

    const mockRewindSession = vi.fn().mockResolvedValue(undefined)
    useChatStore.setState({
      rewindSession: mockRewindSession,
      activeSession: {
        id: 'session-123',
        tenant_id: 'ws-1',
        title: 'Test Session',
        messages: [
          { id: 'm1', session_id: 'session-123', role: 'user', message: 'First query', created_at: '' },
          { id: 'm2', session_id: 'session-123', role: 'assistant', message: 'First response', created_at: '' },
          { id: 'm3', session_id: 'session-123', role: 'user', message: 'Second query to edit', created_at: '' },
          { id: 'm4', session_id: 'session-123', role: 'assistant', message: 'Second response', created_at: '' },
        ],
        created_at: '',
        updated_at: '',
      } as any,
    })

    render(<AIChatPage />)

    // Find the edit button for m3
    const editButtons = screen.getAllByRole('button', { name: /Edit message/i })
    expect(editButtons.length).toBeGreaterThanOrEqual(1)

    // Click edit on the target message (m3 is 2nd user message)
    fireEvent.click(editButtons[1])

    // Save edit in MessageEditInput (button labeled "Send")
    const saveButton = screen.getByRole('button', { name: /^Send$/i })
    fireEvent.click(saveButton)

    // Dialog must open displaying warning and message count (m3 and m4 = 2 messages)
    const dialog = await screen.findByTestId('rewind-confirmation-dialog')
    expect(dialog).toBeInTheDocument()
    expect(screen.getByText(/Rewind Conversation History\?/i)).toBeInTheDocument()
    expect(screen.getByText(/delete this message and all subsequent messages \(2 messages total\)/i)).toBeInTheDocument()

    // Test cancel does not rewind
    const cancelBtn = screen.getByTestId('cancel-rewind-button')
    fireEvent.click(cancelBtn)
    expect(mockRewindSession).not.toHaveBeenCalled()
  })
})
