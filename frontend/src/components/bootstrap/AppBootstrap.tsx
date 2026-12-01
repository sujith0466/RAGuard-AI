import { useEffect, useRef, useState } from 'react'
import { motion, AnimatePresence, useReducedMotion } from 'framer-motion'
import { useAuthStore } from '@/stores/authStore'
import { healthService } from '@/services/api/healthService'
import { vectorService } from '@/services/vectorService'
import { storage, STORAGE_KEYS } from '@/utils/storage'
import { Check } from 'lucide-react'

const PUBLIC_MARKETING_EXACT = new Set([
  '/',
  '/about',
  '/careers',
  '/contact',
  '/privacy',
  '/terms',
  '/security',
])

const PUBLIC_MARKETING_PREFIXES = ['/platform/', '/solutions/', '/resources/']

function isPublicMarketingRoute(): boolean {
  if (typeof window === 'undefined') return false
  const path = window.location.pathname
  return PUBLIC_MARKETING_EXACT.has(path) || PUBLIC_MARKETING_PREFIXES.some((prefix) => path.startsWith(prefix))
}

type StepId =
  | 'security'
  | 'knowledge'
  | 'vector'
  | 'retrieval'
  | 'cross_encoder'
  | 'reliability'
  | 'prompt_guard'
  | 'workspace'

interface Step {
  id: StepId
  label: string
}

const STEPS: Step[] = [
  { id: 'security', label: 'Security Layer' },
  { id: 'knowledge', label: 'Knowledge Engine' },
  { id: 'vector', label: 'Vector Database' },
  { id: 'retrieval', label: 'Hybrid Retrieval' },
  { id: 'cross_encoder', label: 'Cross-Encoder Reranker' },
  { id: 'reliability', label: 'Reliability Engine' },
  { id: 'prompt_guard', label: 'Prompt Guard' },
  { id: 'workspace', label: 'Workspace Ready' },
]

function isStepEligible(
  stepId: StepId,
  authResolved: boolean,
  healthReady: boolean,
  vectorReady: boolean,
): boolean {
  switch (stepId) {
    case 'security':
      return authResolved
    case 'knowledge':
      return healthReady
    case 'vector':
      return vectorReady
    case 'retrieval':
      return vectorReady && healthReady
    case 'cross_encoder':
    case 'reliability':
    case 'prompt_guard':
      return healthReady
    case 'workspace':
      return authResolved && healthReady && vectorReady
  }
}

export function AppBootstrap() {
  const shouldReduceMotion = useReducedMotion()

  const [isColdStart] = useState<boolean>(() => {
    const isBootstrapped = typeof window !== 'undefined' && !!sessionStorage.getItem('raguard_bootstrapped')
    if (isBootstrapped && typeof window !== 'undefined') {
      ;(window as any).__VERITAS_BOOTSTRAPPED__ = true
    }
    return !isBootstrapped
  })

  const authStatus = useAuthStore((s) => s.status)
  const authToken = useAuthStore((s) => s.token)
  const [skipAuthWaitOnPublic] = useState<boolean>(
    () => isPublicMarketingRoute() && !storage.get<boolean>(STORAGE_KEYS.SESSION_HINT, false),
  )
  const bootstrapDispatchedRef = useRef(false)
  const vectorCheckStartedRef = useRef(false)

  const [completedSteps, setCompletedSteps] = useState<Set<StepId>>(new Set())
  const [allReady, setAllReady] = useState(false)

  // Real signal flags
  const [healthReady, setHealthReady] = useState(false)
  const [vectorReady, setVectorReady] = useState(false)

  // Derive active stage and status text from completedSteps to avoid redundant re-renders
  const nextStep = STEPS.find((s) => !completedSteps.has(s.id))
  const activeStepId: StepId | null = nextStep ? nextStep.id : null
  const activeStepText = nextStep
    ? 'Initializing Enterprise AI Infrastructure'
    : 'Launching Workspace...'

  // Kick off public basic health check immediately
  useEffect(() => {
    if (!isColdStart) return

    healthService.getBasicHealth()
      .then(() => setHealthReady(true))
      .catch(() => setHealthReady(true)) // graceful fallback for degraded health endpoint
  }, [isColdStart])

  // Vector storage health requires an authenticated tenant session (`/api/v1/vectors/health`).
  // Start as soon as an access token is acquired (parallel with profile/workspace resolution)
  // and guard so it is never called unauthenticated or duplicated.
  useEffect(() => {
    if (!isColdStart || vectorCheckStartedRef.current) return

    if (authToken || authStatus === 'AUTHENTICATED') {
      vectorCheckStartedRef.current = true
      vectorService.getHealth()
        .then(() => setVectorReady(true))
        .catch(() => setVectorReady(true)) // graceful fallback for degraded vector cluster
    } else if (authStatus === 'UNAUTHENTICATED' || authStatus === 'ERROR' || skipAuthWaitOnPublic) {
      // Unauthenticated public visitors do not query the vector cluster; mark ready safely.
      vectorCheckStartedRef.current = true
      setVectorReady(true)
    }
  }, [isColdStart, authToken, authStatus, skipAuthWaitOnPublic])

  // Sequentially reveal verified infrastructure stages as their prerequisites resolve
  useEffect(() => {
    if (!isColdStart || allReady) return

    const authResolved = authStatus !== 'LOADING' || skipAuthWaitOnPublic

    if (!nextStep) {
      const t = setTimeout(() => {
        sessionStorage.setItem('raguard_bootstrapped', 'true')
        setAllReady(true)
      }, shouldReduceMotion ? 0 : 50)
      return () => clearTimeout(t)
    }

    const eligibleBatch: StepId[] = []
    for (const step of STEPS) {
      if (completedSteps.has(step.id)) continue
      if (!isStepEligible(step.id, authResolved, healthReady, vectorReady)) break
      eligibleBatch.push(step.id)
    }

    if (eligibleBatch.length > 0) {
      const timer = setTimeout(() => {
        setCompletedSteps((prev) => {
          const updated = new Set(prev)
          eligibleBatch.forEach((id) => updated.add(id))
          return updated
        })
      }, 0)
      return () => clearTimeout(timer)
    }
  }, [
    isColdStart,
    allReady,
    nextStep,
    completedSteps,
    authStatus,
    skipAuthWaitOnPublic,
    healthReady,
    vectorReady,
    shouldReduceMotion,
  ])

  // Coordinate loader exit with HeroSection entrance without waiting for exit animation completion
  useEffect(() => {
    if (!allReady || bootstrapDispatchedRef.current) return
    bootstrapDispatchedRef.current = true
    if (typeof window !== 'undefined') {
      ;(window as any).__VERITAS_BOOTSTRAPPED__ = true
      window.dispatchEvent(new CustomEvent('veritas:bootstrap-complete'))
    }
  }, [allReady])

  // Fallback timeout: force proceed after 6 seconds
  useEffect(() => {
    if (isColdStart && !allReady) {
      const t = setTimeout(() => {
        sessionStorage.setItem('raguard_bootstrapped', 'true')
        setAllReady(true)
      }, 6000)
      return () => clearTimeout(t)
    }
  }, [isColdStart, allReady])

  if (!isColdStart) {
    return null
  }

  return (
    <AnimatePresence
      onExitComplete={() => {
        if (typeof window !== 'undefined' && !bootstrapDispatchedRef.current) {
          bootstrapDispatchedRef.current = true
          ;(window as any).__VERITAS_BOOTSTRAPPED__ = true
          window.dispatchEvent(new CustomEvent('veritas:bootstrap-complete'))
        }
      }}
    >
      {!allReady && (
        <motion.aside
          key="bootstrap-screen"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{
            duration: shouldReduceMotion ? 0.1 : 0.2,
            ease: [0.16, 1, 0.3, 1],
          }}
          className="fixed inset-0 z-[9999] flex items-center justify-center p-4 pointer-events-none select-none"
          aria-live="polite"
          aria-label="Enterprise Infrastructure Readiness Status"
        >
          <motion.div
            initial={{ opacity: 0, scale: shouldReduceMotion ? 1 : 0.96, y: shouldReduceMotion ? 0 : 8 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: shouldReduceMotion ? 1 : 0.96, y: shouldReduceMotion ? 0 : -6 }}
            transition={{
              duration: shouldReduceMotion ? 0.1 : 0.2,
              ease: [0.16, 1, 0.3, 1],
            }}
            className="pointer-events-auto relative flex flex-col items-start bg-card border border-border/80 shadow-2xl rounded-2xl p-5 w-full max-w-[340px] text-foreground"
          >
            {/* Subtle Ambient Brand Atmosphere */}
            <div className="absolute inset-0 bg-[radial-gradient(ellipse_at_top_right,hsl(var(--primary)/0.04),transparent_70%)] rounded-2xl pointer-events-none" />

            <div className="relative z-10 flex flex-col items-start w-full">
              {/* Header: Wordmark & Live Status */}
              <div className="flex items-center justify-between w-full mb-1">
                <h1 className="text-base font-semibold tracking-tight text-foreground">
                  Veritas RAG
                </h1>
                <span className="flex h-2 w-2 relative">
                  <span className={`${shouldReduceMotion ? 'hidden' : 'animate-ping'} absolute inline-flex h-full w-full rounded-full bg-primary/75 opacity-75`}></span>
                  <span className="relative inline-flex rounded-full h-2 w-2 bg-primary"></span>
                </span>
              </div>

              {/* Supporting line */}
              <motion.p
                key={activeStepText}
                initial={shouldReduceMotion ? { opacity: 0 } : { opacity: 0, y: 2 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ duration: shouldReduceMotion ? 0.05 : 0.15 }}
                className="text-xs font-medium text-muted-foreground mb-4 h-4 truncate w-full"
              >
                {activeStepText}
              </motion.p>

              {/* Sequential Checklist */}
              <div className="w-full space-y-2">
                {STEPS.map((step) => {
                  const isComplete = completedSteps.has(step.id)
                  const isActive = activeStepId === step.id && !isComplete

                  return (
                    <div key={step.id} className="flex items-center space-x-2.5">
                      <div className="w-4 h-4 flex-shrink-0 flex items-center justify-center">
                        {isComplete ? (
                          <motion.div
                            initial={shouldReduceMotion ? { opacity: 0 } : { opacity: 0, scale: 0.7 }}
                            animate={{ opacity: 1, scale: 1 }}
                            transition={{ duration: shouldReduceMotion ? 0.05 : 0.15, ease: [0.16, 1, 0.3, 1] }}
                            className="w-3.5 h-3.5 rounded-full bg-primary/10 flex items-center justify-center"
                          >
                            <Check className="w-2.5 h-2.5 text-primary" strokeWidth={2.5} />
                          </motion.div>
                        ) : isActive ? (
                          <div
                            className={`w-1.5 h-1.5 rounded-full bg-primary/80 ${
                              shouldReduceMotion ? '' : 'animate-pulse'
                            }`}
                          />
                        ) : (
                          <div className="w-1.5 h-1.5 rounded-full bg-border" />
                        )}
                      </div>
                      <span
                        className={`text-[13px] font-medium tracking-tight ${
                          shouldReduceMotion ? '' : 'transition-[opacity,color] duration-150'
                        } ${
                          isComplete
                            ? 'text-foreground opacity-100'
                            : isActive
                            ? 'text-foreground/90 opacity-85'
                            : 'text-muted-foreground opacity-40'
                        }`}
                      >
                        {step.label}
                      </span>
                    </div>
                  )
                })}
              </div>

              {/* Screen Reader Announcement */}
              <div className="sr-only">
                {allReady
                  ? 'Application initialization complete. Launching workspace.'
                  : `Initializing. ${completedSteps.size} of ${STEPS.length} stages complete.`}
              </div>
            </div>
          </motion.div>
        </motion.aside>
      )}
    </AnimatePresence>
  )
}
