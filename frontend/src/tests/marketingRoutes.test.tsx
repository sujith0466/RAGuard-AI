import { describe, it, expect, vi, beforeAll, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { Navbar } from '@/components/landing/Navbar'
import { Footer } from '@/components/landing/Footer'
import { LandingLayout } from '@/components/layouts/LandingLayout'
import { LandingPage } from '@/pages/landing/LandingPage'

beforeAll(() => {
  global.IntersectionObserver = class IntersectionObserver {
    readonly root: Element | Document | null = null
    readonly rootMargin: string = ''
    readonly thresholds: ReadonlyArray<number> = []
    observe = vi.fn()
    unobserve = vi.fn()
    disconnect = vi.fn()
    takeRecords = vi.fn().mockReturnValue([])
  } as any
})

// Mock stores
vi.mock('@/stores/authStore', () => ({
  useAuthStore: (selector: any) =>
    selector({
      status: 'ANONYMOUS',
      clearAuth: vi.fn(),
    }),
}))

describe('Marketing Navigation & Shell Verification', () => {
  describe('Navbar Header', () => {
    it('renders Launch Workspace CTA and DOES NOT render redundant Sign In', () => {
      render(
        <MemoryRouter>
          <Navbar />
        </MemoryRouter>
      )

      // 1. Confirm "Launch Workspace" is present
      const launchButtons = screen.getAllByRole('button', { name: /Launch Workspace/i })
      expect(launchButtons.length).toBeGreaterThan(0)

      // 2. Confirm "Sign In" is completely removed
      const signInBtn = screen.queryByRole('button', { name: /Sign In/i })
      expect(signInBtn).toBeNull()

      // 3. Confirm navigation links
      expect(screen.getByRole('link', { name: 'Platform' })).toBeInTheDocument()
      expect(screen.getByRole('link', { name: 'Features' })).toBeInTheDocument()
      expect(screen.getByRole('link', { name: 'Security' })).toBeInTheDocument()
      expect(screen.getByRole('link', { name: 'Architecture' })).toBeInTheDocument()
    })

    it('renders navigation links in exact order: Platform -> Features -> Security -> Architecture', () => {
      render(
        <MemoryRouter>
          <Navbar />
        </MemoryRouter>
      )

      const links = screen.getAllByRole('link').filter(l =>
        ['Platform', 'Features', 'Security', 'Architecture'].includes(l.textContent || '')
      )
      const labels = links.map(l => l.textContent)
      expect(labels.slice(0, 4)).toEqual(['Platform', 'Features', 'Security', 'Architecture'])
    })
  })

  describe('Navbar Layered Scroll & Active Section Detection', () => {
    const mockSectionRects = () => {
      const heights: Record<string, number> = {
        hero: 800,
        'platform-showcase': 900,
        'why-raguard': 700,
        'features-security': 1100,
        'architecture-overview': 1200,
        'use-cases': 900,
        faq: 800,
        'final-cta-footer': 600,
      }

      const stack = document.querySelector('[data-landing-stack]') as HTMLElement
      expect(stack).toBeTruthy()
      stack.getBoundingClientRect = () => ({ top: -window.scrollY, bottom: 7000, left: 0, right: 1200, width: 1200, height: 7000, x: 0, y: -window.scrollY, toJSON: () => {} })

      let runningTop = 0
      Array.from(stack.children).forEach((child) => {
        const el = child as HTMLElement
        const key = el.getAttribute('data-layered-section') || ''
        const h = heights[key] ?? 800
        Object.defineProperty(el, 'offsetHeight', { configurable: true, value: h })
        const layerTop = runningTop
        // Simulate sticky clamping at top: 0 once scrolled past
        el.getBoundingClientRect = () => ({
          top: Math.max(0, layerTop - window.scrollY),
          bottom: Math.max(0, layerTop - window.scrollY) + h,
          left: 0,
          right: 1200,
          width: 1200,
          height: h,
          x: 0,
          y: Math.max(0, layerTop - window.scrollY),
          toJSON: () => {},
        })
        runningTop += h
      })

      // Internal anchors inside their respective LayeredSections
      const bindAnchorToLayer = (anchorId: string, layerKey: string, offset = 0) => {
        const anchorEl = document.getElementById(anchorId)
        const layerEl = document.querySelector(`[data-layered-section="${layerKey}"]`) as HTMLElement
        if (anchorEl && layerEl) {
          anchorEl.getBoundingClientRect = () => ({
            top: layerEl.getBoundingClientRect().top + offset,
            bottom: layerEl.getBoundingClientRect().top + offset + 400,
            left: 0,
            right: 1200,
            width: 1200,
            height: 400,
            x: 0,
            y: layerEl.getBoundingClientRect().top + offset,
            toJSON: () => {},
          })
        }
      }

      bindAnchorToLayer('features', 'features-security', 0)
      bindAnchorToLayer('security', 'features-security', 500)
      bindAnchorToLayer('architecture', 'architecture-overview', 0)
      bindAnchorToLayer('enterprise-teams', 'use-cases', 0)
    }

    beforeEach(() => {
      sessionStorage.setItem('raguard_bootstrapped', 'true')
      window.matchMedia = vi.fn().mockImplementation((query: string) => ({
        matches: query.includes('min-width: 768px'),
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      }))
      window.scrollTo = vi.fn()
      window.requestAnimationFrame = ((cb: FrameRequestCallback) =>
        window.setTimeout(() => cb(0), 0)) as any
      window.cancelAnimationFrame = ((id: number) => window.clearTimeout(id)) as any
      Object.defineProperty(window, 'scrollY', { configurable: true, writable: true, value: 0 })
    })

    afterEach(() => {
      vi.restoreAllMocks()
    })

    it('updates active link on downward and upward scrolling and clears at Hero and bottom sections', async () => {
      const { container } = await act(async () =>
        render(
          <MemoryRouter initialEntries={['/']}>
            <Routes>
              <Route path="/" element={<LandingLayout />}>
                <Route index element={<LandingPage />} />
              </Route>
            </Routes>
          </MemoryRouter>
        )
      )

      mockSectionRects()

      const header = container.querySelector('header') as HTMLElement
      const main = container.querySelector('main') as HTMLElement
      expect(header.className).toContain('z-50')
      expect(main.className).toContain('z-0')
      expect(container.querySelectorAll('footer')).toHaveLength(1)

      const isLinkActive = (label: string) =>
        screen.getAllByRole('link', { name: label })[0].getAttribute('aria-current') === 'location'

      const scrollToY = async (y: number) => {
        Object.defineProperty(window, 'scrollY', { configurable: true, value: y })
        await act(async () => {
          fireEvent.scroll(window)
          await new Promise((resolve) => setTimeout(resolve, 10))
        })
      }

      // Hero (top = 0): nothing active
      await scrollToY(0)
      expect(isLinkActive('Architecture')).toBe(false)
      expect(isLinkActive('Platform')).toBe(false)

      // Scroll down to Platform (flowTop = 800)
      await scrollToY(750)
      expect(isLinkActive('Platform')).toBe(true)
      expect(isLinkActive('Architecture')).toBe(false)

      // Scroll down to Features (flowTop = 2400)
      await scrollToY(2350)
      expect(isLinkActive('Features')).toBe(true)

      // Scroll down to Security (flowTop = 2900)
      await scrollToY(2850)
      expect(isLinkActive('Security')).toBe(true)

      // Scroll down to Architecture (flowTop = 3500)
      await scrollToY(3450)
      expect(isLinkActive('Architecture')).toBe(true)

      // Scroll down to UseCases / FinalCTA & Footer (flowTop >= 4700): no stale Architecture active
      await scrollToY(4700)
      expect(isLinkActive('Architecture')).toBe(false)

      // Reverse scroll upward: Architecture -> Security -> Features -> Platform -> Hero
      await scrollToY(3450)
      expect(isLinkActive('Architecture')).toBe(true)
      await scrollToY(2850)
      expect(isLinkActive('Security')).toBe(true)
      await scrollToY(750)
      expect(isLinkActive('Platform')).toBe(true)
      await scrollToY(0)
      expect(isLinkActive('Platform')).toBe(false)
    })

    it('scrolls to exact document-flow anchor offsets minus 80px Navbar height even when sticky', async () => {
      await act(async () =>
        render(
          <MemoryRouter initialEntries={['/']}>
            <Routes>
              <Route path="/" element={<LandingLayout />}>
                <Route index element={<LandingPage />} />
              </Route>
            </Routes>
          </MemoryRouter>
        )
      )

      mockSectionRects()
      // Pretend user is scrolled down to Architecture (Platform is sticky at top: 0)
      Object.defineProperty(window, 'scrollY', { configurable: true, value: 3600 })

      await act(async () => {
        fireEvent.click(screen.getAllByRole('link', { name: 'Platform' })[0])
      })
      expect(window.scrollTo).toHaveBeenCalledWith({ top: 720, behavior: 'smooth' })

      await act(async () => {
        fireEvent.click(screen.getAllByRole('link', { name: 'Security' })[0])
      })
      // Security flowTop = 2900 -> 2900 - 80 = 2820
      expect(window.scrollTo).toHaveBeenCalledWith({ top: 2820, behavior: 'smooth' })

      // Mobile menu toggle + link click closes mobile drawer
      const toggleBtn = screen.getByRole('button', { name: /Toggle menu/i })
      await act(async () => {
        fireEvent.click(toggleBtn)
      })
      const archLinks = screen.getAllByRole('link', { name: 'Architecture' })
      expect(archLinks.length).toBeGreaterThan(1)
      await act(async () => {
        fireEvent.click(archLinks[1])
      })
      // Architecture flowTop = 3500 -> 3500 - 80 = 3420
      expect(window.scrollTo).toHaveBeenCalledWith({ top: 3420, behavior: 'smooth' })
    })

    it('supports direct hash navigation to /#security and preserves Footer on non-landing routes', async () => {
      await act(async () =>
        render(
          <MemoryRouter initialEntries={['/#security']}>
            <Routes>
              <Route path="/" element={<LandingLayout />}>
                <Route index element={<LandingPage />} />
              </Route>
            </Routes>
          </MemoryRouter>
        )
      )
      expect(window.scrollTo).toHaveBeenCalled()

      const { container: subContainer } = await act(async () =>
        render(
          <MemoryRouter initialEntries={['/about']}>
            <Routes>
              <Route path="/" element={<LandingLayout />}>
                <Route path="about" element={<div>About Page</div>} />
              </Route>
            </Routes>
          </MemoryRouter>
        )
      )
      expect(subContainer.querySelectorAll('footer')).toHaveLength(1)
    })
  })

  describe('Footer Links', () => {
    it('contains all 4 enterprise categories and zero dead hash links', () => {
      render(
        <MemoryRouter>
          <Footer />
        </MemoryRouter>
      )

      // Categories
      expect(screen.getByText('Platform')).toBeInTheDocument()
      expect(screen.getByText('Solutions')).toBeInTheDocument()
      expect(screen.getByText('Resources')).toBeInTheDocument()
      expect(screen.getByText('Company')).toBeInTheDocument()

      // Verify key links exist with valid routing paths
      const kiLink = screen.getByRole('link', { name: 'Knowledge Intelligence' })
      expect(kiLink).toHaveAttribute('href', '/platform/knowledge-intelligence')

      const hrLink = screen.getByRole('link', { name: 'Hybrid Retrieval' })
      expect(hrLink).toHaveAttribute('href', '/platform/hybrid-retrieval')

      const reLink = screen.getByRole('link', { name: 'Reliability Engine' })
      expect(reLink).toHaveAttribute('href', '/platform/reliability-engine')

      const secLink = screen.getByRole('link', { name: 'Enterprise Security' })
      expect(secLink).toHaveAttribute('href', '/platform/security')

      const finLink = screen.getByRole('link', { name: 'Financial Services' })
      expect(finLink).toHaveAttribute('href', '/solutions/financial-services')

      const docLink = screen.getByRole('link', { name: 'Documentation' })
      expect(docLink).toHaveAttribute('href', '/resources/documentation')

      const aboutLink = screen.getByRole('link', { name: 'About Us' })
      expect(aboutLink).toHaveAttribute('href', '/about')

      const privacyLink = screen.getByRole('link', { name: 'Privacy Policy' })
      expect(privacyLink).toHaveAttribute('href', '/privacy')

      // Verify bottom bar links
      expect(screen.getByRole('link', { name: 'Terms' })).toHaveAttribute('href', '/terms')
      expect(screen.getByRole('link', { name: 'Privacy' })).toHaveAttribute('href', '/privacy')
      expect(screen.getByRole('link', { name: 'Security' })).toHaveAttribute('href', '/security')

      // Verify NO link in the footer has href="#"
      const allLinks = screen.getAllByRole('link')
      allLinks.forEach((link) => {
        expect(link.getAttribute('href')).not.toBe('#')
      })
    })
  })
})
