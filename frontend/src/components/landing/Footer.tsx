import { useEffect, useRef } from 'react'
import { ArrowUp, Shield } from 'lucide-react'
import { Link } from 'react-router-dom'
import { motion, useReducedMotion } from 'framer-motion'
import { FadeUp } from '@/components/motion/FadeUp'
import { Stagger } from '@/components/motion/Stagger'

export function Footer() {
  const shouldReduceMotion = useReducedMotion()
  const cleanupRef = useRef<(() => void) | null>(null)

  useEffect(() => {
    return () => {
      cleanupRef.current?.()
    }
  }, [])

  const handleBackToTop = () => {
    cleanupRef.current?.()

    if (window.location.hash) {
      window.history.pushState(null, '', `${window.location.pathname}${window.location.search}`)
    }

    const heroEl = document.querySelector('[data-layered-section="hero"]') as HTMLElement | null
    const stackEl = heroEl?.parentElement
    const heroTop = stackEl
      ? Math.max(0, Math.round(stackEl.getBoundingClientRect().top + window.scrollY))
      : 0

    if (shouldReduceMotion) {
      window.scrollTo({ top: heroTop, left: 0, behavior: 'auto' })
      return
    }

    window.scrollTo({
      top: heroTop,
      left: 0,
      behavior: 'smooth',
    })

    // One-shot, user-input-cancellable verification in case sticky unpinning or
    // browser scroll-anchoring stalls smooth scroll before reaching the Hero start.
    let fallbackTimer: ReturnType<typeof setTimeout> | undefined
    const cleanup = () => {
      if (fallbackTimer !== undefined) {
        clearTimeout(fallbackTimer)
        fallbackTimer = undefined
      }
      window.removeEventListener('scrollend', onScrollEnd)
      window.removeEventListener('wheel', cleanup)
      window.removeEventListener('touchstart', cleanup)
      window.removeEventListener('pointerdown', cleanup)
      window.removeEventListener('keydown', cleanup)
      cleanupRef.current = null
    }

    const onScrollEnd = () => {
      if (Math.abs(window.scrollY - heroTop) > 4) {
        window.scrollTo({ top: heroTop, left: 0, behavior: 'auto' })
      }
      cleanup()
    }

    cleanupRef.current = cleanup
    window.addEventListener('scrollend', onScrollEnd, { once: true })
    window.addEventListener('wheel', cleanup, { passive: true, once: true })
    window.addEventListener('touchstart', cleanup, { passive: true, once: true })
    window.addEventListener('pointerdown', cleanup, { passive: true, once: true })
    window.addEventListener('keydown', cleanup, { passive: true, once: true })
    fallbackTimer = setTimeout(onScrollEnd, 1600)
  }
  const footerSections = [
    {
      title: 'Platform',
      links: [
        { label: 'Knowledge Intelligence', href: '/platform/knowledge-intelligence' },
        { label: 'Hybrid Retrieval', href: '/platform/hybrid-retrieval' },
        { label: 'Reliability Engine', href: '/platform/reliability-engine' },
        { label: 'Enterprise Security', href: '/platform/security' },
      ]
    },
    {
      title: 'Solutions',
      links: [
        { label: 'Financial Services', href: '/solutions/financial-services' },
        { label: 'Healthcare', href: '/solutions/healthcare' },
        { label: 'Legal Tech', href: '/solutions/legal-tech' },
        { label: 'Customer Support', href: '/solutions/customer-support' },
      ]
    },
    {
      title: 'Resources',
      links: [
        { label: 'Documentation', href: '/resources/documentation' },
        { label: 'API Reference', href: '/resources/api-reference' },
        { label: 'Blog', href: '/resources/blog' },
        { label: 'Case Studies', href: '/resources/case-studies' },
      ]
    },
    {
      title: 'Company',
      links: [
        { label: 'About Us', href: '/about' },
        { label: 'Careers', href: '/careers' },
        { label: 'Contact', href: '/contact' },
        { label: 'Privacy Policy', href: '/privacy' },
      ]
    }
  ]

  return (
    <footer className="bg-background pt-10 pb-8">
      <div className="container mx-auto px-4 md:px-8 max-w-7xl">
        <Stagger className="grid grid-cols-2 md:grid-cols-4 lg:grid-cols-5 gap-8 lg:gap-12 mb-8" staggerDelay={0.1}>
          {/* Brand Column */}
          <FadeUp className="col-span-2 lg:col-span-1 flex flex-col items-start" yOffset={20}>
            <Link to="/" className="flex items-center space-x-2.5 outline-none focus-visible:ring-2 focus-visible:ring-primary rounded-md mb-6">
              <div className="w-8 h-8 rounded-lg bg-primary/10 text-primary flex items-center justify-center">
                <Shield className="w-5 h-5" />
              </div>
              <span className="font-semibold text-lg tracking-tight text-foreground">Veritas RAG</span>
            </Link>
            <p className="text-sm text-muted-foreground leading-relaxed mb-6">
              Enterprise Knowledge Reliability Platform. Build trustworthy AI applications with secure retrieval and hallucination-resistant generation.
            </p>
          </FadeUp>

          {/* Link Columns */}
          {footerSections.map((section) => (
            <FadeUp key={section.title} className="flex flex-col space-y-4" yOffset={20}>
              <h4 className="font-medium text-foreground tracking-tight">{section.title}</h4>
              <ul className="flex flex-col space-y-3">
                {section.links.map((link) => (
                  <li key={link.label}>
                    <Link
                      to={link.href}
                      className="text-sm text-muted-foreground hover:text-primary transition-colors outline-none focus-visible:ring-2 focus-visible:ring-primary rounded-sm"
                    >
                      {link.label}
                    </Link>
                  </li>
                ))}
              </ul>
            </FadeUp>
          ))}
        </Stagger>

        {/* Bottom Bar */}
        <FadeUp delay={0.3} yOffset={10}>
          <div className="flex flex-col md:flex-row items-center justify-between pt-6 border-t border-border/40 gap-4">
            <p className="text-sm text-muted-foreground">
              © {new Date().getFullYear()} Veritas RAG, Inc. All rights reserved.
            </p>
            <div className="flex items-center gap-6">
              <Link to="/terms" className="text-sm text-muted-foreground hover:text-foreground transition-colors">Terms</Link>
              <Link to="/privacy" className="text-sm text-muted-foreground hover:text-foreground transition-colors">Privacy</Link>
              <Link to="/security" className="text-sm text-muted-foreground hover:text-foreground transition-colors">Security</Link>
              <motion.button
                type="button"
                onClick={handleBackToTop}
                aria-label="Back to top"
                title="Back to top"
                initial={shouldReduceMotion ? false : { opacity: 0, scale: 0.9 }}
                whileInView={{ opacity: 1, scale: 1 }}
                viewport={{ once: true }}
                transition={{ duration: shouldReduceMotion ? 0 : 0.35, ease: 'easeOut' }}
                whileHover={shouldReduceMotion ? undefined : { y: -2 }}
                whileTap={shouldReduceMotion ? undefined : { scale: 0.95 }}
                className="group ml-3 inline-flex h-11 w-11 items-center justify-center rounded-full border border-border/60 bg-surface/80 text-muted-foreground transition-colors duration-200 hover:border-primary/50 hover:bg-primary/10 hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
              >
                <ArrowUp className="h-[18px] w-[18px] transition-transform duration-200 group-hover:-translate-y-0.5" />
              </motion.button>
            </div>
          </div>
        </FadeUp>
      </div>
    </footer>
  )
}
