import { FadeUp } from '@/components/motion/FadeUp'

export function FinalCTA() {
  return (
    <section className="pt-24 pb-10 md:pt-28 md:pb-12 relative overflow-hidden bg-background">
      {/* Intense but elegant background glow */}
      <div className="absolute inset-0 bg-[radial-gradient(ellipse_at_top,_var(--tw-gradient-stops))] from-primary/10 via-background to-background pointer-events-none" />
      <div className="absolute top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2 w-full max-w-4xl h-[360px] bg-primary/10 blur-[150px] rounded-full pointer-events-none" />

      <div className="container mx-auto px-4 md:px-8 max-w-4xl relative z-10 text-center">
        <FadeUp yOffset={30} duration={0.7}>
          <h2 className="text-4xl md:text-5xl lg:text-6xl font-bold text-foreground mb-5 tracking-tight">
            Ready to Build AI You Can <span className="text-primary">Trust?</span>
          </h2>

          <p className="text-lg md:text-xl text-muted-foreground leading-relaxed max-w-2xl mx-auto">
            Deploy enterprise-grade RAG systems with grounded responses, explainability, and reliability built in.
          </p>
        </FadeUp>
      </div>
    </section>
  )
}
