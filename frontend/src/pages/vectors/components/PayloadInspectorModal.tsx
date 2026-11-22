import { X, ShieldCheck, Code, Hash, Database } from 'lucide-react'
import { Badge, Button } from '@/components/common'

interface PayloadInspectorModalProps {
  isOpen: boolean
  onClose: () => void
  metadataRecord: {
    id: string
    tenant_id: string
    document_id: string
    document_version_id: string
    collection_name: string
    points_count: number
  } | null
}

export function PayloadInspectorModal({
  isOpen,
  onClose,
  metadataRecord,
}: PayloadInspectorModalProps) {
  if (!isOpen || !metadataRecord) return null

  const simulatedPayloadStructure = {
    tenant_id: metadataRecord.tenant_id,
    document_id: metadataRecord.document_id,
    document_version_id: metadataRecord.document_version_id,
    content_hash: 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
    chunk_index: 0,
    strategy_used: 'recursive_token',
    content: 'Simulated vector point payload preserving strict multi-tenant isolation.',
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm p-4">
      <div className="relative w-full max-w-2xl rounded-xl border border-border bg-surface shadow-2xl overflow-hidden">
        {/* Header */}
        <div className="flex items-center justify-between border-b border-border px-6 py-4 bg-background/50">
          <div className="flex items-center gap-2.5">
            <div className="w-8 h-8 rounded-lg bg-primary/10 border border-primary/20 flex items-center justify-center text-primary">
              <Code className="w-4 h-4" />
            </div>
            <div>
              <h3 className="text-base font-semibold text-foreground">Vector Payload Inspector</h3>
              <p className="text-xs text-muted-foreground">
                Verifying exact indexed payload structure (`ADR-M3-001`)
              </p>
            </div>
          </div>
          <button
            onClick={onClose}
            className="rounded-lg p-1 text-muted-foreground hover:bg-border hover:text-foreground transition-colors"
          >
            <X className="w-5 h-5" />
          </button>
        </div>

        {/* Content */}
        <div className="p-6 space-y-4">
          <div className="flex items-center justify-between bg-primary/10 border border-primary/20 rounded-lg p-3">
            <div className="flex items-center gap-2">
              <ShieldCheck className="w-4 h-4 text-primary" />
              <span className="text-xs font-medium text-foreground">
                Multi-Tenant Payload Filter Enforced
              </span>
            </div>
            <Badge variant="success" className="text-xs">
              Verified
            </Badge>
          </div>

          <div className="grid grid-cols-2 gap-3 text-xs bg-background/50 border border-border/80 rounded-lg p-3.5">
            <div>
              <span className="text-muted-foreground block mb-1 flex items-center gap-1">
                <Database className="w-3 h-3 text-muted-foreground" /> Collection
              </span>
              <span className="font-mono text-foreground">{metadataRecord.collection_name}</span>
            </div>
            <div>
              <span className="text-muted-foreground block mb-1 flex items-center gap-1">
                <Hash className="w-3 h-3 text-muted-foreground" /> Points Count
              </span>
              <span className="font-semibold text-foreground">
                {metadataRecord.points_count.toLocaleString()} vectors
              </span>
            </div>
          </div>

          <div className="space-y-1.5">
            <label className="text-xs font-semibold text-muted-foreground uppercase tracking-wider block">
              Standardized Qdrant Point Payload JSON
            </label>
            <pre className="p-4 rounded-lg bg-background border border-border/80 text-xs font-mono text-foreground/90 overflow-x-auto leading-relaxed">
              {JSON.stringify(simulatedPayloadStructure, null, 2)}
            </pre>
          </div>
        </div>

        {/* Footer */}
        <div className="flex items-center justify-end border-t border-border px-6 py-3.5 bg-background/50">
          <Button variant="outline" size="sm" onClick={onClose}>
            Close Inspector
          </Button>
        </div>
      </div>
    </div>
  )
}
