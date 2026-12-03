import { useEffect, useState, useMemo, useRef } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { motion, AnimatePresence } from 'framer-motion'
import {
  LayoutDashboard,
  Shield,
  ChevronLeft,
  ChevronRight,
  Activity,
  FileText,
  Workflow,
  BarChart3,
  Brain,
  MessageSquare,
  Plus,

  Pencil,
  Trash2,
  Pin,
  Archive,
  ArchiveRestore,
  MoreHorizontal
} from 'lucide-react'
import { isToday, isYesterday, differenceInCalendarDays, parseISO } from 'date-fns'

import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/common/Tooltip'
import { useUIStore } from '@/stores/uiStore'
import { useAuthStore } from '@/stores/authStore'
import { useChatStore, ChatSession } from '@/stores/chatStore'
import { cn } from '@/utils/cn'
import { sidebarVariants, sidebarLabelVariants } from '@/motion'

interface NavItem {
  name: string
  href: string
  icon: React.ElementType
  adminOnly?: boolean
  matchPrefix?: boolean
}

interface NavGroup {
  group?: string
  items: NavItem[]
}

const navigation: NavGroup[] = [
  {
    items: [
      { name: 'Dashboard', href: '/dashboard', icon: LayoutDashboard },
      { name: 'Workspace Analytics', href: '/workspace-analytics', icon: Activity, adminOnly: true },
      { name: 'Knowledge', href: '/knowledge', icon: Brain, adminOnly: true },
      { name: 'Documents', href: '/documents', icon: FileText, adminOnly: true },
      { name: 'Knowledge Processing', href: '/knowledge-processing', icon: Workflow, adminOnly: true },
      { name: 'AI Reliability & Diag', href: '/reliability', icon: BarChart3, adminOnly: true, matchPrefix: true },
      { name: 'Knowledge Health', href: '/knowledge-health', icon: Activity, adminOnly: true, matchPrefix: true },
      { name: 'Admin Portal', href: '/admin', icon: Shield, adminOnly: true, matchPrefix: true },
    ],
  },
]

export function Sidebar() {
  const location = useLocation()
  const navigate = useNavigate()
  const { sidebarCollapsed, toggleSidebar } = useUIStore()
  const user = useAuthStore((s) => s.user)

  const { sessions, fetchSessions, updateSession, deleteSession, archiveSession, restoreSession } = useChatStore()

  useEffect(() => {
    fetchSessions()
  }, [fetchSessions])

  const handleNewChat = () => {
    navigate('/chat', { state: { autoFocus: Date.now() } })
  }

  const groupedSessions = useMemo(() => {
    const groups = {
      pinned: [] as ChatSession[],
      today: [] as ChatSession[],
      yesterday: [] as ChatSession[],
      previous7Days: [] as ChatSession[],
      older: [] as ChatSession[]
    }

    sessions.forEach(session => {
      if (session.pinned) {
        groups.pinned.push(session)
        return
      }

      const date = parseISO(session.updated_at)
      const diff = differenceInCalendarDays(new Date(), date)
      if (diff <= 0 || isToday(date)) groups.today.push(session)
      else if (diff === 1 || isYesterday(date)) groups.yesterday.push(session)
      else if (diff <= 7) groups.previous7Days.push(session)
      else groups.older.push(session)
    })

    return groups
  }, [sessions])

  return (
    <motion.aside
      variants={sidebarVariants}
      initial={sidebarCollapsed ? 'collapsed' : 'expanded'}
      animate={sidebarCollapsed ? 'collapsed' : 'expanded'}
      className="relative z-40 hidden h-screen flex-col border-r border-border/60 bg-surface/40 backdrop-blur-xl md:flex shrink-0"
    >
      <div className="flex h-14 items-center justify-between px-4 border-b border-border/50">
        <Link
          to="/"
          aria-label="Veritas RAG Home"
          title="Veritas RAG Home - Return to landing page"
          className="flex items-center gap-2.5 overflow-hidden min-w-0 group rounded-lg outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-1 p-0.5"
        >
          <div className="relative flex h-7 w-7 shrink-0 items-center justify-center rounded-lg overflow-hidden transition-transform group-hover:scale-105">
            <img
              src="/veritas-rag-icon-light.png"
              alt="Veritas RAG"
              width={28}
              height={28}
              className="h-7 w-7 object-contain dark:hidden"
              decoding="async"
            />
            <img
              src="/veritas-rag-icon-dark.png"
              alt="Veritas RAG"
              width={28}
              height={28}
              className="h-7 w-7 object-contain hidden dark:block"
              decoding="async"
            />
          </div>
          <AnimatePresence initial={false}>
            {!sidebarCollapsed && (
              <motion.div
                variants={sidebarLabelVariants}
                initial="collapsed"
                animate="expanded"
                exit="collapsed"
                className="overflow-hidden min-w-0"
              >
                <div className="font-bold text-sm text-foreground whitespace-nowrap tracking-tight group-hover:text-primary transition-colors">
                  Veritas RAG
                </div>
              </motion.div>
            )}
          </AnimatePresence>
        </Link>
      </div>

      <button
        onClick={toggleSidebar}
        aria-label={sidebarCollapsed ? "Expand navigation sidebar" : "Collapse navigation sidebar"}
        className="absolute -right-3 top-[3.75rem] z-50 flex h-6 w-6 items-center justify-center rounded-full border border-border bg-surface text-muted-foreground shadow-sm hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary transition-colors"
      >
        {sidebarCollapsed ? <ChevronRight className="h-3.5 w-3.5" /> : <ChevronLeft className="h-3.5 w-3.5" />}
      </button>

      <div className="flex-1 overflow-y-auto overflow-x-hidden py-3 scrollbar-none flex flex-col">
        <TooltipProvider delayDuration={150}>
          {/* Main Navigation */}
          <nav className="px-2 space-y-1 pb-4">
            {navigation.map((section, i) => {
              const roleStr = String(user?.role || '').trim().toLowerCase()
              const items = section.items.filter(item => !item.adminOnly || ['admin', 'owner', 'platform_admin'].includes(roleStr))
              if (items.length === 0) return null

              return (
                <div key={i} className="mb-2">
                  {i > 0 && <div className="h-px bg-border/40 mx-2 my-2" />}
                  <div className="space-y-0.5">
                    {items.map((item) => {
                      const isActive = item.matchPrefix
                        ? location.pathname.startsWith(item.href)
                        : location.pathname === item.href

                      const navLink = (
                        <Link
                          key={item.name}
                          to={item.href}
                          aria-label={sidebarCollapsed ? item.name : undefined}
                          className={cn(
                            'group relative flex items-center gap-2.5 rounded-lg px-2 py-2 text-sm transition-colors outline-none focus-visible:ring-2 focus-visible:ring-primary',
                            isActive ? 'text-primary' : 'text-muted-foreground hover:text-foreground hover:bg-muted/60',
                            sidebarCollapsed && 'justify-center px-2'
                          )}
                        >
                          {isActive && (
                            <motion.div
                              layoutId="sidebar-active-bg"
                              className="absolute inset-0 rounded-lg bg-primary/8"
                              transition={{ type: 'spring', stiffness: 400, damping: 35 }}
                            />
                          )}
                          <item.icon className={cn('h-4 w-4 shrink-0 z-10 transition-colors', isActive ? 'text-primary' : 'text-muted-foreground group-hover:text-foreground')} />
                          <AnimatePresence initial={false}>
                            {!sidebarCollapsed && (
                              <motion.span variants={sidebarLabelVariants} initial="collapsed" animate="expanded" exit="collapsed" className="z-10 font-medium whitespace-nowrap overflow-hidden text-sm">
                                {item.name}
                              </motion.span>
                            )}
                          </AnimatePresence>
                        </Link>
                      )

                      if (sidebarCollapsed) {
                        return (
                          <Tooltip key={item.name}>
                            <TooltipTrigger asChild>
                              {navLink}
                            </TooltipTrigger>
                            <TooltipContent side="right" sideOffset={12}>
                              {item.name}
                            </TooltipContent>
                          </Tooltip>
                        )
                      }

                      return navLink
                    })}
                  </div>
                </div>
              )
            })}
          </nav>

          {/* Chat History Section */}
          <div className="flex-1 px-2 mt-2">
            {!sidebarCollapsed ? (
              <button
                onClick={handleNewChat}
                className="w-full flex items-center gap-2.5 rounded-lg px-2 py-2 text-sm text-muted-foreground hover:text-foreground hover:bg-muted/60 transition-colors outline-none focus-visible:ring-2 focus-visible:ring-primary"
              >
                <Plus className="h-4 w-4 shrink-0 transition-colors" />
                <span className="font-medium text-sm whitespace-nowrap overflow-hidden">New Chat</span>
              </button>
            ) : (
              <Tooltip>
                <TooltipTrigger asChild>
                  <button
                    onClick={handleNewChat}
                    className="w-full flex items-center justify-center rounded-lg px-2 py-2 text-sm text-muted-foreground hover:text-foreground hover:bg-muted/60 transition-colors outline-none focus-visible:ring-2 focus-visible:ring-primary"
                    aria-label="New Chat"
                  >
                    <Plus className="h-4 w-4 shrink-0 transition-colors" />
                  </button>
                </TooltipTrigger>
                <TooltipContent side="right" sideOffset={12}>
                  New Chat
                </TooltipContent>
              </Tooltip>
            )}

            {/* Collapsed Recent Chat History */}
            {sidebarCollapsed && sessions.length > 0 && (
              <div className="mt-2 pt-2 border-t border-border/40 space-y-1">
                {sessions.slice(0, 5).map((session) => {
                  const isChatActive = location.pathname === `/chat/${session.id}`
                  return (
                    <Tooltip key={session.id}>
                      <TooltipTrigger asChild>
                        <Link
                          to={`/chat/${session.id}`}
                          aria-label={session.title || 'Chat session'}
                          className={cn(
                            'flex items-center justify-center rounded-lg px-2 py-2 text-sm transition-colors outline-none focus-visible:ring-2 focus-visible:ring-primary',
                            isChatActive
                              ? 'bg-muted/80 text-foreground font-medium'
                              : 'text-muted-foreground hover:bg-muted/40 hover:text-foreground'
                          )}
                        >
                          {session.pinned ? (
                            <Pin className="h-4 w-4 shrink-0 text-primary fill-primary/30" />
                          ) : (
                            <MessageSquare className="h-4 w-4 shrink-0 opacity-70" />
                          )}
                        </Link>
                      </TooltipTrigger>
                      <TooltipContent side="right" sideOffset={12} className="max-w-xs truncate">
                        {session.title || 'Untitled Chat'}
                      </TooltipContent>
                    </Tooltip>
                  )
                })}
              </div>
            )}

            {!sidebarCollapsed && (
              <div className="mt-4 space-y-4 pb-4">
              {groupedSessions.pinned.length > 0 && (
                <ChatGroup
                  title="Pinned"
                  sessions={groupedSessions.pinned}
                  location={location}
                  onDelete={deleteSession}
                  onUpdate={updateSession}
                  onArchive={archiveSession}
                  onRestore={restoreSession}
                />
              )}
              {groupedSessions.today.length > 0 && (
                <ChatGroup title="Today" sessions={groupedSessions.today} location={location} onDelete={deleteSession} onUpdate={updateSession} onArchive={archiveSession} onRestore={restoreSession} />
              )}
              {groupedSessions.yesterday.length > 0 && (
                <ChatGroup title="Yesterday" sessions={groupedSessions.yesterday} location={location} onDelete={deleteSession} onUpdate={updateSession} onArchive={archiveSession} onRestore={restoreSession} />
              )}
              {groupedSessions.previous7Days.length > 0 && (
                <ChatGroup title="Previous 7 Days" sessions={groupedSessions.previous7Days} location={location} onDelete={deleteSession} onUpdate={updateSession} onArchive={archiveSession} onRestore={restoreSession} />
              )}
              {groupedSessions.older.length > 0 && (
                <ChatGroup title="Older" sessions={groupedSessions.older} location={location} onDelete={deleteSession} onUpdate={updateSession} onArchive={archiveSession} onRestore={restoreSession} />
              )}
            </div>
          )}
        </div>
        </TooltipProvider>
      </div>
    </motion.aside>
  )
}

function ChatGroup({
  title,
  sessions,
  location,
  onDelete,
  onUpdate,
  onArchive,
  onRestore,
}: {
  title: string
  sessions: ChatSession[]
  location: ReturnType<typeof useLocation>
  onDelete: (id: string) => Promise<void>
  onUpdate: (id: string, updates: Partial<ChatSession>) => Promise<boolean | void>
  onArchive: (id: string) => Promise<void>
  onRestore: (id: string) => Promise<void>
}) {
  return (
    <div data-chat-group={title}>
      <div className="text-[10px] font-bold text-muted-foreground/90 tracking-widest uppercase mb-1.5 px-2">
        {title}
      </div>
      <div className="space-y-0.5">
        {sessions.map((session) => (
          <ChatItem
            key={session.id}
            session={session}
            location={location}
            onDelete={onDelete}
            onUpdate={onUpdate}
            onArchive={onArchive}
            onRestore={onRestore}
          />
        ))}
      </div>
    </div>
  )
}

function ChatItem({
  session,
  location,
  onDelete,
  onUpdate,
  onArchive,
  onRestore,
}: {
  session: ChatSession
  location: ReturnType<typeof useLocation>
  onDelete: (id: string) => Promise<void>
  onUpdate: (id: string, updates: Partial<ChatSession>) => Promise<boolean | void>
  onArchive: (id: string) => Promise<void>
  onRestore: (id: string) => Promise<void>
}) {
  const navigate = useNavigate()
  const isActive = location.pathname === `/chat/${session.id}`
  const [isHovered, setIsHovered] = useState(false)
  const [isEditing, setIsEditing] = useState(false)
  const [isMenuOpen, setIsMenuOpen] = useState(false)
  const [title, setTitle] = useState(session.title)
  const menuRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    if (!isEditing) {
      setTitle(session.title)
    }
  }, [session.title, isEditing])

  useEffect(() => {
    if (isEditing) {
      inputRef.current?.focus()
      inputRef.current?.select()
    }
  }, [isEditing])

  const triggerTogglePin = () => {
    setIsMenuOpen(false)
    onUpdate(session.id, { pinned: !session.pinned })
  }

  const triggerStartRename = () => {
    setIsMenuOpen(false)
    setIsEditing(true)
  }

  const triggerToggleArchive = () => {
    setIsMenuOpen(false)
    if (session.archived) {
      onRestore(session.id)
    } else {
      onArchive(session.id)
    }
  }

  useEffect(() => {
    if (!isMenuOpen) return

    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        setIsMenuOpen(false)
        return
      }

      if (e.repeat || e.ctrlKey || e.metaKey || e.altKey || isEditing) {
        return
      }

      const target = e.target as HTMLElement | null
      if (
        target &&
        (target.tagName === 'INPUT' ||
          target.tagName === 'TEXTAREA' ||
          target.tagName === 'SELECT' ||
          target.isContentEditable)
      ) {
        return
      }

      const key = e.key.toLowerCase()
      if (key === 'p') {
        e.preventDefault()
        triggerTogglePin()
      } else if (key === 'r') {
        e.preventDefault()
        triggerStartRename()
      } else if (key === 'a') {
        e.preventDefault()
        triggerToggleArchive()
      }
    }

    const handleClickOutside = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setIsMenuOpen(false)
      }
    }

    document.addEventListener('keydown', handleKeyDown)
    document.addEventListener('mousedown', handleClickOutside)
    return () => {
      document.removeEventListener('keydown', handleKeyDown)
      document.removeEventListener('mousedown', handleClickOutside)
    }
  }, [isMenuOpen, isEditing, session.id, session.pinned, session.archived])

  const handleSave = () => {
    setIsEditing(false)
    const trimmed = title.trim()
    if (trimmed && trimmed !== session.title) {
      onUpdate(session.id, { title: trimmed })
    } else {
      setTitle(session.title)
    }
  }

  const handleCancelEdit = () => {
    setIsEditing(false)
    setTitle(session.title)
  }

  const handleDelete = async (e: React.MouseEvent) => {
    e.preventDefault()
    e.stopPropagation()
    setIsMenuOpen(false)
    if (window.confirm('Are you sure you want to permanently delete this chat?')) {
      await onDelete(session.id)
      if (location.pathname === `/chat/${session.id}`) {
        navigate('/chat')
      }
    }
  }

  const handleTogglePin = (e: React.MouseEvent) => {
    e.preventDefault()
    e.stopPropagation()
    triggerTogglePin()
  }

  const handleStartRename = (e: React.MouseEvent) => {
    e.preventDefault()
    e.stopPropagation()
    triggerStartRename()
  }

  const handleToggleArchive = (e: React.MouseEvent) => {
    e.preventDefault()
    e.stopPropagation()
    triggerToggleArchive()
  }

  return (
    <div
      className="relative group"
      data-session-id={session.id}
      onMouseEnter={() => setIsHovered(true)}
      onMouseLeave={() => setIsHovered(false)}
    >
      {isEditing ? (
        <div className="flex items-center gap-2 rounded-md px-2 py-1.5 text-xs bg-muted/60 border border-primary/50">
          <MessageSquare className="h-3.5 w-3.5 shrink-0 text-primary" />
          <input
            ref={inputRef}
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            onBlur={handleSave}
            onKeyDown={(e) => {
              if (e.key === 'Enter') handleSave()
              if (e.key === 'Escape') handleCancelEdit()
            }}
            className="flex-1 bg-transparent outline-none text-foreground text-xs"
            onClick={(e) => e.stopPropagation()}
            aria-label="Rename chat session"
          />
        </div>
      ) : (
        <div
          className={cn(
            'flex items-center justify-between rounded-md px-2 py-1.5 text-xs transition-colors',
            isActive
              ? 'bg-muted/80 text-foreground font-medium'
              : 'text-muted-foreground hover:bg-muted/40 hover:text-foreground'
          )}
        >
          <Link
            to={`/chat/${session.id}`}
            className="flex items-center gap-2 min-w-0 flex-1 truncate pr-1"
          >
            {session.pinned ? (
              <Pin className="h-3.5 w-3.5 shrink-0 text-primary fill-primary/30" />
            ) : (
              <MessageSquare className="h-3.5 w-3.5 shrink-0 opacity-70" />
            )}
            <span className="truncate">{session.title}</span>
          </Link>

          {/* Three-dot overflow menu button */}
          <div className="relative shrink-0" ref={menuRef}>
            <button
              onClick={(e) => {
                e.preventDefault()
                e.stopPropagation()
                setIsMenuOpen((prev) => !prev)
              }}
              className={cn(
                'p-1 rounded hover:bg-muted/80 text-muted-foreground hover:text-foreground transition-colors',
                isMenuOpen || isHovered || isActive
                  ? 'opacity-100'
                  : 'opacity-0 group-hover:opacity-100 focus:opacity-100'
              )}
              title="More options"
              aria-label="Chat actions"
              aria-expanded={isMenuOpen}
            >
              <MoreHorizontal className="h-3.5 w-3.5" />
            </button>

            {/* Overflow Dropdown Menu */}
            {isMenuOpen && (
              <div
                className="absolute right-0 top-full mt-1 w-40 rounded-lg border border-border/80 bg-surface/95 backdrop-blur-md shadow-xl py-1 z-50 text-xs animate-in fade-in zoom-in-95 duration-100"
                role="menu"
                aria-orientation="vertical"
              >
                <button
                  onClick={handleTogglePin}
                  className="w-full flex items-center gap-2 px-2.5 py-1.5 text-left text-muted-foreground hover:text-foreground hover:bg-muted/60 transition-colors"
                  role="menuitem"
                >
                  <Pin className={cn('h-3.5 w-3.5 shrink-0', session.pinned && 'fill-current text-primary')} />
                  <span className="flex-1">{session.pinned ? 'Unpin' : 'Pin'}</span>
                  <kbd aria-hidden="true" className="ml-auto text-[10px] font-mono text-muted-foreground/70">P</kbd>
                </button>

                <button
                  onClick={handleStartRename}
                  className="w-full flex items-center gap-2 px-2.5 py-1.5 text-left text-muted-foreground hover:text-foreground hover:bg-muted/60 transition-colors"
                  role="menuitem"
                >
                  <Pencil className="h-3.5 w-3.5 shrink-0" />
                  <span className="flex-1">Rename</span>
                  <kbd aria-hidden="true" className="ml-auto text-[10px] font-mono text-muted-foreground/70">R</kbd>
                </button>

                <button
                  onClick={handleToggleArchive}
                  className="w-full flex items-center gap-2 px-2.5 py-1.5 text-left text-muted-foreground hover:text-foreground hover:bg-muted/60 transition-colors"
                  role="menuitem"
                >
                  {session.archived ? (
                    <>
                      <ArchiveRestore className="h-3.5 w-3.5 shrink-0" />
                      <span className="flex-1">Restore</span>
                    </>
                  ) : (
                    <>
                      <Archive className="h-3.5 w-3.5 shrink-0" />
                      <span className="flex-1">Archive</span>
                    </>
                  )}
                  <kbd aria-hidden="true" className="ml-auto text-[10px] font-mono text-muted-foreground/70">A</kbd>
                </button>

                <div className="h-px bg-border/50 my-1" />

                <button
                  onClick={handleDelete}
                  className="w-full flex items-center gap-2 px-2.5 py-1.5 text-left text-destructive hover:bg-destructive/10 transition-colors"
                  role="menuitem"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  <span>Delete</span>
                </button>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
