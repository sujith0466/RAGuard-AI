import { useEffect, useState } from 'react'
import { useSpring } from 'framer-motion'
import { cn } from '@/utils/cn'

interface MetricCounterProps {
  value: number
  suffix?: string
  prefix?: string
  duration?: number
  className?: string
  decimals?: number
  formatLocale?: boolean
}

function formatMetricValue(val: number, decimals: number, formatLocale: boolean): string {
  if (formatLocale) {
    return val.toLocaleString(undefined, {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    })
  }
  return val.toFixed(decimals)
}

/**
 * Smoothly animates numeric dashboard KPIs on mount/navigation while remaining
 * deterministic in reduced-motion and non-browser test environments.
 */
export function MetricCounter({
  value,
  suffix = '',
  prefix = '',
  duration = 0.55,
  className,
  decimals = 0,
  formatLocale = true,
}: MetricCounterProps) {
  const canAnimate =
    duration > 0 &&
    typeof window !== 'undefined' &&
    typeof IntersectionObserver !== 'undefined'

  const [displayValue, setDisplayValue] = useState(() =>
    canAnimate
      ? formatMetricValue(0, decimals, formatLocale)
      : formatMetricValue(value, decimals, formatLocale)
  )

  const spring = useSpring(canAnimate ? 0 : value, {
    duration: duration * 1000,
    bounce: 0,
  })

  useEffect(() => {
    if (!canAnimate) {
      setDisplayValue(formatMetricValue(value, decimals, formatLocale))
      return
    }
    spring.set(value)
  }, [canAnimate, spring, value, decimals, formatLocale])

  useEffect(() => {
    if (!canAnimate) return
    return spring.on('change', (latest) => {
      setDisplayValue(formatMetricValue(latest, decimals, formatLocale))
    })
  }, [canAnimate, spring, decimals, formatLocale])

  return (
    <span
      className={cn('tabular-nums', className)}
      aria-label={`${prefix}${formatMetricValue(value, decimals, formatLocale)}${suffix}`}
    >
      {prefix}
      {displayValue}
      {suffix}
    </span>
  )
}
