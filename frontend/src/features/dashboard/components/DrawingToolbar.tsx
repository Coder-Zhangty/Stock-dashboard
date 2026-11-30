import { useId, useLayoutEffect, useRef, useState, type ComponentType, type MouseEvent, type ReactNode } from 'react'
import {
  Activity, ArrowDown, ArrowUp, ArrowUpRight, Brush, Check, ChevronRight, Circle, Eraser, Eye, EyeOff,
  Heart, Highlighter, LockKeyhole, LockKeyholeOpen, Magnet, MapPin, MousePointer2, MoveDiagonal,
  PencilLine, RectangleHorizontal, Ruler, Smile, Spline, Star, StickyNote, Trash2, TrendingDown, TrendingUp,
  Triangle, Type, Undo2, ZoomIn, type LucideProps,
} from 'lucide-react'
import { useI18n } from '../../../i18n/I18nProvider'
import { DRAWING_TOOLS, type DrawingTool } from '../../../lib/chartDrawings'
import './drawing-toolbar.css'

type Copy = readonly [en: string, zh: string]
type ToolIcon = ComponentType<LucideProps>
type ToolItem = { id?: DrawingTool; name: Copy; icon: ToolIcon }

export type DrawingMagnetMode = 'off' | 'weak' | 'strong'
export type DrawingCursorMode = 'crosshair' | 'dot' | 'arrow' | 'eraser'

function glyph(shape: ReactNode): ToolIcon {
  return ({ size = 21, strokeWidth = 1.4, ...props }) => (
    <svg {...props} width={size} height={size} viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth={strokeWidth} strokeLinecap="round" strokeLinejoin="round">
      {shape}
    </svg>
  )
}

const CursorGlyph = glyph(<path d="M12 2v6m0 8v6M2 12h6m8 0h6" />)
const DotGlyph = glyph(<circle cx="12" cy="12" r="2" fill="currentColor" stroke="none" />)
const TrendGlyph = glyph(<><path d="m5.4 18.6 13.2-13.2" /><circle cx="4" cy="20" r="2" /><circle cx="20" cy="4" r="2" /></>)
const RayGlyph = glyph(<><path d="m5.4 18.6 5.2-5.2m2.8-2.8 8-8" /><circle cx="4" cy="20" r="2" /><circle cx="12" cy="12" r="2" /></>)
const HorizontalGlyph = glyph(<><path d="M2 12h8m4 0h8" /><circle cx="12" cy="12" r="2" /></>)
const HorizontalRayGlyph = glyph(<><path d="M6 12h16" /><circle cx="4" cy="12" r="2" /></>)
const VerticalGlyph = glyph(<><path d="M12 2v8m0 4v8" /><circle cx="12" cy="12" r="2" /></>)
const FibGlyph = glyph(<><path d="M3 4h18M3 9h16M3 15h18M7 20h14" /><circle cx="21" cy="9" r="2" /><circle cx="5" cy="20" r="2" /></>)
const PatternGlyph = glyph(<><path d="m3.5 18 1-11m1.7-.9 10.1 5.8M5 18.6l12-5.8m2.2.6 1.3 5.4m-1.4-7.7 1.2-4.7" /><circle cx="3.5" cy="20" r="2" /><circle cx="4.5" cy="5" r="2" /><circle cx="18" cy="12" r="2" /><circle cx="21" cy="5" r="2" /><circle cx="21" cy="21" r="2" /></>)
const ProjectionGlyph = glyph(<><path d="M6 5h15M3 12h15M6 19h15m-11-9 1.5-2M7 15l1.2-1.5" /><circle cx="4" cy="5" r="2" /><circle cx="20" cy="12" r="2" /><circle cx="4" cy="19" r="2" /></>)

const groups = [
  {
    id: 'lines', name: ['Trend tools', '趋势工具'], icon: TrendGlyph,
    sections: [
      {
        name: ['Lines', '线'], items: [
          { id: 'trend', name: ['Trend line', '趋势线'], icon: TrendGlyph },
          { id: 'ray', name: ['Ray', '射线'], icon: RayGlyph },
          { id: 'infoLine', name: ['Info line', '信息线'], icon: MoveDiagonal },
          { id: 'extended', name: ['Extended line', '延长线'], icon: MoveDiagonal },
          { id: 'angle', name: ['Trend angle', '趋势角度'], icon: MoveDiagonal },
          { id: 'horizontal', name: ['Horizontal line', '水平线'], icon: HorizontalGlyph },
          { id: 'horizontalRay', name: ['Horizontal ray', '水平射线'], icon: HorizontalRayGlyph },
          { id: 'vertical', name: ['Vertical line', '垂直线'], icon: VerticalGlyph },
          { id: 'crossLine', name: ['Cross line', '横线'], icon: CursorGlyph },
        ],
      },
      {
        name: ['Channels', '通道'], items: [
          { id: 'channel', name: ['Parallel channel', '平行通道'], icon: Spline },
          { id: 'regressionTrend', name: ['Regression trend', '回归趋势'], icon: Spline },
          { id: 'flatChannel', name: ['Flat top/bottom', '平顶/平底'], icon: Spline },
          { id: 'disjointChannel', name: ['Disjoint channel', '不相交通道'], icon: Spline },
        ],
      },
      {
        name: ['Pitchforks', '分叉线'], items: [
          { id: 'pitchfork', name: ['Pitchfork', '分叉线'], icon: Spline },
          { name: ['Schiff pitchfork', '希夫干草叉'], icon: Spline },
          { name: ['Modified Schiff pitchfork', '改良希夫干草叉'], icon: Spline },
          { name: ['Inside pitchfork', '内部分叉线'], icon: Spline },
        ],
      },
    ],
  },
  {
    id: 'fibonacci', name: ['Gann and Fibonacci tools', '江恩和斐波那契工具'], icon: FibGlyph,
    sections: [
      {
        name: ['Fibonacci', '斐波那契'], items: [
          { id: 'fibonacci', name: ['Fib retracement', '斐波那契回撤'], icon: FibGlyph },
          { id: 'fibExtension', name: ['Trend-based Fib extension', '斐波那契趋势扩展'], icon: TrendingUp },
          { id: 'fibChannel', name: ['Fib channel', '斐波那契通道'], icon: Spline },
          { id: 'fibTime', name: ['Fib time zone', '斐波那契时区'], icon: Activity },
          { id: 'fibFan', name: ['Fib speed resistance fan', '斐波那契速度阻力扇'], icon: Spline },
          { name: ['Trend-based Fib time', '斐波那契趋势时间'], icon: Activity },
          { name: ['Fib circles', '斐波那契圈'], icon: Circle },
          { name: ['Fib spiral', '斐波那契螺旋'], icon: Spline },
          { name: ['Fib speed resistance arcs', '斐波那契速度阻力弧'], icon: Spline },
          { name: ['Fib wedge', '斐波那契楔形'], icon: Spline },
          { name: ['Pitchfan', '倾斜扇形'], icon: Spline },
        ],
      },
      {
        name: ['Gann', '江恩'], items: [
          { id: 'gannBox', name: ['Gann box', '江恩箱'], icon: RectangleHorizontal },
          { name: ['Gann square fixed', '固定江恩正方'], icon: RectangleHorizontal },
          { name: ['Gann square', '江恩正方'], icon: RectangleHorizontal },
          { id: 'gannFan', name: ['Gann fan', '江恩扇'], icon: Spline },
        ],
      },
    ],
  },
  {
    id: 'patterns', name: ['Patterns', '形态'], icon: PatternGlyph,
    sections: [
      {
        name: ['Chart patterns', '图表形态'], items: [
          { id: 'xabcd', name: ['XABCD pattern', 'XABCD形态'], icon: PatternGlyph },
          { name: ['Cypher pattern', '赛福形态'], icon: PatternGlyph },
          { id: 'headShoulders', name: ['Head and shoulders pattern', '头肩形态'], icon: Activity },
          { id: 'abcd', name: ['ABCD pattern', 'ABCD形态'], icon: Spline },
          { name: ['Triangle pattern', '三角形态'], icon: Triangle },
          { name: ['Three drives pattern', '三驱形态'], icon: PatternGlyph },
        ],
      },
      {
        name: ['Elliott waves', '艾略特波浪'], items: [
          { id: 'elliottImpulse', name: ['Elliott impulse wave (12345)', '艾略特脉冲波（1·2·3·4·5）'], icon: Activity },
          { id: 'elliottCorrection', name: ['Elliott correction wave (ABC)', '艾略特修正浪（A·B·C）'], icon: Activity },
          { name: ['Elliott triangle wave (ABCDE)', '艾略特三角波（A·B·C·D·E）'], icon: Activity },
          { name: ['Elliott double combo wave (WXY)', '艾略特双重组合浪（W·X·Y）'], icon: Activity },
          { name: ['Elliott triple combo wave (WXYXZ)', '艾略特三重组合浪（W·X·Y·X·Z）'], icon: Activity },
        ],
      },
      {
        name: ['Cycles', '循环'], items: [
          { name: ['Cyclic lines', '循环线'], icon: Activity },
          { name: ['Time cycles', '时间循环'], icon: Activity },
          { name: ['Sine line', '正弦线'], icon: Activity },
        ],
      },
    ],
  },
  {
    id: 'projection', name: ['Forecasting and measurement tools', '预测和测量工具'], icon: ProjectionGlyph,
    sections: [
      {
        name: ['Projection', '预测'], items: [
          { id: 'long', name: ['Long position', '多头仓位'], icon: ProjectionGlyph },
          { id: 'short', name: ['Short position', '空头仓位'], icon: TrendingDown },
          { id: 'forecast', name: ['Forecast', '仓位预测'], icon: TrendingUp },
          { name: ['Bars pattern', 'K线形态'], icon: Activity },
          { name: ['Ghost feed', '模拟K线'], icon: Activity },
          { name: ['Sector', '扇形'], icon: Spline },
        ],
      },
      {
        name: ['Volume-based', '基于成交量'], items: [
          { id: 'anchoredVwap', name: ['Anchored VWAP', '锚定VWAP'], icon: Activity },
          { name: ['Fixed range volume profile', '固定范围成交量分布图'], icon: Activity },
          { name: ['Anchored volume profile', '锚定成交量分布图'], icon: Activity },
        ],
      },
      {
        name: ['Measurement', '测量'], items: [
          { id: 'priceRange', name: ['Price range', '价格范围'], icon: Ruler },
          { id: 'dateRange', name: ['Date range', '日期范围'], icon: Ruler },
          { id: 'datePriceRange', name: ['Date and price range', '日期和价格范围'], icon: Ruler },
          { id: 'rectangleRange', name: ['Rectangle range', '矩形区间'], icon: RectangleHorizontal },
        ],
      },
    ],
  },
  {
    id: 'shapes', name: ['Geometric shapes', '几何形状'], icon: Brush,
    sections: [
      {
        name: ['Brushes', '笔刷'], items: [
          { id: 'brush', name: ['Brush', '笔刷'], icon: Brush },
          { id: 'highlighter', name: ['Highlighter', '荧光笔'], icon: Highlighter },
        ],
      },
      {
        name: ['Arrows', '箭头'], items: [
          { name: ['Arrow marker', '箭头标记'], icon: ArrowUpRight },
          { id: 'arrow', name: ['Arrow', '箭头'], icon: ArrowUpRight },
          { id: 'arrowUp', name: ['Arrow mark up', '向上箭头'], icon: ArrowUp },
          { id: 'arrowDown', name: ['Arrow mark down', '向下箭头'], icon: ArrowDown },
        ],
      },
      {
        name: ['Shapes', '形状'], items: [
          { id: 'rectangle', name: ['Rectangle', '矩形'], icon: RectangleHorizontal },
          { name: ['Rotated rectangle', '旋转矩形'], icon: RectangleHorizontal },
          { id: 'path', name: ['Path', '路径'], icon: Spline },
          { id: 'circle', name: ['Circle', '圆'], icon: Circle },
          { id: 'ellipse', name: ['Ellipse', '椭圆'], icon: Circle },
          { name: ['Polyline', '折线'], icon: Activity },
          { id: 'triangle', name: ['Triangle', '三角形'], icon: Triangle },
          { name: ['Arc', '弧形'], icon: Spline },
          { name: ['Curve', '曲线'], icon: Spline },
          { name: ['Double curve', '双曲线'], icon: Spline },
        ],
      },
    ],
  },
  {
    id: 'text', name: ['Annotation tools', '注释工具'], icon: Type,
    sections: [
      {
        name: ['Text and notes', '文本和笔记'], items: [
          { id: 'text', name: ['Text', '文字'], icon: Type },
          { id: 'note', name: ['Note', '笔记'], icon: StickyNote },
          { name: ['Price note', '价格笔记'], icon: StickyNote },
          { name: ['Pin', '置顶'], icon: MapPin },
          { name: ['Table', '表格'], icon: RectangleHorizontal },
          { name: ['Callout', '标注'], icon: StickyNote },
          { name: ['Comment', '评论'], icon: StickyNote },
          { id: 'priceLabel', name: ['Price label', '价格标签'], icon: MapPin },
          { name: ['Signpost', '指示牌'], icon: MapPin },
          { name: ['Flag mark', '旗标'], icon: MapPin },
        ],
      },
      {
        name: ['Content', '内容'], items: [
          { name: ['Image', '图片'], icon: RectangleHorizontal },
          { name: ['Post', '帖子'], icon: StickyNote },
          { name: ['Idea', '观点'], icon: StickyNote },
        ],
      },
    ],
  },
  {
    id: 'icons', name: ['Icons', '图标'], icon: Smile,
    sections: [
      {
        name: ['Icons', '图标'], items: [
          { id: 'icon', name: ['Icon', '图标'], icon: Smile },
          { id: 'marker', name: ['Signal marker', '信号标记'], icon: MapPin },
          { name: ['Emojis', '表情符号'], icon: Heart },
          { name: ['Stickers', '贴纸'], icon: Star },
        ],
      },
    ],
  },
] as const satisfies readonly {
  id: string
  name: Copy
  icon: ToolIcon
  sections: readonly { name: Copy; items: readonly ToolItem[] }[]
}[]

export type DrawingToolbarGroup = typeof groups[number]['id']

export interface DrawingToolbarProps {
  tool: DrawingTool | null
  onToolChange: (tool: DrawingTool | null) => void
  cursorMode?: DrawingCursorMode
  onCursorModeChange?: (mode: DrawingCursorMode) => void
  disabled?: boolean
  magnetMode: DrawingMagnetMode
  onMagnetModeChange: (mode: DrawingMagnetMode) => void
  stayInDrawingMode: boolean
  onStayInDrawingModeChange: (enabled: boolean) => void
  locked: boolean
  onLockedChange: (locked: boolean) => void
  hidden: boolean
  onHiddenChange: (hidden: boolean) => void
  hiddenGroups?: Partial<Record<DrawingToolbarGroup, boolean>>
  onGroupVisibilityChange?: (group: DrawingToolbarGroup, hidden: boolean) => void
  measuring?: boolean
  onMeasure?: () => void
  zooming?: boolean
  onZoom?: () => void
  drawingCount: number
  removing?: boolean
  onRemoveLast?: () => void
  onRemoveAll: () => void
}

type Flyout = 'cursor' | DrawingToolbarGroup | 'magnet' | 'lock' | 'visibility' | 'remove'
const favoritesKey = 'trade-dashboard:drawing-toolbar:favorites'
const catalog = new Map<DrawingTool, ToolItem & { group: DrawingToolbarGroup }>()
for (const { id: group, sections } of groups) {
  for (const section of sections) {
    const items: readonly ToolItem[] = section.items
    for (const item of items) {
      if (isDrawingTool(item.id)) catalog.set(item.id, { ...item, group })
    }
  }
}

export function drawingToolbarGroup(tool: DrawingTool): DrawingToolbarGroup | undefined {
  return catalog.get(tool)?.group
}

function isDrawingTool(id: string | undefined): id is DrawingTool {
  return id !== undefined && Object.hasOwn(DRAWING_TOOLS, id)
}

function readFavorites(): DrawingTool[] {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(favoritesKey) ?? '[]')
    return Array.isArray(saved)
      ? [...new Set(saved.filter((item): item is DrawingTool => typeof item === 'string' && isDrawingTool(item) && catalog.has(item)))]
      : []
  } catch {
    return []
  }
}

const magnetOptions = [
  { id: 'off', name: ['Magnet off', '关闭磁吸'] },
  { id: 'weak', name: ['Weak magnet', '弱磁铁'] },
  { id: 'strong', name: ['Strong magnet', '强磁铁'] },
] as const

const cursorOptions = {
  crosshair: { name: ['Cross', '十字线'], icon: CursorGlyph },
  dot: { name: ['Dot', '圆点'], icon: DotGlyph },
  arrow: { name: ['Arrow', '箭头'], icon: MousePointer2 },
  eraser: { name: ['Eraser', '橡皮擦'], icon: Eraser },
} as const satisfies Record<DrawingCursorMode, { name: Copy; icon: ToolIcon }>
const cursorModes = ['crosshair', 'dot', 'arrow', 'highlighter', 'eraser'] as const

export function DrawingToolbar({
  tool, onToolChange, cursorMode = 'crosshair', onCursorModeChange, disabled, magnetMode, onMagnetModeChange, stayInDrawingMode, onStayInDrawingModeChange,
  locked, onLockedChange, hidden, onHiddenChange, hiddenGroups, onGroupVisibilityChange, drawingCount,
  measuring, onMeasure, zooming, onZoom, removing, onRemoveLast, onRemoveAll,
}: DrawingToolbarProps) {
  const { locale, t, formatNumber } = useI18n()
  const [open, setOpen] = useState<{ kind: Flyout; trigger: HTMLButtonElement } | null>(null)
  const [lastTool, setLastTool] = useState<Partial<Record<DrawingToolbarGroup, DrawingTool>>>({})
  const [favorites, setFavorites] = useState(readFavorites)
  const lastMagnetMode = useRef<Exclude<DrawingMagnetMode, 'off'>>('weak')
  const root = useRef<HTMLElement>(null)
  const flyout = useRef<HTMLDivElement>(null)
  const flyoutId = useId()
  const text = ([en, zh]: Copy) => locale === 'zh-CN' ? zh : en
  const toolName = (item: ToolItem) => {
    if (!item.id || locale === 'zh-CN' || locale === 'en-US') return text(item.name)
    const key = `chart.${item.id}`
    const translated = t(key)
    return translated === key ? text(item.name) : translated
  }

  useLayoutEffect(() => {
    const menu = flyout.current
    const toolbar = root.current
    if (!open || !menu || !toolbar) return
    const { trigger } = open
    if (typeof menu.showPopover === 'function' && !menu.matches(':popover-open')) menu.showPopover()

    function placeMenu() {
      if (!menu || !toolbar) return
      const rail = toolbar.getBoundingClientRect()
      const anchor = trigger.getBoundingClientRect()
      if (anchor.bottom <= rail.top || anchor.top >= rail.bottom) {
        setOpen(null)
        return
      }
      const viewportHeight = document.documentElement.clientHeight
      const viewportWidth = document.documentElement.clientWidth
      const viewportBottom = viewportHeight - 8
      menu.style.maxHeight = `${Math.max(0, viewportBottom - rail.top)}px`
      const left = Math.min(rail.right + 1, viewportWidth - menu.offsetWidth - 8)
      menu.style.left = `${Math.max(8, left)}px`
      menu.style.top = `${Math.max(rail.top, Math.min(anchor.top, viewportBottom - menu.offsetHeight))}px`
    }

    function closeOutside(event: Event) {
      if (event.target instanceof Node && !toolbar?.contains(event.target)) setOpen(null)
    }

    function closeOnEscape(event: KeyboardEvent) {
      if (event.key !== 'Escape') return
      event.preventDefault()
      event.stopPropagation()
      setOpen(null)
      trigger.focus()
    }

    placeMenu()
    const firstAction = menu.querySelector<HTMLButtonElement>('button:not(:disabled)') ?? menu
    firstAction.focus({ preventScroll: true })
    window.addEventListener('resize', placeMenu)
    window.addEventListener('scroll', placeMenu, true)
    document.addEventListener('pointerdown', closeOutside, true)
    document.addEventListener('focusin', closeOutside, true)
    document.addEventListener('keydown', closeOnEscape, true)
    return () => {
      window.removeEventListener('resize', placeMenu)
      window.removeEventListener('scroll', placeMenu, true)
      document.removeEventListener('pointerdown', closeOutside, true)
      document.removeEventListener('focusin', closeOutside, true)
      document.removeEventListener('keydown', closeOnEscape, true)
    }
  }, [open])

  function showFlyout(kind: Flyout, event: MouseEvent<HTMLButtonElement>) {
    setOpen(open?.kind === kind ? null : { kind, trigger: event.currentTarget })
  }

  function closeFlyout() {
    open?.trigger.focus({ preventScroll: true })
    setOpen(null)
  }

  function selectTool(next: DrawingTool | null) {
    const group = next ? drawingToolbarGroup(next) : undefined
    if (next && (disabled || group && hiddenGroups?.[group])) return
    if (group && next) setLastTool((previous) => ({ ...previous, [group]: next }))
    onToolChange(next)
    closeFlyout()
  }

  function chooseMagnetMode(next: DrawingMagnetMode) {
    if (next !== 'off') lastMagnetMode.current = next
    else if (magnetMode !== 'off') lastMagnetMode.current = magnetMode
    onMagnetModeChange(next)
    closeFlyout()
  }

  function toggleFavorite(id: DrawingTool) {
    const updated = favorites.includes(id) ? favorites.filter((item) => item !== id) : [...favorites, id]
    setFavorites(updated)
    try {
      localStorage.setItem(favoritesKey, JSON.stringify(updated))
    } catch {
      // The shortcut still works for this session when storage is unavailable.
    }
  }

  const unsupported = text(['Unavailable in this workspace', '当前工作区不可用'])
  function unavailableOption(name: Copy, Icon: ToolIcon) {
    return (
      <button className="drawing-toolbar-option" type="button" disabled>
        <Icon size={18} strokeWidth={1.5} aria-hidden />
        <span>{text(name)}<small>{unsupported}</small></span>
      </button>
    )
  }

  function chevron(kind: Flyout, label: string) {
    return (
      <button type="button" className="drawing-toolbar-chevron"
        aria-label={label} title={label} aria-expanded={open?.kind === kind}
        aria-controls={open?.kind === kind ? flyoutId : undefined} onClick={(event) => showFlyout(kind, event)}>
        <ChevronRight size={13} strokeWidth={1.5} aria-hidden />
      </button>
    )
  }

  const group = groups.find(({ id }) => id === open?.kind)
  const visibilityTitle = text(['Visibility options', '隐藏选项'])
  const removeTitle = text(['Remove options', '移除选项'])
  const magnetTitle = text(['Magnet options', '磁铁'])
  const magnetLabel = text(magnetOptions.find(({ id }) => id === magnetMode)!.name)
  const keepDrawing = text(['Keep drawing', '保持绘图模式'])
  const lockDrawings = text(['Lock drawings', '锁定绘图'])
  const LockIcon = locked ? LockKeyhole : LockKeyholeOpen
  const HideIcon = hidden ? EyeOff : Eye
  const removeDisabled = !drawingCount || removing
  const cursorActive = !tool && !measuring && !zooming
  const CursorIcon = cursorOptions[cursorMode].icon
  const utilityButtons = [
    { name: ['Measure', '测量'], icon: Ruler, active: measuring, action: onMeasure },
    { name: ['Zoom in', '放大'], icon: ZoomIn, active: zooming, action: onZoom },
  ] satisfies { name: Copy; icon: ToolIcon; active?: boolean; action?: () => void }[]

  return (
    <nav className="drawing-toolbar" aria-label={t('workspace.drawingTools')} ref={root}>
      <div className="drawing-toolbar-scroll">
        <div className="drawing-toolbar-split">
          <button type="button" className="drawing-toolbar-button" onClick={() => selectTool(null)}
            aria-label={text(cursorOptions[cursorMode].name)} title={text(cursorOptions[cursorMode].name)} aria-pressed={cursorActive}>
            <CursorIcon size={21} strokeWidth={1.4} aria-hidden />
          </button>
          {chevron('cursor', text(['Cursors', '光标']))}
        </div>

        {groups.map(({ id, name, sections, icon: GroupIcon }) => {
          const items: readonly ToolItem[] = sections.flatMap(({ items }) => Array.from<ToolItem>(items))
          const selected = items.find((item) => item.id === tool)
          const representative = selected ?? items.find((item) => lastTool[id] && item.id === lastTool[id]) ?? items[0]
          const Icon = selected || lastTool[id] ? representative.icon : GroupIcon
          const label = toolName(representative)
          return (
            <div className="drawing-toolbar-split" key={id}>
              <button type="button" className="drawing-toolbar-button"
                aria-pressed={!!selected}
                aria-label={label} title={label} disabled={disabled || hiddenGroups?.[id]}
                onClick={(event) => {
                  if (isDrawingTool(representative.id)) selectTool(representative.id)
                  else showFlyout(id, event)
                }}>
                <Icon size={21} strokeWidth={1.4} aria-hidden />
              </button>
              {chevron(id, text(name))}
            </div>
          )
        })}

        <div className="drawing-toolbar-divider" />
        {utilityButtons.map(({ name, icon: Icon, active, action }) => (
          <div className="drawing-toolbar-split" key={name[0]} title={action ? undefined : unsupported}>
            <button type="button" className="drawing-toolbar-button" aria-label={text(name)}
              title={action ? text(name) : `${text(name)} — ${unsupported}`}
              aria-pressed={action ? !!active : undefined}
              disabled={disabled || !action} onClick={() => { action?.(); closeFlyout() }}>
              <Icon size={21} strokeWidth={1.4} aria-hidden />
            </button>
          </div>
        ))}

        <div className="drawing-toolbar-divider" />
        <div className="drawing-toolbar-split">
          <button type="button" className="drawing-toolbar-button" aria-pressed={magnetMode !== 'off'}
            aria-label={magnetLabel} title={magnetLabel}
            onClick={() => chooseMagnetMode(magnetMode === 'off' ? lastMagnetMode.current : 'off')}>
            <Magnet size={21} strokeWidth={1.4} aria-hidden />
          </button>
          {chevron('magnet', magnetTitle)}
        </div>
        <div className="drawing-toolbar-split">
          <button type="button" className="drawing-toolbar-button" aria-pressed={stayInDrawingMode}
            aria-label={keepDrawing} title={keepDrawing} onClick={() => {
              onStayInDrawingModeChange(!stayInDrawingMode)
              closeFlyout()
            }}>
            <PencilLine size={20} strokeWidth={1.4} aria-hidden />
          </button>
        </div>
        <div className="drawing-toolbar-split">
          <button type="button" className="drawing-toolbar-button" aria-pressed={locked}
            aria-label={lockDrawings} title={lockDrawings} onClick={() => {
              onLockedChange(!locked)
              closeFlyout()
            }}>
            <LockIcon size={20} strokeWidth={1.4} aria-hidden />
          </button>
          {chevron('lock', text(['Lock options', '锁定选项']))}
        </div>
        <div className="drawing-toolbar-split">
          <button type="button" className="drawing-toolbar-button" aria-pressed={hidden}
            aria-label={t('workspace.hideDrawings')} title={t('workspace.hideDrawings')} onClick={() => {
              onHiddenChange(!hidden)
              closeFlyout()
            }}>
            <HideIcon size={21} strokeWidth={1.4} aria-hidden />
          </button>
          {chevron('visibility', visibilityTitle)}
        </div>

        <div className="drawing-toolbar-divider" />
        <div className="drawing-toolbar-split">
          <button type="button" className="drawing-toolbar-button" aria-label={removeTitle} title={removeTitle}
            aria-expanded={open?.kind === 'remove'} aria-controls={open?.kind === 'remove' ? flyoutId : undefined}
            onClick={(event) => showFlyout('remove', event)}>
            <Trash2 size={20} strokeWidth={1.4} aria-hidden />
          </button>
          {chevron('remove', text(['Open remove options', '展开移除选项']))}
        </div>
      </div>

      {!!favorites.length && (
        <div className="drawing-toolbar-favorites" role="group" aria-label={text(['Favorite drawing tools', '收藏的绘图工具'])}>
          {favorites.map((id) => {
            const item = catalog.get(id)!
            const Icon = item.icon
            return (
              <button type="button" className="drawing-toolbar-button" key={id} disabled={disabled || hiddenGroups?.[item.group]}
                aria-label={toolName(item)} title={toolName(item)} aria-pressed={tool === id}
                onClick={() => selectTool(id)}>
                <Icon size={19} strokeWidth={1.5} aria-hidden />
              </button>
            )
          })}
        </div>
      )}

      {open && (
        <div className="drawing-toolbar-flyout" id={flyoutId} ref={flyout} popover="manual" tabIndex={-1}
          role="group" aria-label={open.trigger.getAttribute('aria-label') ?? t('workspace.drawingTools')}>
          {group?.sections.map(({ name, items }) => {
            const entries: readonly ToolItem[] = items
            return (
              <section key={name[0]} className="drawing-toolbar-section" aria-label={text(name)}>
                <h3>{text(name)}</h3>
                {entries.map((item) => {
                  const { id, icon: Icon } = item
                  const available = isDrawingTool(id)
                  const favorite = available && favorites.includes(id)
                  const label = toolName(item)
                  const starLabel = favorite ? text(['Remove from favorites', '取消收藏']) : text(['Add to favorites', '加入收藏'])
                  return (
                    <div className="drawing-toolbar-menu-row" key={id ?? item.name[0]}>
                      <button className="drawing-toolbar-option" type="button" disabled={!available || disabled || hiddenGroups?.[group.id]}
                        aria-pressed={available ? tool === id : undefined}
                        onClick={() => { if (available) selectTool(id) }}>
                        <Icon size={18} strokeWidth={1.5} aria-hidden />
                        <span>{label}{!available && <small>{unsupported}</small>}</span>
                      </button>
                      {available && (
                        <button className="drawing-toolbar-star" type="button" aria-pressed={favorite}
                          aria-label={`${starLabel}: ${label}`} title={starLabel} onClick={() => toggleFavorite(id)}>
                          <Star size={16} strokeWidth={1.5} aria-hidden />
                        </button>
                      )}
                    </div>
                  )
                })}
              </section>
            )
          })}

          {open.kind === 'cursor' && cursorModes.map((mode) => {
            if (mode === 'highlighter') {
              return <div key={mode}>{unavailableOption(['Highlighter', '荧光笔'], Highlighter)}</div>
            }
            const { name, icon: Icon } = cursorOptions[mode]
            const active = cursorMode === mode
            const unavailable = !active && !onCursorModeChange
            return (
              <button key={mode} className="drawing-toolbar-option" type="button" aria-pressed={active}
                disabled={unavailable} onClick={() => { onCursorModeChange?.(mode); selectTool(null) }}>
                <Icon size={18} strokeWidth={1.5} aria-hidden />
                <span>{text(name)}{unavailable && <small>{unsupported}</small>}</span>
                {active && <Check size={16} aria-hidden />}
              </button>
            )
          })}
          {open.kind === 'magnet' && (
            <>
              {magnetOptions.map(({ id, name }) => (
                <button key={id} className="drawing-toolbar-option" type="button" aria-pressed={magnetMode === id}
                  onClick={() => chooseMagnetMode(id)}>
                  <Magnet size={18} aria-hidden /> <span>{text(name)}</span>
                  {magnetMode === id && <Check size={16} aria-hidden />}
                </button>
              ))}
              {unavailableOption(['Snap to indicators', '吸附到指标'], Magnet)}
            </>
          )}
          {open.kind === 'lock' && (
            <>
              <button className="drawing-toolbar-option" type="button" aria-pressed={locked}
                onClick={() => { onLockedChange(!locked); closeFlyout() }}>
                <LockIcon size={18} aria-hidden /> <span>{lockDrawings}</span>
                {locked && <Check size={16} aria-hidden />}
              </button>
              {unavailableOption(['Lock indicators', '锁定指标'], LockKeyhole)}
              {unavailableOption(['Lock all', '锁定所有'], LockKeyhole)}
            </>
          )}
          {open.kind === 'visibility' && (
            <>
              <button className="drawing-toolbar-option" type="button" aria-pressed={hidden}
                onClick={() => { onHiddenChange(!hidden); closeFlyout() }}>
                <HideIcon size={18} aria-hidden /> <span>{t('workspace.hideDrawings')}</span>
                {hidden && <Check size={16} aria-hidden />}
              </button>
              {unavailableOption(['Hide indicators', '隐藏指标'], EyeOff)}
              {unavailableOption(['Hide positions and orders', '隐藏仓位和订单'], EyeOff)}
              {unavailableOption(['Hide all', '隐藏所有'], EyeOff)}
              {onGroupVisibilityChange && (
                <section className="drawing-toolbar-section" aria-label={text(['Hide drawing groups', '隐藏绘图分组'])}>
                  <h3>{text(['Hide drawing groups', '隐藏绘图分组'])}</h3>
                  {groups.map(({ id, name, icon: Icon }) => (
                    <button className="drawing-toolbar-option" key={id} type="button"
                      aria-pressed={!!hiddenGroups?.[id]} onClick={() => onGroupVisibilityChange(id, !hiddenGroups?.[id])}>
                      <Icon size={18} aria-hidden /> <span>{text(name)}</span>
                      {hiddenGroups?.[id] && <Check size={16} aria-hidden />}
                    </button>
                  ))}
                </section>
              )}
            </>
          )}
          {open.kind === 'remove' && (
            <>
              {onRemoveLast && (
                <button className="drawing-toolbar-option" type="button" disabled={removeDisabled}
                  onClick={() => { onRemoveLast(); closeFlyout() }}>
                  <Undo2 size={18} aria-hidden /> <span>{t('chart.undo')}</span>
                </button>
              )}
              <button className="drawing-toolbar-option drawing-toolbar-destructive" type="button" disabled={removeDisabled}
                onClick={() => { onRemoveAll(); closeFlyout() }}>
                <Trash2 size={18} aria-hidden /> <span>{text(['Remove all drawings', '移除所有绘图'])}</span>
                <small>{formatNumber(drawingCount)}</small>
              </button>
              {unavailableOption(['Remove indicators', '移除指标'], Trash2)}
              {unavailableOption(['Remove drawings and indicators', '移除绘图和指标'], Trash2)}
            </>
          )}
        </div>
      )}
    </nav>
  )
}
