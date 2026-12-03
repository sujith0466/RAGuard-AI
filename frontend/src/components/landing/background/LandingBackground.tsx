import { useEffect, useState } from 'react'
import { AmbientGradient } from './AmbientGradient'
import { ArchitecturalPipeline } from './ArchitecturalPipeline'

export function LandingBackground() {
  const [isOccluded, setIsOccluded] = useState(false)

  useEffect(() => {
    let rafId = 0

    const checkOcclusion = () => {
      rafId = 0
      const platformLayer = document.querySelector('[data-layered-section="platform-showcase"]')
      const occluded = platformLayer ? platformLayer.getBoundingClientRect().top <= 0 : false
      setIsOccluded((prev) => (prev === occluded ? prev : occluded))
    }

    const onScrollOrResize = () => {
      if (rafId) return
      rafId = window.requestAnimationFrame(checkOcclusion)
    }

    checkOcclusion()
    window.addEventListener('scroll', onScrollOrResize, { passive: true })
    window.addEventListener('resize', onScrollOrResize, { passive: true })

    return () => {
      if (rafId) window.cancelAnimationFrame(rafId)
      window.removeEventListener('scroll', onScrollOrResize)
      window.removeEventListener('resize', onScrollOrResize)
    }
  }, [])

  return (
    <div
      className="fixed inset-0 z-[-10] bg-[#FCFBF9]"
      style={{ visibility: isOccluded ? 'hidden' : 'visible' }}
    >
      <AmbientGradient paused={isOccluded} />

      {/* 3D Focal Architectural Background */}
      <ArchitecturalPipeline paused={isOccluded} />

      {/* Very Subtle Noise Texture Overlay to prevent gradient banding and add a paper-like feel */}
      <div className="absolute inset-0 bg-noise opacity-[0.015] mix-blend-multiply pointer-events-none z-10" />
    </div>
  )
}
