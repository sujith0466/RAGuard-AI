import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { ChatMessageBubble } from '@/pages/chat'
import { CitationGrid } from '@/components/chat/CitationGrid'
import type { ChatMessage } from '@/stores/chatStore'

const makeCitations = (count: number, prefix = 'Doc') =>
  Array.from({ length: count }, (_, i) => ({
    citation_index: i + 1,
    document_id: `doc-${i + 1}`,
    source_name: `${prefix} ${i + 1}.pdf`,
    excerpt: `Verified excerpt ${i + 1} from ${prefix}.`,
  }))

const makeAssistantMessage = (
  id: string,
  text: string,
  citations?: any[],
  metadata_json: any = null,
): ChatMessage => ({
  id,
  session_id: 'sess-ui-1',
  role: 'assistant',
  message: text,
  citations,
  reliability_score: 0.9,
  metadata_json,
  created_at: new Date().toISOString(),
})

describe('Chat UI Fixes: Collapsible Sources (N) & Borderless Generating Indicator', () => {
  it('renders compact Sources (N) collapsed by default and toggles expand/collapse', () => {
    const citations = makeCitations(3, 'Policy')
    render(<CitationGrid citations={citations} messageId="m1" />)

    const toggle = screen.getByRole('button', { name: /Sources \(3\)/i })
    expect(toggle).toBeInTheDocument()
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText(/Sources Cited/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/Verified excerpt 1/i)).not.toBeInTheDocument()

    // Expand
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByText('Policy 1.pdf')).toBeInTheDocument()
    expect(screen.getByText(/Verified excerpt 1 from Policy/i)).toBeInTheDocument()
    expect(screen.getByText('Policy 3.pdf')).toBeInTheDocument()

    // Collapse
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText(/Verified excerpt 1/i)).not.toBeInTheDocument()
  })

  it('does not render Sources indicator when citations are empty', () => {
    const { container } = render(<CitationGrid citations={[]} messageId="m-empty" />)
    expect(container.firstChild).toBeNull()
    expect(screen.queryByRole('button', { name: /Sources/i })).not.toBeInTheDocument()
  })

  it('maintains independent expansion states across multiple assistant messages', () => {
    const msg1 = makeAssistantMessage('msg-a', 'First answer [1].', makeCitations(1, 'Alpha'))
    const msg2 = makeAssistantMessage('msg-b', 'Second answer [1].', makeCitations(2, 'Beta'))

    render(
      <div>
        <ChatMessageBubble message={msg1} isStreaming={false} />
        <ChatMessageBubble message={msg2} isStreaming={false} />
      </div>,
    )

    const btn1 = screen.getByRole('button', { name: /Sources \(1\)/i })
    const btn2 = screen.getByRole('button', { name: /Sources \(2\)/i })
    expect(btn1).toHaveAttribute('aria-expanded', 'false')
    expect(btn2).toHaveAttribute('aria-expanded', 'false')

    // Expand only msg1
    fireEvent.click(btn1)
    expect(btn1).toHaveAttribute('aria-expanded', 'true')
    expect(btn2).toHaveAttribute('aria-expanded', 'false')
    expect(screen.getByText('Alpha 1.pdf')).toBeInTheDocument()
    expect(screen.queryByText('Beta 1.pdf')).not.toBeInTheDocument()
  })

  it('auto-expands the message dossier when clicking an inline citation badge', () => {
    const scrollMock = vi.fn()
    Element.prototype.scrollIntoView = scrollMock

    const msg = makeAssistantMessage('msg-inline', 'Claim supported [1].', makeCitations(1, 'Gamma'))
    render(<ChatMessageBubble message={msg} isStreaming={false} />)

    const sourcesBtn = screen.getByRole('button', { name: /Sources \(1\)/i })
    expect(sourcesBtn).toHaveAttribute('aria-expanded', 'false')

    const inlineBadge = screen.getByRole('button', { name: /Citation \[1\]: Gamma 1\.pdf/i })
    fireEvent.click(inlineBadge)

    expect(sourcesBtn).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByText('Gamma 1.pdf')).toBeInTheDocument()
  })

  it('renders generating indicator directly on chat surface without outer bordered response box', () => {
    const retrievingMsg = makeAssistantMessage('msg-gen', '', undefined, {
      progress_message: 'Searching knowledge base...',
    })
    render(<ChatMessageBubble message={retrievingMsg} isStreaming={true} />)

    const indicator = screen.getByTestId('generating-indicator')
    expect(indicator).toHaveAttribute('role', 'status')
    expect(indicator).toHaveTextContent('Searching knowledge base...')
    // Outer assistant response box (rounded-xl border-border/60) must NOT wrap the indicator
    expect(indicator.closest('.rounded-xl')).toBeNull()
    expect(indicator.className).not.toContain('border')
  })

  it('renders normal response inside assistant container once tokens arrive', () => {
    const completedMsg = makeAssistantMessage('msg-done', 'Final grounded answer.', makeCitations(1, 'Delta'))
    render(<ChatMessageBubble message={completedMsg} isStreaming={false} />)

    expect(screen.queryByTestId('generating-indicator')).not.toBeInTheDocument()
    const answerEl = screen.getByText('Final grounded answer.')
    expect(answerEl.closest('.rounded-xl')).not.toBeNull()
  })

  it('uses compact inline citation styling and supports multiple citations in historical messages', () => {
    const historicalMsg = makeAssistantMessage(
      'hist-1',
      'First claim [1] and second claim [2].',
      makeCitations(2, 'HistoryDoc'),
    )
    const { rerender } = render(<ChatMessageBubble message={historicalMsg} isStreaming={false} />)

    const badge1 = screen.getByRole('button', { name: /Citation \[1\]: HistoryDoc 1\.pdf/i })
    const badge2 = screen.getByRole('button', { name: /Citation \[2\]: HistoryDoc 2\.pdf/i })
    expect(badge1.className).toContain('text-[9.5px]')
    expect(badge1.className).toContain('px-1')
    expect(badge1.className).toContain('align-baseline')
    expect(badge1.className).toContain('text-primary')

    // Sources (2) starts collapsed; clicking [2] expands dossier
    const sourcesBtn = screen.getByRole('button', { name: /Sources \(2\)/i })
    expect(sourcesBtn).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(badge2)
    expect(sourcesBtn).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByText('HistoryDoc 2.pdf')).toBeInTheDocument()

    // Switching to another historical conversation message resets dossier to collapsed
    const otherConvMsg = makeAssistantMessage(
      'hist-2',
      'Other chat claim [1].',
      makeCitations(1, 'OtherDoc'),
    )
    rerender(<ChatMessageBubble message={otherConvMsg} isStreaming={false} />)
    const otherSourcesBtn = screen.getByRole('button', { name: /Sources \(1\)/i })
    expect(otherSourcesBtn).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText('OtherDoc 1.pdf')).not.toBeInTheDocument()
  })
})
