import { useEffect, useRef, useState } from 'react'
import { motion, useReducedMotion, useScroll, useTransform } from 'framer-motion'
import { cn } from '@/utils/cn'

export type LayeredSectionSurface = 'transparent' | 'background' | 'surface'

/**
 * Returns the true document-flow top offset (in px) of an element inside a
 * `LayeredSection` stack, unaffected by CSS `position: sticky` pinning.
 */
export function getLayeredAnchorTop(el: HTMLElement): number {
  const layer = el.closest('[data-layered-section]') as HTMLElement | null
  const stack = layer?.parentElement
  if (!layer || !stack) {
    return el.getBoundingClientRect().top + window.scrollY
  }

  const stackTop = stack.getBoundingClientRect().top + window.scrollY
  let precedingHeight = 0
  for (const child of Array.from(stack.children)) {
    if (child === layer) break
    precedingHeight += (child as HTMLElement).offsetHeight || 0
  }

  const layerFlowTop = stackTop + precedingHeight
  const internalOffset =
    el === layer ? 0 : el.getBoundingClientRect().top - layer.getBoundingClientRect().top

  return layerFlowTop + internalOffset
}

interface LayeredSectionProps {
  id?: string
  index: number
  sectionId: string
  surface?: LayeredSectionSurface
  className?: string
  children: React.ReactNode
}

function LayeredEdgeShadow({ targetRef }: { targetRef: React.RefObject<HTMLDivElement | null> }) {
  const { scrollYProgress } = useScroll({
    target: targetRef,
    offset: ['start end', 'start start'],
  })

  const edgeShadowOpacity = useTransform(scrollYProgress, [0, 0.35, 1], [0.25, 0.85, 1])

  return (
    <motion.div
      aria-hidden="true"
      style={{ opacity: edgeShadowOpacity }}
      className="pointer-events-none absolute -top-6 inset-x-0 h-6 bg-gradient-to-t from-black/[0.08] dark:from-black/[0.35] to-transparent"
    />
  )
}

const SURFACE_CLASSES: Record<LayeredSectionSurface, string> = {
  transparent: 'bg-transparent',
  background: 'bg-background',
  surface: 'bg-surface',
}

/**
 * Wraps a landing page section as a sticky stacking layer on desktop viewports.
 *
 * - Hero (index 0) sits at the base of the stack over LandingBackground.
 * - Each subsequent section has a higher z-index and an opaque surface so it
 *   slides upward cleanly over the previous sticky layer on scroll down, and
 *   reverses identically on scroll up.
 * - Sections taller than the viewport pin at `top = viewportHeight - sectionHeight`
 *   so all internal content scrolls into view before the next layer covers it.
 * - Falls back to standard document flow on mobile (<768px) and when
 *   `prefers-reduced-motion` is enabled.
 */
export function LayeredSection({
  id,
  index,
  sectionId,
  surface = 'background',
  className,
  children,
}: LayeredSectionProps) {
  const layerRef = useRef<HTMLDivElement>(null)
  const shouldReduceMotion = useReducedMotion()
  const [prefersReducedMotion, setPrefersReducedMotion] = useState<boolean>(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
      return false
    }
    return window.matchMedia('(prefers-reduced-motion: reduce)').matches
  })
  const [isDesktop, setIsDesktop] = useState<boolean>(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
      return false
    }
    return window.matchMedia('(min-width: 768px)').matches
  })
  const [stickyTop, setStickyTop] = useState<number>(0)

  const enableLayeredScroll = isDesktop && !shouldReduceMotion && !prefersReducedMotion

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
      return
    }

    const desktopQuery = window.matchMedia('(min-width: 768px)')
    const motionQuery = window.matchMedia('(prefers-reduced-motion: reduce)')
    const updateMatches = () => {
      setIsDesktop(desktopQuery.matches)
      setPrefersReducedMotion(motionQuery.matches)
    }
    updateMatches()

    if (typeof desktopQuery.addEventListener === 'function') {
      desktopQuery.addEventListener('change', updateMatches)
      motionQuery.addEventListener('change', updateMatches)
      return () => {
        desktopQuery.removeEventListener('change', updateMatches)
        motionQuery.removeEventListener('change', updateMatches)
      }
    }
    desktopQuery.addListener(updateMatches)
    motionQuery.addListener(updateMatches)
    return () => {
      desktopQuery.removeListener(updateMatches)
      motionQuery.removeListener(updateMatches)
    }
  }, [])

  useEffect(() => {
    if (!enableLayeredScroll) {
      setStickyTop(0)
      return
    }

    const el = layerRef.current
    if (!el) return

    const updateStickyTop = () => {
      const viewportHeight = window.innerHeight || 0
      const sectionHeight = el.offsetHeight || 0
      if (viewportHeight > 0 && sectionHeight > viewportHeight) {
        setStickyTop(viewportHeight - sectionHeight)
      } else {
        setStickyTop(0)
      }
    }

    updateStickyTop()

    let resizeObserver: ResizeObserver | undefined
    if (typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver(updateStickyTop)
      resizeObserver.observe(el)
    }

    window.addEventListener('resize', updateStickyTop, { passive: true })

    return () => {
      resizeObserver?.disconnect()
      window.removeEventListener('resize', updateStickyTop)
    }
  }, [enableLayeredScroll])

  const isOverlayLayer = index > 0

  return (
    <div
      id={id}
      ref={layerRef}
      data-layered-section={sectionId}
      data-layer-index={index}
      data-layer-mode={enableLayeredScroll ? 'sticky' : 'flow'}
      style={
        enableLayeredScroll
          ? {
              position: 'sticky',
              top: `${stickyTop}px`,
              zIndex: index + 1,
            }
          : {
              position: 'relative',
              zIndex: index + 1,
            }
      }
      className={cn(
        'w-full',
        SURFACE_CLASSES[surface],
        isOverlayLayer && enableLayeredScroll && 'border-t border-border/60',
        className
      )}
    >
      {isOverlayLayer && enableLayeredScroll && <LayeredEdgeShadow targetRef={layerRef} />}
      {children}
    </div>
  )
}
