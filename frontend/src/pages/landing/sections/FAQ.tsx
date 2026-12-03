import { useEffect, useRef, useState } from 'react'
import { motion, AnimatePresence, useReducedMotion, useScroll, useTransform } from 'framer-motion'
import {
  ChevronDown,
  HelpCircle,
  ShieldCheck,
  Layers,
  Sparkles,
  Search,
  BookOpen,
  CheckCircle2,
} from 'lucide-react'
import { cn } from '@/utils/cn'

interface FAQItem {
  id: string
  number: string
  question: string
  answer: string
  category: string
  evidenceBadge: string
  icon: typeof HelpCircle
}

const FAQS: FAQItem[] = [
  {
    id: 'faq-1',
    number: '01',
    question: 'What is Veritas RAG?',
    answer:
      'Veritas RAG is an enterprise-grade platform that secures, monitors, and optimizes Retrieval-Augmented Generation (RAG) pipelines. It provides the infrastructure needed to build hallucination-resistant, fully explainable AI applications grounded in your private knowledge.',
    category: 'PLATFORM OVERVIEW',
    evidenceBadge: 'Core Architecture · Grounded Retrieval',
    icon: Layers,
  },
  {
    id: 'faq-2',
    number: '02',
    question: 'How is it different from traditional RAG?',
    answer:
      'While traditional RAG simply retrieves documents and passes them to an LLM, Veritas RAG introduces a Reflection Engine, Hybrid Search, and strict Role-Based Access Control. It actively evaluates retrieval quality, detects hallucinations before generation, and enforces that users only access data they are authorized to retrieve.',
    category: 'PIPELINE DIFFERENTIATION',
    evidenceBadge: 'Reflection Engine · Hybrid Search · Strict RBAC',
    icon: Search,
  },
  {
    id: 'faq-3',
    number: '03',
    question: 'How does reliability scoring work?',
    answer:
      'Our Reflection Engine evaluates the retrieved context against the user query, and subsequently scores the LLM output against the retrieved context. It measures factual consistency, source attribution, and contextual relevance to generate a continuous reliability score.',
    category: 'RELIABILITY VALIDATION',
    evidenceBadge: 'Factual Consistency · Attribution Scoring',
    icon: Sparkles,
  },
  {
    id: 'faq-4',
    number: '04',
    question: 'Is it suitable for enterprise environments?',
    answer:
      'Absolutely. We designed Veritas RAG specifically for enterprise scale and governance. It features SOC2-aligned architecture, comprehensive audit logs, tenant isolation, and granular RBAC to meet the demands of enterprise security teams.',
    category: 'ENTERPRISE GOVERNANCE',
    evidenceBadge: 'Audit Telemetry · Multi-Tenant Isolation',
    icon: BookOpen,
  },
]

export function FAQ() {
  const [openIndex, setOpenIndex] = useState<number | null>(0)
  const shouldReduceMotion = useReducedMotion()
  const sectionRef = useRef<HTMLElement>(null)
  const [scrollBounds, setScrollBounds] = useState<[number, number, number, number]>([0, 300, 900, 1200])
  const boundsRef = useRef<[number, number, number, number]>([0, 300, 900, 1200])

  useEffect(() => {
    const el = sectionRef.current
    if (!el || typeof window === 'undefined') return

    const updateBounds = (isResizeObserver = false) => {
      const layer = el.closest('[data-layered-section]') as HTMLElement | null
      const stack = layer?.parentElement
      const vh = window.innerHeight || 900

      let layerFlowTop = el.getBoundingClientRect().top + window.scrollY
      let layerHeight = el.offsetHeight || 700

      if (layer && stack) {
        const stackTop = stack.getBoundingClientRect().top + window.scrollY
        let precedingHeight = 0
        for (const child of Array.from(stack.children)) {
          if (child === layer) break
          precedingHeight += (child as HTMLElement).offsetHeight || 0
        }
        layerFlowTop = stackTop + precedingHeight
        layerHeight = layer.offsetHeight || layerHeight
      }

      const p0 = Math.max(0, layerFlowTop - vh * 0.72)
      const settleOffset = Math.min(80, Math.max(0, layerHeight - vh) * 0.35)
      const p1 = Math.max(p0 + 220, layerFlowTop + settleOffset)
      const pinY = layerFlowTop + Math.max(0, layerHeight - vh)
      let p2 = Math.max(p1 + 120, pinY + vh * 0.08)
      let p3 = Math.max(p2 + 180, pinY + vh * 0.72)

      // Preserve settled progress (1) when dynamic accordion height changes while user is reading FAQ
      if (isResizeObserver) {
        const prev = boundsRef.current
        const y = window.scrollY
        if (y >= p1 && y <= prev[2]) {
          p2 = Math.max(p2, y)
          p3 = Math.max(p2 + 180, p3)
        }
      }

      const next: [number, number, number, number] = [p0, p1, p2, p3]
      const prev = boundsRef.current
      if (
        Math.abs(prev[0] - next[0]) > 1 ||
        Math.abs(prev[1] - next[1]) > 1 ||
        Math.abs(prev[2] - next[2]) > 1 ||
        Math.abs(prev[3] - next[3]) > 1
      ) {
        boundsRef.current = next
        setScrollBounds(next)
      }
    }

    updateBounds(false)
    const onResize = () => updateBounds(false)
    window.addEventListener('resize', onResize, { passive: true })

    let resizeObserver: ResizeObserver | undefined
    if (typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver(() => updateBounds(true))
      resizeObserver.observe(el)
    }

    return () => {
      resizeObserver?.disconnect()
      window.removeEventListener('resize', onResize)
    }
  }, [])

  const { scrollY } = useScroll()
  const scrollProgress = useTransform(scrollY, scrollBounds, [0, 1, 1, 0])

  // Left Panel Coordinated Sequence:
  // 1. Knowledge label -> 2. Heading mask -> 3. Description -> 4. Assurance card -> 5. Indicators
  const labelOpacity = useTransform(scrollProgress, [0, 0.24], [0, 1])
  const labelY = useTransform(scrollProgress, [0, 0.24], [12, 0])

  const headingClip = useTransform(
    scrollProgress,
    [0.06, 0.38],
    ['inset(0 0 100% 0)', 'inset(0 0 0% 0)']
  )
  const headingY = useTransform(scrollProgress, [0.06, 0.38], [18, 0])
  const headingOpacity = useTransform(scrollProgress, [0.06, 0.32], [0, 1])

  const descOpacity = useTransform(scrollProgress, [0.16, 0.46], [0, 1])
  const descY = useTransform(scrollProgress, [0.16, 0.46], [16, 0])

  const assuranceY = useTransform(scrollProgress, [0.24, 0.58], [24, 0])
  const assuranceScale = useTransform(scrollProgress, [0.24, 0.58], [0.95, 1])
  const assuranceOpacity = useTransform(scrollProgress, [0.24, 0.52], [0, 1])

  const ind0Opacity = useTransform(scrollProgress, [0.42, 0.6], [0.2, 1])
  const ind1Opacity = useTransform(scrollProgress, [0.54, 0.72], [0.2, 1])
  const ind2Opacity = useTransform(scrollProgress, [0.66, 0.84], [0.2, 1])
  const ind0Scale = useTransform(scrollProgress, [0.42, 0.6], [0.84, 1])
  const ind1Scale = useTransform(scrollProgress, [0.54, 0.72], [0.84, 1])
  const ind2Scale = useTransform(scrollProgress, [0.66, 0.84], [0.84, 1])
  const ind0Y = useTransform(scrollProgress, [0.42, 0.6], [8, 0])
  const ind1Y = useTransform(scrollProgress, [0.54, 0.72], [8, 0])
  const ind2Y = useTransform(scrollProgress, [0.66, 0.84], [8, 0])

  const indicatorStyles = [
    { opacity: ind0Opacity, scale: ind0Scale, y: ind0Y },
    { opacity: ind1Opacity, scale: ind1Scale, y: ind1Y },
    { opacity: ind2Opacity, scale: ind2Scale, y: ind2Y },
  ]

  // Right Panel: GPU-composited staggered precision unfolding for the 4 FAQ rows
  const row0Y = useTransform(scrollProgress, [0.12, 0.44], [22, 0])
  const row1Y = useTransform(scrollProgress, [0.22, 0.54], [22, 0])
  const row2Y = useTransform(scrollProgress, [0.32, 0.64], [22, 0])
  const row3Y = useTransform(scrollProgress, [0.42, 0.74], [22, 0])

  const row0Opacity = useTransform(scrollProgress, [0.12, 0.4], [0, 1])
  const row1Opacity = useTransform(scrollProgress, [0.22, 0.5], [0, 1])
  const row2Opacity = useTransform(scrollProgress, [0.32, 0.6], [0, 1])
  const row3Opacity = useTransform(scrollProgress, [0.42, 0.7], [0, 1])

  const row0Scale = useTransform(scrollProgress, [0.12, 0.44], [0.96, 1])
  const row1Scale = useTransform(scrollProgress, [0.22, 0.54], [0.96, 1])
  const row2Scale = useTransform(scrollProgress, [0.32, 0.64], [0.96, 1])
  const row3Scale = useTransform(scrollProgress, [0.42, 0.74], [0.96, 1])

  const rowMotionStyles = [
    { y: row0Y, opacity: row0Opacity, scale: row0Scale },
    { y: row1Y, opacity: row1Opacity, scale: row1Scale },
    { y: row2Y, opacity: row2Opacity, scale: row2Scale },
    { y: row3Y, opacity: row3Opacity, scale: row3Scale },
  ]

  return (
    <section
      ref={sectionRef}
      id="faq"
      aria-label="Frequently Asked Questions"
      className="py-28 md:py-36 bg-background border-t border-border/70 relative overflow-hidden"
    >
      {/* ─── Ambient Atmospheric Background ─── */}
      <div className="absolute inset-0 pointer-events-none -z-10 overflow-hidden">
        <div className="absolute top-1/4 right-1/4 w-[600px] h-[500px] bg-teal-500/[0.025] rounded-full blur-[130px]" />
        <div className="absolute bottom-1/3 left-1/4 w-[500px] h-[400px] bg-sky-500/[0.02] rounded-full blur-[120px]" />

        {/* Subtle coordinate mesh */}
        <div
          className="absolute inset-0 opacity-[0.025] dark:opacity-[0.04]"
          style={{
            backgroundImage: `radial-gradient(circle at 1px 1px, hsl(var(--foreground)) 1px, transparent 0)`,
            backgroundSize: '32px 32px',
          }}
        />
      </div>

      <div className="container mx-auto px-4 md:px-8 max-w-6xl relative z-10">
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-12 lg:gap-16 items-start">
          {/* ─── Left Column: Title, Subtitle & Evidence Status Card ─── */}
          <div className="lg:col-span-5 flex flex-col justify-between h-full">
            <div className="text-left">
              <motion.div
                style={shouldReduceMotion ? undefined : { opacity: labelOpacity, y: labelY }}
                className="inline-flex items-center gap-2 px-3 py-1 rounded-full bg-surface border border-border/80 shadow-xs mb-4 text-xs font-mono font-medium text-muted-foreground"
              >
                <span className="w-1.5 h-1.5 rounded-full bg-teal-600 animate-pulse" />
                <span>KNOWLEDGE BASE & ARCHITECTURE FAQ</span>
              </motion.div>

              <div className="overflow-hidden">
                <motion.h2
                  style={
                    shouldReduceMotion
                      ? undefined
                      : { clipPath: headingClip, y: headingY, opacity: headingOpacity }
                  }
                  className="text-3xl md:text-4xl lg:text-5xl font-semibold tracking-tight text-foreground leading-[1.15] mb-4"
                >
                  Frequently Asked Questions.
                </motion.h2>
              </div>

              <motion.p
                style={shouldReduceMotion ? undefined : { opacity: descOpacity, y: descY }}
                className="text-base md:text-lg text-muted-foreground leading-relaxed mb-8"
              >
                Everything you need to know about the platform and how it integrates into your infrastructure.
              </motion.p>

              {/* ─── Knowledge Signal Summary Card ─── */}
              <motion.div
                style={
                  shouldReduceMotion
                    ? undefined
                    : { y: assuranceY, scale: assuranceScale, opacity: assuranceOpacity }
                }
                className="rounded-2xl p-6 bg-surface/80 backdrop-blur-md border border-border/80 shadow-card space-y-4"
              >
                <div className="flex items-center gap-3">
                  <div className="w-9 h-9 rounded-xl bg-teal-500/10 border border-teal-600/30 flex items-center justify-center text-teal-700 dark:text-teal-400 flex-shrink-0">
                    <ShieldCheck className="w-5 h-5" />
                  </div>
                  <div>
                    <h4 className="text-sm font-bold text-foreground">
                      Enterprise Knowledge Assurance
                    </h4>
                    <p className="text-2xs font-mono text-muted-foreground">
                      Structured, verifiable RAG specifications
                    </p>
                  </div>
                </div>

                <div className="space-y-2 pt-2 border-t border-border/50 text-xs text-muted-foreground">
                  {[
                    'Model-Agnostic Headless Integration',
                    'Private VPC & Containerized On-Premises',
                    'Strict Multi-Tenant Isolation by Default',
                  ].map((label, idx) => (
                    <motion.div
                      key={label}
                      style={shouldReduceMotion ? undefined : indicatorStyles[idx]}
                      className="flex items-center gap-2"
                    >
                      <CheckCircle2 className="w-3.5 h-3.5 text-teal-600 flex-shrink-0" />
                      <span>{label}</span>
                    </motion.div>
                  ))}
                </div>
              </motion.div>
            </div>
          </div>

          {/* ─── Right Column: Interactive Knowledge Accordion ─── */}
          <div className="lg:col-span-7 space-y-3.5">
            {FAQS.map((faq, i) => {
              const isOpen = openIndex === i
              const IconComponent = faq.icon

              return (
                <motion.div
                  key={faq.id}
                  style={shouldReduceMotion ? undefined : rowMotionStyles[i]}
                >
                  <div
                    className={cn(
                      'rounded-2xl transition-all duration-300 relative select-none overflow-hidden border',
                      'bg-surface/85 backdrop-blur-md',
                      isOpen
                        ? 'border-teal-600/40 shadow-[0_12px_32px_rgba(15,118,110,0.08)] bg-surface'
                        : 'border-border/70 shadow-xs hover:border-border hover:shadow-card'
                    )}
                    style={{
                      transform: isOpen && !shouldReduceMotion ? 'translateZ(4px)' : 'none',
                    }}
                  >
                    {/* Left laser accent line when open */}
                    {isOpen && (
                      <div className="absolute left-0 top-0 bottom-0 w-1 bg-gradient-to-b from-teal-600 to-sky-500 rounded-r-full" />
                    )}

                    {/* Question Button Header */}
                    <button
                      type="button"
                      id={`faq-btn-${i}`}
                      aria-expanded={isOpen}
                      aria-controls={`faq-answer-${i}`}
                      onClick={() => setOpenIndex(isOpen ? null : i)}
                      className="w-full flex items-start justify-between p-5 md:p-6 text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-teal-600 transition-colors gap-4"
                    >
                      <div className="flex items-start gap-3.5 min-w-0">
                        <span
                          className={cn(
                            'text-xs font-mono font-bold pt-0.5 flex-shrink-0 transition-colors',
                            isOpen ? 'text-teal-700 dark:text-teal-400' : 'text-muted-foreground/70'
                          )}
                        >
                          {faq.number}
                        </span>

                        <div>
                          <div className="flex items-center gap-1.5 mb-1">
                            <IconComponent className="w-3.5 h-3.5 text-teal-600 flex-shrink-0" />
                            <span className="text-[10px] font-mono font-semibold uppercase tracking-wider text-muted-foreground/80">
                              {faq.category}
                            </span>
                          </div>
                          <span
                            className={cn(
                              'text-base md:text-lg font-semibold tracking-tight transition-colors leading-snug block',
                              isOpen ? 'text-foreground' : 'text-foreground/90 hover:text-foreground'
                            )}
                          >
                            {faq.question}
                          </span>
                        </div>
                      </div>

                      <div
                        className={cn(
                          'w-8 h-8 rounded-xl flex items-center justify-center flex-shrink-0 transition-all duration-300 border ml-2',
                          isOpen
                            ? 'bg-teal-500/10 border-teal-600/30 text-teal-700 dark:text-teal-400'
                            : 'bg-muted/50 border-border/50 text-muted-foreground'
                        )}
                      >
                        <motion.div
                          animate={{ rotate: isOpen ? 180 : 0 }}
                          transition={{ duration: shouldReduceMotion ? 0 : 0.25, ease: 'easeOut' }}
                        >
                          <ChevronDown className="w-4 h-4" />
                        </motion.div>
                      </div>
                    </button>

                    {/* Expandable Answer Panel */}
                    <AnimatePresence initial={false}>
                      {isOpen && (
                        <motion.div
                          id={`faq-answer-${i}`}
                          role="region"
                          aria-labelledby={`faq-btn-${i}`}
                          initial={{ height: 0, opacity: 0 }}
                          animate={{ height: 'auto', opacity: 1 }}
                          exit={{ height: 0, opacity: 0 }}
                          transition={{ duration: shouldReduceMotion ? 0.01 : 0.3, ease: 'easeInOut' }}
                        >
                          <motion.div
                            initial={shouldReduceMotion ? false : { opacity: 0, y: 6 }}
                            animate={{ opacity: 1, y: 0 }}
                            exit={shouldReduceMotion ? undefined : { opacity: 0, y: -4 }}
                            transition={{ duration: shouldReduceMotion ? 0.01 : 0.22, ease: 'easeOut' }}
                            className="px-5 md:px-6 pb-6 pt-1"
                          >
                            <div className="border-t border-border/50 pt-4">
                              <p className="text-sm md:text-[15px] text-muted-foreground leading-relaxed mb-4">
                                {faq.answer}
                              </p>

                              {/* Evidence/Platform Knowledge Tag Footer */}
                              <div className="flex items-center justify-between pt-3 border-t border-border/40 text-2xs font-mono text-muted-foreground">
                                <div className="flex items-center gap-1.5 text-teal-700 dark:text-teal-400 font-semibold">
                                  <span className="w-1.5 h-1.5 rounded-full bg-teal-600" />
                                  <span>VERIFIED SPECIFICATION</span>
                                </div>

                                <span className="text-muted-foreground truncate pl-2">
                                  {faq.evidenceBadge}
                                </span>
                              </div>
                            </div>
                          </motion.div>
                        </motion.div>
                      )}
                    </AnimatePresence>
                  </div>
                </motion.div>
              )
            })}
          </div>
        </div>
      </div>
    </section>
  )
}
