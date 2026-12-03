import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, act, fireEvent } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { HeroSection } from '@/pages/landing/sections/HeroSection'
import { SecurityCompliance } from '@/pages/landing/sections/SecurityCompliance'
import { WhyRaguard } from '@/pages/landing/sections/WhyRaguard'
import { UseCases } from '@/pages/landing/sections/UseCases'
import { LandingPage } from '@/pages/landing/LandingPage'
import { LayeredSection } from '@/pages/landing/components/LayeredSection'

function mockViewport(isDesktop: boolean, innerHeight = 900, prefersReducedMotion = false) {
  Object.defineProperty(window, 'innerHeight', {
    writable: true,
    configurable: true,
    value: innerHeight,
  })
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: query.includes('min-width: 768px')
      ? isDesktop
      : query.includes('prefers-reduced-motion: reduce')
        ? prefersReducedMotion
        : false,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }))
}

// Mock intersection observer for framer-motion whileInView
beforeEach(() => {
  window.IntersectionObserver = vi.fn().mockImplementation(() => ({
    observe: () => null,
    unobserve: () => null,
    disconnect: () => null,
  }))
})

describe('Landing Page Entrance & Scroll Animation Integration', () => {
  beforeEach(() => {
    sessionStorage.clear()
    delete (window as any).__VERITAS_BOOTSTRAPPED__
    vi.clearAllMocks()
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('HeroSection initializes in cold-start waiting mode and activates on bootstrap completion', async () => {
    await act(async () => {
      render(
        <MemoryRouter>
          <HeroSection />
        </MemoryRouter>
      )
    })

    // Content is rendered without the two removed hero CTA buttons
    expect(screen.getByText('Trusted AI Infrastructure for Enterprise RAG')).toBeInTheDocument()
    expect(screen.queryByText('Launch Workspace')).not.toBeInTheDocument()
    expect(screen.queryByText('Request Enterprise Demo')).not.toBeInTheDocument()

    // Dispatch the custom bootstrap completion event
    await act(async () => {
      window.dispatchEvent(new CustomEvent('veritas:bootstrap-complete'))
    })

    expect(screen.getByText('10k+')).toBeInTheDocument()
    expect(screen.queryByText('Launch Workspace')).not.toBeInTheDocument()
    expect(screen.queryByText('Request Enterprise Demo')).not.toBeInTheDocument()
  })

  it('HeroSection activates immediately on warm visit if session is already bootstrapped', async () => {
    sessionStorage.setItem('raguard_bootstrapped', 'true')

    await act(async () => {
      render(
        <MemoryRouter>
          <HeroSection />
        </MemoryRouter>
      )
    })

    expect(screen.getByText('Trusted AI Infrastructure for Enterprise RAG')).toBeInTheDocument()
    expect(screen.getByText('10k+')).toBeInTheDocument()
    expect(screen.queryByText('Launch Workspace')).not.toBeInTheDocument()
    expect(screen.queryByText('Request Enterprise Demo')).not.toBeInTheDocument()
  })

  it('HeroSection safety fallback timer activates hero if event is not dispatched', async () => {
    await act(async () => {
      render(
        <MemoryRouter>
          <HeroSection />
        </MemoryRouter>
      )
    })

    // Advance past safety fallback (6500ms)
    await act(async () => {
      vi.advanceTimersByTime(7000)
    })

    expect(screen.getByText('10k+')).toBeInTheDocument()
    expect(screen.queryByText('Launch Workspace')).not.toBeInTheDocument()
    expect(screen.queryByText('Request Enterprise Demo')).not.toBeInTheDocument()
  })

  it('SecurityCompliance renders standardized heading and all 7 security badges in Stagger', async () => {
    await act(async () => {
      render(<SecurityCompliance />)
    })

    expect(screen.getByText('Security First. Always.')).toBeInTheDocument()
    expect(screen.getByText('View Security Brief')).toBeInTheDocument()

    const badges = [
      'Granular RBAC',
      'End-to-End Encryption',
      'Comprehensive Audit Logs',
      'Strict Tenant Isolation',
      'Secure Hybrid Retrieval',
      '100% Explainability',
      'Enterprise Governance',
    ]

    badges.forEach((badge) => {
      expect(screen.getByText(badge)).toBeInTheDocument()
    })
  })

  it('WhyRaguard renders section heading and comparison columns', async () => {
    await act(async () => {
      render(<WhyRaguard />)
    })

    expect(screen.getByText('Why Veritas RAG?')).toBeInTheDocument()
    expect(screen.getByText('Traditional RAG')).toBeInTheDocument()
    expect(screen.getByText('Basic Retrieval')).toBeInTheDocument()
    expect(screen.getByText('Hybrid Retrieval')).toBeInTheDocument()
  })

  it('UseCases renders section heading and all 4 personas in grid', async () => {
    await act(async () => {
      render(<UseCases />)
    })

    expect(screen.getByText('Built for Enterprise AI Teams.')).toBeInTheDocument()
    expect(screen.getByText('AI Engineers')).toBeInTheDocument()
    expect(screen.getByText('Platform Teams')).toBeInTheDocument()
    expect(screen.getByText('Enterprise Architects')).toBeInTheDocument()
    expect(screen.getByText('Security Teams')).toBeInTheDocument()
  })

  it('LandingPage renders without throwing and mounts all sections', async () => {
    sessionStorage.setItem('raguard_bootstrapped', 'true')
    mockViewport(true)

    const { container } = await act(async () =>
      render(
        <MemoryRouter>
          <LandingPage />
        </MemoryRouter>
      )
    )

    expect(screen.getByText('Why Veritas RAG?')).toBeInTheDocument()
    expect(screen.getByText('Security First. Always.')).toBeInTheDocument()
    expect(screen.getByText('Built for Enterprise AI Teams.')).toBeInTheDocument()
    expect(screen.getByLabelText('Frequently Asked Questions')).toBeInTheDocument()
    expect(screen.getByText(/Ready to Build AI You Can/i)).toBeInTheDocument()
    expect(screen.queryByText('Launch Workspace')).not.toBeInTheDocument()
    expect(screen.queryByText('Request Enterprise Demo')).not.toBeInTheDocument()

    const expectedOrder = [
      'hero',
      'platform-showcase',
      'why-raguard',
      'features-security',
      'architecture-overview',
      'use-cases',
      'faq',
      'final-cta-footer',
    ]

    const layeredNodes = Array.from(container.querySelectorAll('[data-layered-section]'))
    expect(layeredNodes.map((el) => el.getAttribute('data-layered-section'))).toEqual(expectedOrder)

    layeredNodes.forEach((node, idx) => {
      const htmlNode = node as HTMLElement
      expect(htmlNode.getAttribute('data-layer-index')).toBe(String(idx))
      expect(htmlNode.getAttribute('data-layer-mode')).toBe('sticky')
      expect(htmlNode.style.position).toBe('sticky')
      expect(htmlNode.style.zIndex).toBe(String(idx + 1))
      if (idx > 0) {
        expect(htmlNode.className).not.toContain('bg-transparent')
      }
    })

    // Index 1: PlatformMetrics + ProductShowcase combined
    const platformLayer = layeredNodes[1] as HTMLElement
    expect(platformLayer.id).toBe('platform')
    expect(platformLayer.textContent).toContain('Hallucination Reduction')
    expect(platformLayer.textContent).toContain('Designed for Enterprise Scale.')

    // Index 3: CoreFeatures + SecurityCompliance combined
    const featuresSecurityLayer = layeredNodes[3] as HTMLElement
    expect(featuresSecurityLayer.textContent).toContain('The Complete RAG Infrastructure.')
    expect(featuresSecurityLayer.textContent).toContain('Security First. Always.')

    // Index 6: FAQ uses bg-background matching UseCases
    const faqLayer = layeredNodes[6] as HTMLElement
    expect(faqLayer.className).toContain('bg-background')

    // Index 7: FinalCTA + Footer combined with exactly one Footer
    const finalLayer = layeredNodes[7] as HTMLElement
    expect(finalLayer.textContent).toContain('Ready to Build AI You Can')
    expect(finalLayer.textContent).not.toContain('Launch Workspace')
    expect(finalLayer.querySelectorAll('footer')).toHaveLength(1)
    expect(container.querySelectorAll('footer')).toHaveLength(1)
  })

  it('LayeredSection computes negative stickyTop for tall sections and updates bidirectionally on scroll', async () => {
    mockViewport(true, 800)

    const { container } = await act(async () =>
      render(
        <LayeredSection index={2} sectionId="tall-section" surface="background">
          <div>Tall Section Content</div>
        </LayeredSection>
      )
    )

    const layer = container.querySelector('[data-layered-section="tall-section"]') as HTMLElement
    expect(layer).toBeTruthy()
    expect(layer.style.position).toBe('sticky')
    expect(layer.style.top).toBe('0px')

    // Simulate a tall section (1300px) in an 800px viewport and trigger resize
    Object.defineProperty(layer, 'offsetHeight', { configurable: true, value: 1300 })
    await act(async () => {
      fireEvent(window, new Event('resize'))
    })

    // Pins at 800 - 1300 = -500px so bottom content scrolls into view before next layer covers it
    expect(layer.style.top).toBe('-500px')

    // Simulate scrolling down then reversing scroll up without losing content or mode
    await act(async () => {
      Object.defineProperty(window, 'scrollY', { configurable: true, value: 600 })
      fireEvent.scroll(window)
      Object.defineProperty(window, 'scrollY', { configurable: true, value: 0 })
      fireEvent.scroll(window)
    })

    expect(layer.getAttribute('data-layer-mode')).toBe('sticky')
    expect(screen.getByText('Tall Section Content')).toBeInTheDocument()
  })

  it('LayeredSection falls back to normal document flow on mobile viewports (<768px)', async () => {
    mockViewport(false, 800)

    const { container } = await act(async () =>
      render(
        <LayeredSection index={1} sectionId="mobile-section" surface="surface">
          <div>Mobile Content</div>
        </LayeredSection>
      )
    )

    const layer = container.querySelector('[data-layered-section="mobile-section"]') as HTMLElement
    expect(layer.getAttribute('data-layer-mode')).toBe('flow')
    expect(layer.style.position).toBe('relative')
    expect(screen.getByText('Mobile Content')).toBeInTheDocument()
  })

  it('LayeredSection falls back to normal document flow when prefers-reduced-motion is enabled', async () => {
    mockViewport(true, 800, true)

    const { container } = await act(async () =>
      render(
        <LayeredSection index={3} sectionId="reduced-motion-section" surface="background">
          <div>Reduced Motion Content</div>
        </LayeredSection>
      )
    )

    const layer = container.querySelector('[data-layered-section="reduced-motion-section"]') as HTMLElement
    expect(layer.getAttribute('data-layer-mode')).toBe('flow')
    expect(layer.style.position).toBe('relative')
    expect(screen.getByText('Reduced Motion Content')).toBeInTheDocument()
  })
})
