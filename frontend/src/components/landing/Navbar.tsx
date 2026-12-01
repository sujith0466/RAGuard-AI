import { useState, useEffect, useCallback } from 'react'
import { useNavigate, useLocation } from 'react-router-dom'
import { motion, AnimatePresence } from 'framer-motion'
import { Menu, X, LogOut } from 'lucide-react'
import { cn } from '@/utils/cn'
import { Button } from '@/components/common/Button'
import { MagneticButton } from '@/components/motion/MagneticButton'
import { useAuthStore } from '@/stores/authStore'
import { UserMenu } from '@/components/navigation/UserMenu'
import { storage, STORAGE_KEYS } from '@/utils/storage'
import { getLayeredAnchorTop } from '@/pages/landing/components/LayeredSection'

const NAVBAR_OFFSET = 80
const NAV_SECTION_IDS = ['platform', 'features', 'security', 'architecture'] as const
const POST_ARCHITECTURE_ID = 'enterprise-teams'

export function Navbar() {
  const [scrolled, setScrolled] = useState(false)
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false)
  const [hoveredLink, setHoveredLink] = useState<string | null>(null)
  const [activeSection, setActiveSection] = useState<string>('')
  const [hasSessionHint] = useState(() => storage.get<boolean>(STORAGE_KEYS.SESSION_HINT, false))

  const status = useAuthStore((s) => s.status)
  const isAuthenticated = status === 'AUTHENTICATED'
  const isResolvingAuth = status === 'LOADING'
  const logout = useAuthStore((s) => s.clearAuth)

  const navigate = useNavigate()
  const location = useLocation()

  const resolveActiveSection = useCallback((): string => {
    if (location.pathname !== '/') return ''

    const scrollPos = window.scrollY + NAVBAR_OFFSET + 48
    const postArchEl = document.getElementById(POST_ARCHITECTURE_ID)
    if (postArchEl && scrollPos >= getLayeredAnchorTop(postArchEl)) {
      return ''
    }

    for (const section of [...NAV_SECTION_IDS].reverse()) {
      const el = document.getElementById(section)
      if (el && scrollPos >= getLayeredAnchorTop(el)) {
        return section
      }
    }

    return ''
  }, [location.pathname])

  useEffect(() => {
    let rafId = 0

    const updateNavState = () => {
      rafId = 0
      const nextScrolled = window.scrollY > 70
      setScrolled((prev) => (prev === nextScrolled ? prev : nextScrolled))

      const nextActive = resolveActiveSection()
      setActiveSection((prev) => (prev === nextActive ? prev : nextActive))
    }

    const onScrollOrResize = () => {
      if (rafId) return
      rafId = window.requestAnimationFrame(updateNavState)
    }

    updateNavState()
    window.addEventListener('scroll', onScrollOrResize, { passive: true })
    window.addEventListener('resize', onScrollOrResize, { passive: true })

    return () => {
      if (rafId) window.cancelAnimationFrame(rafId)
      window.removeEventListener('scroll', onScrollOrResize)
      window.removeEventListener('resize', onScrollOrResize)
    }
  }, [resolveActiveSection])

  const handleLaunch = () => {
    if (isAuthenticated) {
      navigate('/dashboard')
    } else {
      navigate('/auth/login')
    }
  }

  const handleScrollTo = (e: React.MouseEvent<HTMLAnchorElement>, id: string) => {
    e.preventDefault()
    setMobileMenuOpen(false)
    if (location.pathname !== '/') {
      navigate(id ? `/#${id}` : '/')
      return
    }

    if (id === '') {
      if (window.location.hash) {
        window.history.pushState(null, '', '/')
      }
      setActiveSection('')
      window.scrollTo({ top: 0, behavior: 'smooth' })
      return
    }

    const el = document.getElementById(id)
    if (el) {
      if (window.location.hash !== `#${id}`) {
        window.history.pushState(null, '', `#${id}`)
      }
      const targetTop = Math.max(0, getLayeredAnchorTop(el) - NAVBAR_OFFSET)
      setActiveSection(id)
      window.scrollTo({ top: targetTop, behavior: 'smooth' })
    }
  }

  const navLinks = [
    { label: 'Platform', href: 'platform' },
    { label: 'Features', href: 'features' },
    { label: 'Security', href: 'security' },
    { label: 'Architecture', href: 'architecture' },
  ]

  return (
    <header
      className={cn(
        "fixed top-0 inset-x-0 z-50 transition-all duration-500",
        scrolled
          ? "bg-background/80 backdrop-blur-xl border-b border-white/10 shadow-[0_4px_40px_rgba(0,0,0,0.15)] py-3"
          : "bg-transparent py-6 border-b border-transparent"
      )}
    >
      <div className="container mx-auto px-4 md:px-8 max-w-7xl flex items-center justify-between">
        {/* Logo */}
        <a
          href="#"
          onClick={(e) => handleScrollTo(e, '')}
          className="flex items-center space-x-2.5 group outline-none focus-visible:ring-2 focus-visible:ring-primary rounded-md p-1"
          aria-label="Veritas RAG Home"
        >
          <div className="relative w-8 h-8 shrink-0 flex items-center justify-center group-hover:scale-105 transition-transform duration-200">
            <img
              src="/veritas-rag-icon-light.png"
              alt="Veritas RAG"
              width={32}
              height={32}
              className="w-8 h-8 object-contain dark:hidden"
              decoding="async"
            />
            <img
              src="/veritas-rag-icon-dark.png"
              alt="Veritas RAG"
              width={32}
              height={32}
              className="w-8 h-8 object-contain hidden dark:block"
              decoding="async"
            />
          </div>
          <span className="font-bold text-xl tracking-tight text-foreground group-hover:text-primary transition-colors">
            Veritas <span className="font-light text-muted-foreground">RAG</span>
          </span>
        </a>

        {/* Desktop Nav */}
        <nav
          className="hidden md:flex items-center space-x-1 bg-surface/50 border border-border/40 px-2 py-1.5 rounded-full backdrop-blur-md"
          onMouseLeave={() => setHoveredLink(null)}
        >
          {navLinks.map((link) => {
            const isActive = activeSection === link.href
            return (
              <a
                key={link.label}
                href={`#${link.href}`}
                onClick={(e) => handleScrollTo(e, link.href)}
                onMouseEnter={() => setHoveredLink(link.label)}
                aria-current={isActive ? 'location' : undefined}
                className={cn(
                  "relative px-4 py-2 text-sm font-medium transition-colors outline-none focus-visible:ring-2 focus-visible:ring-primary rounded-full",
                  isActive ? "text-foreground" : "text-muted-foreground hover:text-foreground"
                )}
              >
                <span className="relative z-10">{link.label}</span>
                {hoveredLink === link.label && (
                  <motion.div
                    layoutId="navbar-hover"
                    className="absolute inset-0 bg-surface-elevated shadow-sm border border-border/50 rounded-full -z-0"
                    initial={{ opacity: 0 }}
                    animate={{ opacity: 1 }}
                    exit={{ opacity: 0 }}
                    transition={{ type: "spring", stiffness: 400, damping: 30 }}
                  />
                )}
                {isActive && hoveredLink !== link.label && (
                  <motion.div
                    layoutId="navbar-active"
                    className="absolute inset-0 bg-surface-elevated/50 shadow-sm border border-border/30 rounded-full -z-0"
                    transition={{ type: "spring", stiffness: 400, damping: 30 }}
                  />
                )}
              </a>
            )
          })}
        </nav>

        {/* Actions */}
        <div className="hidden md:flex items-center space-x-4">
          {isResolvingAuth ? (
            hasSessionHint ? (
              <div className="h-9 w-9 rounded-full bg-surface-elevated/50 animate-pulse border border-border/40" />
            ) : (
              <div className="h-10 w-36 rounded-full bg-surface-elevated/50 animate-pulse border border-border/40" />
            )
          ) : !isAuthenticated ? (
            <MagneticButton variant="primary" onClick={handleLaunch} className="text-sm font-semibold h-10 px-6 rounded-full shadow-[0_0_20px_hsl(var(--primary)/0.3)]">
              Launch Workspace
            </MagneticButton>
          ) : (
            <UserMenu />
          )}
        </div>

        {/* Mobile Toggle */}
        <div className="md:hidden flex items-center space-x-4">
          <button
            onClick={() => setMobileMenuOpen(!mobileMenuOpen)}
            className="p-2 text-foreground outline-none focus-visible:ring-2 focus-visible:ring-primary rounded-md"
            aria-label="Toggle menu"
          >
            {mobileMenuOpen ? <X className="w-6 h-6" /> : <Menu className="w-6 h-6" />}
          </button>
        </div>
      </div>

      {/* Mobile Menu */}
      <AnimatePresence>
        {mobileMenuOpen && (
          <motion.div
            initial={{ opacity: 0, height: 0 }}
            animate={{ opacity: 1, height: 'auto' }}
            exit={{ opacity: 0, height: 0 }}
            className="md:hidden bg-background/95 backdrop-blur-xl border-b border-border/40 overflow-hidden"
          >
            <div className="px-4 py-6 flex flex-col space-y-4">
              {navLinks.map((link, i) => (
                <motion.a
                  key={link.label}
                  href={`#${link.href}`}
                  onClick={(e) => handleScrollTo(e, link.href)}
                  aria-current={activeSection === link.href ? 'location' : undefined}
                  initial={{ opacity: 0, x: -10 }}
                  animate={{ opacity: 1, x: 0 }}
                  transition={{ delay: i * 0.05 }}
                  className={cn(
                    "text-lg font-medium",
                    activeSection === link.href ? "text-primary" : "text-muted-foreground hover:text-foreground"
                  )}
                >
                  {link.label}
                </motion.a>
              ))}
              <div className="h-px bg-border/50 my-2" />

              {isAuthenticated ? (
                <Button variant="ghost" onClick={() => { setMobileMenuOpen(false); logout(); }} className="justify-start text-danger hover:text-danger hover:bg-danger/10">
                  <LogOut className="w-4 h-4 mr-2" />
                  Log out
                </Button>
              ) : (
                <Button onClick={() => { setMobileMenuOpen(false); handleLaunch(); }} className="justify-start bg-primary text-primary-foreground">
                  Launch Workspace
                </Button>
              )}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </header>
  )
}
