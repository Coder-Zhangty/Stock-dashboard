// Schedule the workspace fairly, with at most one pane per display frame. Under a
// sustained burst periodically leave a frame for the chart library's own Canvas paint.
const pending = new Set<() => void>()
const waking = new Set<() => void>()
let frame = 0
let lastPaintFrame = -1
let consecutive = 0

function draw(stamp: number) {
  frame = 0
  if (document.hidden) return
  if (!waking.size && lastPaintFrame >= 0 && stamp - lastPaintFrame < 22 && consecutive >= 2) {
    consecutive = 0
    schedule()
    return
  }
  consecutive = lastPaintFrame >= 0 && stamp - lastPaintFrame < 22 ? consecutive + 1 : 1
  lastPaintFrame = stamp
  const jobs = waking.size ? [...waking] : [...pending].slice(0, 1)
  try {
    for (const next of jobs) {
      pending.delete(next)
      waking.delete(next)
      next()
    }
  } finally {
    schedule()
  }
}

function schedule() {
  if (!frame && pending.size && !document.hidden) frame = requestAnimationFrame(draw)
}

export function queueFrame(render: () => void, wake = false) {
  pending.add(render)
  if (wake) waking.add(render)
  schedule()
}

export function cancelFrame(render: () => void) {
  pending.delete(render)
  waking.delete(render)
  if (!pending.size && frame) {
    cancelAnimationFrame(frame)
    frame = 0
  }
}
