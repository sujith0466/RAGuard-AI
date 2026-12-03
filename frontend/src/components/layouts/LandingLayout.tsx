import { useEffect } from 'react'
import { Navbar } from '@/components/landing/Navbar'
import { Footer } from '@/components/landing/Footer'
import { Outlet, useLocation } from 'react-router-dom'
import { MarketingThemeProvider } from '@/providers/MarketingThemeProvider'
import { LandingBackground } from '@/components/landing/background/LandingBackground'
import { ScrollVelocityProvider } from '@/components/motion/ScrollVelocityContext'

export function LandingLayout() {
  const location = useLocation()
  const isLandingHome = location.pathname === '/'

  useEffect(() => {
    if (!location.hash) {
      window.scrollTo(0, 0)
    }
  }, [location.pathname])

  return (
    <MarketingThemeProvider>
      <div className="min-h-screen bg-transparent text-foreground selection:bg-primary/30 selection:text-primary flex flex-col font-sans relative">
        <LandingBackground />
        <Navbar />
        <main className="flex-1 flex flex-col relative z-0">
          <ScrollVelocityProvider>
            <Outlet />
          </ScrollVelocityProvider>
        </main>
        {!isLandingHome && <Footer />}
      </div>
    </MarketingThemeProvider>
  )
}
