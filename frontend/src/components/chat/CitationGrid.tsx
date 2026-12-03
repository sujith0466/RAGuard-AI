

import { useId, useState } from 'react'
import { FileText, BookOpen, ChevronDown } from 'lucide-react'

interface Citation {
  citation_index: number
  document_id: string
  source_name?: string
  document_name?: string
  excerpt: string
}

interface CitationGridProps {
  citations: Citation[]
  messageId?: string
  expanded?: boolean
  onToggle?: () => void
}

export function CitationGrid({ citations, messageId, expanded, onToggle }: CitationGridProps) {
  const [internalExpanded, setInternalExpanded] = useState(false)
  const dossierId = useId()

  if (!citations || citations.length === 0) return null

  const isControlled = expanded !== undefined
  const isOpen = isControlled ? expanded : internalExpanded

  const handleToggle = () => {
    if (onToggle) {
      onToggle()
    } else {
      setInternalExpanded(prev => !prev)
    }
  }

  return (
    <div className="mt-1.5 w-full">
      <button
        type="button"
        onClick={handleToggle}
        aria-expanded={isOpen}
        aria-controls={dossierId}
        aria-label={`Sources (${citations.length}), ${isOpen ? 'collapse' : 'expand'} evidence dossier`}
        className="inline-flex items-center gap-1.5 text-xs font-medium text-muted-foreground hover:text-foreground transition-colors py-0.5 px-1 -ml-1 rounded-md cursor-pointer focus:outline-none focus-visible:ring-2 focus-visible:ring-primary"
      >
        <BookOpen className="h-3 w-3 text-muted-foreground/80 shrink-0" aria-hidden="true" />
        <span>Sources ({citations.length})</span>
        <ChevronDown
          className={`h-3 w-3 transition-transform duration-150 ${isOpen ? 'rotate-180' : ''}`}
          aria-hidden="true"
        />
      </button>

      {isOpen && (
        <div id={dossierId} className="mt-2 pt-2.5 border-t border-border/40 grid grid-cols-1 sm:grid-cols-2 gap-2.5">
          {citations.map((cite, idx) => {
            const displayName = cite.source_name || cite.document_name || cite.document_id

            return (
              <div
                key={`${cite.citation_index}-${idx}`}
                id={messageId ? `cite-${messageId}-${cite.citation_index}` : `cite-${cite.citation_index}`}
                className="group relative bg-surface dark:bg-[#1a1b1e] border border-border/80 dark:border-border/60 rounded-xl p-3 shadow-xs hover:shadow-md hover:border-primary/40 dark:hover:border-primary/40 transition-all duration-200 text-xs space-y-1.5"
              >
                <div className="flex items-center gap-2 font-medium text-foreground">
                  <span className="bg-primary/10 text-primary border border-primary/20 px-1.5 rounded inline-flex items-center justify-center h-4 text-[10px] font-bold font-mono shrink-0">
                    [{cite.citation_index}]
                  </span>
                  <FileText className="h-3.5 w-3.5 text-muted-foreground group-hover:text-primary transition-colors shrink-0" />
                  <span className="truncate text-[11px] font-semibold text-foreground/90 group-hover:text-foreground">{displayName}</span>
                </div>
                <p className="text-muted-foreground/80 dark:text-muted-foreground text-[11px] line-clamp-3 leading-relaxed pl-6 italic" title={cite.excerpt}>
                  &quot;{cite.excerpt}&quot;
                </p>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
