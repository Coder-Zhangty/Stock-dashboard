import type { IndicatorManifest } from '../../types/indicator'

export const normalizeIndicatorQuery = (text: string) => text.normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]/gu, '')

function acronym(text: string) {
  return text.split(/[\s/_-]+/).map((word) => word[0]).join('')
}

type SearchEntry = { entry: IndicatorManifest; name: string; fields: string[]; keywords: string[] }
type Prefix = { next: Map<string, Prefix>; scores: Map<SearchEntry, number> }
type SearchIndex = { entries: SearchEntry[]; prefixes: Prefix }
const prefix = (): Prefix => ({ next: new Map(), scores: new Map() })

export function indexIndicators(entries: IndicatorManifest[], chinese: boolean): SearchIndex {
  const indexed = entries.map((entry) => {
    const name = chinese ? entry.name : entry.name_en
    const names = [entry.name, entry.name_en, entry.short_name ?? '', entry.indicator_id,
      acronym(entry.name_en), ...entry.aliases ?? []].filter(Boolean).map(normalizeIndicatorQuery)
    return {
      entry, name,
      fields: [...new Set(names)],
      keywords: [entry.category ?? '', entry.subcategory ?? '', entry.description ?? '', entry.description_en ?? '',
        ...entry.tags ?? []].map(normalizeIndicatorQuery).filter(Boolean),
    }
  })
  const prefixes = prefix()
  for (const item of indexed) {
    for (const field of item.fields) {
      let node = prefixes, length = 0
      for (const char of field) {
        let next = node.next.get(char)
        if (!next) { next = prefix(); node.next.set(char, next) }
        node = next
        length += char.length
        const score = length === field.length ? 130 : 90 - Math.min(15, field.length - length)
        if (score > (node.scores.get(item) ?? 0)) node.scores.set(item, score)
      }
    }
  }
  return { entries: indexed, prefixes }
}

function orderedMatch(text: string, query: string) {
  let tail = 0
  let first = -1
  for (const character of query) {
    const index = text.indexOf(character, tail)
    if (index < 0) return 0
    if (first < 0) first = index
    tail = index + 1
  }
  return tail - first <= query.length + Math.max(5, query.length) ? Math.max(1, 26 - (tail - first - query.length) * 3) : 0
}

export function rankedIndicators(index: SearchIndex, input: string, popular: string[] = [], entries = index.entries) {
  const query = normalizeIndicatorQuery(input)
  if (!query) return entries
  let node: Prefix | undefined = index.prefixes
  for (const char of query) node = node?.next.get(char)
  const tokens = input.trim().split(/\s+/).map(normalizeIndicatorQuery).filter(Boolean)
  const ranks = new Map(popular.map((id, i) => [id, i]))
  const found = []
  for (const item of entries) {
    let score = node?.scores.get(item) ?? 0
    if (!score) {
      for (const key of item.fields) {
        if (key.includes(query)) score = Math.max(score, 64 - Math.min(15, key.indexOf(query)))
        else if (query.length >= 2) score = Math.max(score, orderedMatch(key, query))
      }
      if (score < 30 && item.keywords.some((key) => key.includes(query))) score = 32
      if (tokens.length > 1 && tokens.every((token) => [...item.fields, ...item.keywords].some((key) => key.includes(token)))) {
        score = Math.max(score, 54)
      }
    }
    if (score > 0) found.push({ item, score })
  }
  return found.sort((a, b) => b.score - a.score
    || (ranks.get(a.item.entry.indicator_id) ?? 500) - (ranks.get(b.item.entry.indicator_id) ?? 500)
    || a.item.name.localeCompare(b.item.name)).map(({ item }) => item)
}
