import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { Sidebar } from '@/components/navigation/Sidebar'

const mockFetchSessions = vi.fn()
const mockUpdateSession = vi.fn()
const mockDeleteSession = vi.fn()
const mockArchiveSession = vi.fn()
const mockRestoreSession = vi.fn()
const mockToggleSidebar = vi.fn()

const nowIso = new Date().toISOString()

const mockSessions = [
  {
    id: 'session-1',
    title: 'First Conversation',
    pinned: false,
    archived: false,
    updated_at: nowIso,
    created_at: nowIso,
  },
  {
    id: 'session-2',
    title: 'Second Conversation',
    pinned: false,
    archived: false,
    updated_at: nowIso,
    created_at: nowIso,
  },
]

vi.mock('@/stores/uiStore', () => ({
  useUIStore: () => ({
    sidebarCollapsed: false,
    toggleSidebar: mockToggleSidebar,
  }),
}))

vi.mock('@/stores/authStore', () => ({
  useAuthStore: (selector: (s: any) => any) =>
    selector({
      user: { id: 'user-1', role: 'member' },
    }),
}))

vi.mock('@/stores/chatStore', () => ({
  useChatStore: () => ({
    sessions: mockSessions,
    fetchSessions: mockFetchSessions,
    updateSession: mockUpdateSession,
    deleteSession: mockDeleteSession,
    archiveSession: mockArchiveSession,
    restoreSession: mockRestoreSession,
  }),
}))

function renderSidebar() {
  return render(
    <MemoryRouter initialEntries={['/chat/session-1']}>
      <Sidebar />
    </MemoryRouter>
  )
}

function openMenuForSession(index = 0) {
  const buttons = screen.getAllByRole('button', { name: 'Chat actions' })
  fireEvent.click(buttons[index])
}

describe('Sidebar Chat History Menu Keyboard Shortcuts', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockUpdateSession.mockResolvedValue(true)
    mockArchiveSession.mockResolvedValue(undefined)
    mockRestoreSession.mockResolvedValue(undefined)
    mockDeleteSession.mockResolvedValue(undefined)
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('displays right-aligned P, R, A shortcut hints when menu is open', () => {
    renderSidebar()
    openMenuForSession(0)

    const menu = screen.getByRole('menu')
    expect(menu).toBeInTheDocument()
    expect(screen.getByText('P')).toBeInTheDocument()
    expect(screen.getByText('R')).toBeInTheDocument()
    expect(screen.getByText('A')).toBeInTheDocument()
  })

  it('triggers Pin/Unpin on P (lowercase and uppercase) when menu is open and closes menu', () => {
    renderSidebar()
    openMenuForSession(0)

    fireEvent.keyDown(document, { key: 'p' })
    expect(mockUpdateSession).toHaveBeenCalledTimes(1)
    expect(mockUpdateSession).toHaveBeenCalledWith('session-1', { pinned: true })
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()

    openMenuForSession(1)
    fireEvent.keyDown(document, { key: 'P' })
    expect(mockUpdateSession).toHaveBeenCalledTimes(2)
    expect(mockUpdateSession).toHaveBeenLastCalledWith('session-2', { pinned: true })
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  })

  it('triggers Rename on R when menu is open, closes menu, and focuses rename input', async () => {
    renderSidebar()
    openMenuForSession(0)

    fireEvent.keyDown(document, { key: 'r' })
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()

    const renameInput = await screen.findByRole('textbox', { name: 'Rename chat session' })
    expect(renameInput).toBeInTheDocument()
    expect(renameInput).toHaveValue('First Conversation')
  })

  it('triggers Archive on A when menu is open and closes menu', () => {
    renderSidebar()
    openMenuForSession(0)

    fireEvent.keyDown(document, { key: 'a' })
    expect(mockArchiveSession).toHaveBeenCalledTimes(1)
    expect(mockArchiveSession).toHaveBeenCalledWith('session-1')
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  })

  it('does nothing for P, R, A when menu is closed', () => {
    renderSidebar()

    fireEvent.keyDown(document, { key: 'p' })
    fireEvent.keyDown(document, { key: 'r' })
    fireEvent.keyDown(document, { key: 'a' })

    expect(mockUpdateSession).not.toHaveBeenCalled()
    expect(mockArchiveSession).not.toHaveBeenCalled()
    expect(screen.queryByRole('textbox', { name: 'Rename chat session' })).not.toBeInTheDocument()
  })

  it('ignores shortcuts when typing inside input, textarea, contenteditable, or rename fields', () => {
    renderSidebar()
    openMenuForSession(0)

    const input = document.createElement('input')
    document.body.appendChild(input)
    fireEvent.keyDown(input, { key: 'p', bubbles: true })

    const textarea = document.createElement('textarea')
    document.body.appendChild(textarea)
    fireEvent.keyDown(textarea, { key: 'a', bubbles: true })

    const editable = document.createElement('div')
    editable.setAttribute('contenteditable', 'true')
    Object.defineProperty(editable, 'isContentEditable', { value: true })
    document.body.appendChild(editable)
    fireEvent.keyDown(editable, { key: 'r', bubbles: true })

    expect(mockUpdateSession).not.toHaveBeenCalled()
    expect(mockArchiveSession).not.toHaveBeenCalled()
    expect(screen.getByRole('menu')).toBeInTheDocument()

    input.remove()
    textarea.remove()
    editable.remove()

    // Trigger rename via R, then ensure typing p/a inside rename input does not trigger Pin/Archive
    fireEvent.keyDown(document, { key: 'r' })
    const renameInput = screen.getByRole('textbox', { name: 'Rename chat session' })
    fireEvent.keyDown(renameInput, { key: 'p', bubbles: true })
    fireEvent.keyDown(renameInput, { key: 'a', bubbles: true })
    expect(mockUpdateSession).not.toHaveBeenCalled()
    expect(mockArchiveSession).not.toHaveBeenCalled()
  })

  it('ignores modifier combinations (Ctrl, Meta, Alt) and repeated key events', () => {
    renderSidebar()
    openMenuForSession(0)

    fireEvent.keyDown(document, { key: 'p', ctrlKey: true })
    fireEvent.keyDown(document, { key: 'r', metaKey: true })
    fireEvent.keyDown(document, { key: 'a', altKey: true })
    fireEvent.keyDown(document, { key: 'p', repeat: true })

    expect(mockUpdateSession).not.toHaveBeenCalled()
    expect(mockArchiveSession).not.toHaveBeenCalled()
    expect(screen.getByRole('menu')).toBeInTheDocument()
  })

  it('disables shortcuts immediately after menu dismissal via Escape or outside click', () => {
    renderSidebar()
    openMenuForSession(0)

    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()

    fireEvent.keyDown(document, { key: 'p' })
    fireEvent.keyDown(document, { key: 'a' })
    expect(mockUpdateSession).not.toHaveBeenCalled()
    expect(mockArchiveSession).not.toHaveBeenCalled()

    openMenuForSession(0)
    fireEvent.mouseDown(document.body)
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
    fireEvent.keyDown(document, { key: 'p' })
    expect(mockUpdateSession).not.toHaveBeenCalled()
  })

  it('preserves existing click-based Pin, Rename, Archive, and Delete actions', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm').mockReturnValue(true)
    renderSidebar()

    openMenuForSession(0)
    fireEvent.click(screen.getByRole('menuitem', { name: /Pin/i }))
    expect(mockUpdateSession).toHaveBeenCalledWith('session-1', { pinned: true })

    openMenuForSession(0)
    fireEvent.click(screen.getByRole('menuitem', { name: /Archive/i }))
    expect(mockArchiveSession).toHaveBeenCalledWith('session-1')

    openMenuForSession(0)
    fireEvent.click(screen.getByRole('menuitem', { name: /Rename/i }))
    const renameInput = await screen.findByRole('textbox', { name: 'Rename chat session' })
    fireEvent.change(renameInput, { target: { value: 'Renamed Chat' } })
    fireEvent.keyDown(renameInput, { key: 'Enter' })
    expect(mockUpdateSession).toHaveBeenCalledWith('session-1', { title: 'Renamed Chat' })

    openMenuForSession(0)
    fireEvent.click(screen.getByRole('menuitem', { name: /Delete/i }))
    await waitFor(() => {
      expect(confirmSpy).toHaveBeenCalled()
      expect(mockDeleteSession).toHaveBeenCalledWith('session-1')
    })
  })

  it('cleans up document keydown and mousedown listeners when menu closes or component unmounts', () => {
    const addSpy = vi.spyOn(document, 'addEventListener')
    const removeSpy = vi.spyOn(document, 'removeEventListener')

    const { unmount } = renderSidebar()
    openMenuForSession(0)

    const keydownAdded = addSpy.mock.calls.filter(([type]) => type === 'keydown').length
    const mousedownAdded = addSpy.mock.calls.filter(([type]) => type === 'mousedown').length
    expect(keydownAdded).toBe(1)
    expect(mousedownAdded).toBe(1)

    fireEvent.keyDown(document, { key: 'Escape' })
    expect(removeSpy.mock.calls.filter(([type]) => type === 'keydown').length).toBe(1)
    expect(removeSpy.mock.calls.filter(([type]) => type === 'mousedown').length).toBe(1)

    openMenuForSession(0)
    unmount()
    expect(removeSpy.mock.calls.filter(([type]) => type === 'keydown').length).toBe(2)
    expect(removeSpy.mock.calls.filter(([type]) => type === 'mousedown').length).toBe(2)
  })
})
