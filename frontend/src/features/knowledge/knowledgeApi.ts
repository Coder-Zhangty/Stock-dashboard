import { requestJson } from '../../services/api'
import type { KnowledgeCard } from './contracts'

export const KNOWLEDGE_CARDS_API = '/api/v1/knowledge/cards'

export function requestKnowledgeCard(id: string, signal: AbortSignal) {
  return requestJson<KnowledgeCard>(`${KNOWLEDGE_CARDS_API}/${encodeURIComponent(id)}`, { signal, cache: 'no-store' })
}
