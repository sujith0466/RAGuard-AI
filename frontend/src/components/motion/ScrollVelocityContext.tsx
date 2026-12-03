import { createContext, useContext, useEffect, useState } from 'react'
import { useReducedMotion } from 'framer-motion'

const ScrollVelocityContext = createContext<boolean>(false)

const FAST_ENTER_PX_PER_MS = 2.2
const FAST_EXIT_PX_PER_MS = 0.6
const SINGLE_FRAME_JUMP_PX = 180
const IDLE_RESET_MS = 140

/**
 * Tracks rapid scrolling with hysteresis and a single passive rAF-throttled
 * window scroll listener. Updates React state only on boolean transitions.
 */
export function ScrollVelocityProvider({ children }: { children: React.ReactNode }) {
  const shouldReduceMotion = useReducedMotion()
  const [isFastScrolling, setIsFastScrolling] = useState(false)

  useEffect(() => {
    if (typeof window === 'undefined' || shouldReduceMotion) {
      setIsFastScrolling(false)
      return
    }

    let rafId = 0
    let idleTimer: ReturnType<typeof setTimeout> | undefined
    let lastY = window.scrollY
    let lastTime = performance.now()
    let fastStreak = 0
    let currentFast = false

    const setFastState = (next: boolean) => {
      if (currentFast === next) return
      currentFast = next
      setIsFastScrolling(next)
    }

    const evaluateVelocity = () => {
      rafId = 0
      const now = performance.now()
      const currentY = window.scrollY
      const dy = Math.abs(currentY - lastY)
      const dt = Math.max(now - lastTime, 8)
      const velocity = dy / dt

      lastY = currentY
      lastTime = now

      if (velocity > FAST_ENTER_PX_PER_MS || dy > SINGLE_FRAME_JUMP_PX) {
        fastStreak += 1
        if (fastStreak >= 2 || dy > SINGLE_FRAME_JUMP_PX) {
          setFastState(true)
        }
      } else if (velocity < FAST_EXIT_PX_PER_MS) {
        fastStreak = 0
        setFastState(false)
      }

      if (idleTimer !== undefined) {
        clearTimeout(idleTimer)
      }
      idleTimer = setTimeout(() => {
        idleTimer = undefined
        fastStreak = 0
        setFastState(false)
      }, IDLE_RESET_MS)
    }

    const onScroll = () => {
      if (rafId) return
      rafId = window.requestAnimationFrame(evaluateVelocity)
    }

    window.addEventListener('scroll', onScroll, { passive: true })

    return () => {
      if (rafId) window.cancelAnimationFrame(rafId)
      if (idleTimer !== undefined) clearTimeout(idleTimer)
      window.removeEventListener('scroll', onScroll)
    }
  }, [shouldReduceMotion])

  return (
    <ScrollVelocityContext.Provider value={isFastScrolling}>
      {children}
    </ScrollVelocityContext.Provider>
  )
}

export function useScrollVelocity(): boolean {
  return useContext(ScrollVelocityContext)
}
