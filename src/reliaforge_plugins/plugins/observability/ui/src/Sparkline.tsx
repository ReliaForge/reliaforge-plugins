import type { MetricSeriesPoint } from "./types"

interface SparklineProps {
  points: MetricSeriesPoint[]
  label: string
  minLabel: string
  maxLabel: string
}

export function MetricSparkline({ points, label, minLabel, maxLabel }: SparklineProps) {
  if (points.length === 0) {
    return (
      <div className="flex h-14 items-center justify-center rounded border border-dashed border-line bg-canvas text-[11px] text-muted">
        —
      </div>
    )
  }

  const values = points.map((p) => p.value)
  const minVal = Math.min(...values)
  const maxVal = Math.max(...values)
  const span = maxVal - minVal || 1
  const width = 240
  const height = 56
  const padY = 6

  const coords = points.map((point, index) => {
    const x = points.length === 1 ? width / 2 : (index / (points.length - 1)) * width
    const normalized = (point.value - minVal) / span
    const y = height - padY - normalized * (height - padY * 2)
    return `${x.toFixed(1)},${y.toFixed(1)}`
  })

  const areaPoints = `0,${height} ${coords.join(" ")} ${width},${height}`

  return (
    <div className="space-y-1.5">
      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="h-14 w-full overflow-visible rounded border border-line bg-canvas/70"
        role="img"
        aria-label={label}
      >
        <polygon points={areaPoints} fill="rgb(var(--accent) / 0.14)" />
        <polyline
          fill="none"
          stroke="rgb(var(--accent))"
          strokeWidth="1.75"
          strokeLinejoin="round"
          strokeLinecap="round"
          points={coords.join(" ")}
        />
      </svg>
      <div className="flex items-center justify-between text-[11px] text-muted tabular-nums">
        <span>
          {minLabel}: {minVal.toFixed(2)}
        </span>
        <span>
          {maxLabel}: {maxVal.toFixed(2)}
        </span>
      </div>
    </div>
  )
}
