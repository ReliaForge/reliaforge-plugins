interface RrdSparklineProps {
  label: string
  values: number[]
  unit: string
  precision?: number
}

export function RrdSparkline({ label, values, unit, precision = 1 }: RrdSparklineProps) {
  const latest = values.length > 0 ? values[values.length - 1] : null

  if (values.length === 0) {
    return (
      <div className="rounded-lg border border-line bg-panel p-3">
        <div className="flex items-center justify-between text-xs">
          <span className="font-medium text-muted">{label}</span>
          <span className="font-mono text-muted">—</span>
        </div>
        <div className="mt-2 flex h-12 items-center justify-center rounded border border-dashed border-line bg-canvas text-[11px] text-muted">
          —
        </div>
      </div>
    )
  }

  const min = Math.min(...values)
  const max = Math.max(...values)
  const span = max - min || 1
  const width = 200
  const height = 48
  const pad = 5

  const points = values.map((val, idx) => {
    const x = values.length === 1 ? width / 2 : (idx / (values.length - 1)) * width
    const y = height - pad - ((val - min) / span) * (height - pad * 2)
    return `${x.toFixed(1)},${y.toFixed(1)}`
  })

  return (
    <div className="rounded-lg border border-line bg-panel p-3">
      <div className="flex items-center justify-between gap-2 text-xs">
        <span className="font-medium text-muted">{label}</span>
        <span className="font-mono font-semibold tabular-nums text-ink">
          {latest !== null ? `${latest.toFixed(precision)} ${unit}` : "—"}
        </span>
      </div>
      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="mt-2 h-12 w-full overflow-visible rounded border border-line bg-canvas/70"
        role="img"
        aria-label={label}
      >
        <polygon points={`0,${height} ${points.join(" ")} ${width},${height}`} fill="rgb(var(--accent) / 0.14)" />
        <polyline
          fill="none"
          stroke="rgb(var(--accent))"
          strokeWidth="1.75"
          strokeLinejoin="round"
          strokeLinecap="round"
          points={points.join(" ")}
        />
      </svg>
    </div>
  )
}
