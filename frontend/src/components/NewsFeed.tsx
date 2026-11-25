import { useRef, useCallback } from 'react'
import { ArrowUpRight, Newspaper } from 'lucide-react'
import type { NewsItem } from '../types'
import { useI18n } from '../i18n/I18nProvider'
import { SkeletonNewsList } from './common/Skeleton'

interface Props {
  data: NewsItem[]
  loading: boolean
  loadingMore?: boolean
  hasMore?: boolean
  onLoadMore?: () => void
  onSelectArticle?: (item: NewsItem) => void
}

export default function NewsFeed({ data, loading, loadingMore, hasMore, onLoadMore, onSelectArticle }: Props) {
  const { t } = useI18n()
  const scrollRef = useRef<HTMLDivElement>(null)

  const sourceNames: Record<string, string> = {
    sina: t('dashboard.news.source.sina'),
    eastmoney: t('dashboard.news.source.eastmoney'),
    cls: t('dashboard.news.source.cls'),
  }

  const handleScroll = useCallback(() => {
    const el = scrollRef.current
    if (!el || !onLoadMore || !hasMore || loadingMore) return
    if (el.scrollHeight - el.scrollTop - el.clientHeight < 100) {
      onLoadMore()
    }
  }, [onLoadMore, hasMore, loadingMore])

  if (loading) {
    return <div className="terminal-news-feed"><SkeletonNewsList count={6} /></div>
  }
  return (
    <div ref={scrollRef} onScroll={handleScroll} className="terminal-news-feed">
      {!data.length && <div className="terminal-empty"><Newspaper size={23} aria-hidden="true" />{t('terminal.noNews')}</div>}
      {data.map((item) => (
        <a
          key={item.id}
          href={item.url || '#'}
          target="_blank"
          rel="noopener noreferrer"
          onClick={(e) => {
            if (onSelectArticle) {
              e.preventDefault()
              onSelectArticle(item)
            }
          }}
          className="terminal-news-item"
        >
          <div className="terminal-news-meta">
            <span className="terminal-news-source" data-source={item.source}>{sourceNames[item.source] || item.source}</span>
            <time>{item.published_at.replace('T', ' ').slice(0, 16)}</time>
          </div>
          <div className="flex items-start gap-2">
            <p className="line-clamp-2">{item.title}</p>
            <ArrowUpRight size={14} className="ml-auto shrink-0" aria-hidden="true" />
          </div>
        </a>
      ))}
      {loadingMore && (
        <div className="py-3 flex justify-center">
          <span className="text-xs text-text-secondary">{t('dashboard.news.loadingMore')}</span>
        </div>
      )}
      {!hasMore && data.length > 0 && (
        <div className="py-3 flex justify-center">
          <span className="text-[10px] text-text-secondary">{t('dashboard.news.noMore')}</span>
        </div>
      )}
    </div>
  )
}
