import type { SdkLocale } from "@reliaforge/plugin-sdk"

export const edgeHealthCopy = {
  en: {
    title: "Edge Health",
    refresh: "Refresh",
    probeNow: "Probe Now",
    probing: "Probing...",
    probeFailed: "Immediate probe failed",
    loadingTitle: "Loading edge health",
    errorTitle: "Failed to load edge health",
    errorFallback: "Unable to query edge_health backend.",
    unconfiguredTitle: "Edge Health not configured",
    unconfiguredDescription:
      "Configure targets_json, tls_domains_json, or dns_checks_json on edge_health.",
    allHealthy: "All checks passing",
    issuesBadge: "issue(s)",
    degradedBadge: "degraded",
    downBadge: "down",
    certsAlertBadge: "TLS attention",
    dnsAlertBadge: "DNS failing",
    lastProbed: "Probed",
    statEndpoints: "Endpoints Healthy",
    statTlsExpiry: "Nearest TLS Expiry",
    statDnsHealth: "DNS Health",
    statAvgLatency: "Avg Latency",
    statDegradedDown: "degraded / down",
    statCertSummary: "expiring / expired",
    statDnsFailing: "failing",
    statLatencySamples: "endpoint samples",
    daysUnit: "d",
    tabEndpoints: "Endpoints",
    tabTls: "TLS Certificates",
    tabDns: "DNS Checks",
    searchEndpoints: "Search endpoints, URLs, hosts...",
    searchTls: "Search domains, subjects, issuers, SANs...",
    searchDns: "Search hostnames, resolvers, records...",
    emptyEndpoints: "No endpoints configured",
    emptyTls: "No TLS certificates configured",
    emptyDns: "No DNS checks configured",
    colName: "Name",
    colKind: "Kind",
    colTarget: "Target",
    colStatus: "Status",
    colCode: "Code",
    colLatency: "Latency",
    colTrend: "Trend",
    colDetail: "Detail",
    colDomain: "Domain",
    colSubject: "Subject",
    colRemaining: "Remaining",
    colIssuer: "Issuer",
    colExpires: "Expires",
    colSans: "SANs",
    colHostname: "Hostname",
    colRecordType: "Type",
    colResolver: "Resolver",
    colExpected: "Expected",
    colResolved: "Resolved",
    statusHealthy: "Healthy",
    statusDegraded: "Degraded",
    statusDown: "Down",
    statusUnknown: "Unknown",
    statusExpiringSoon: "Expiring Soon",
    statusExpired: "Expired",
    statusError: "Error",
    statusMismatch: "Mismatch",
    sheetIssuer: "Issuer",
    sheetSubject: "Subject",
    sheetExpiresAt: "Not After",
    sheetCheckedAt: "Last Checked",
    sheetDetail: "Detail",
    sheetSansTitle: "Subject Alternative Names",
    sheetNoSans: "No SANs recorded",
    sheetTarget: "Target",
    sheetKind: "Kind",
    sheetStatusCode: "Status Code",
    sheetLatency: "Latency",
    sheetTrendTitle: "Recent Latency Samples",
    sheetNoTrend: "No latency samples recorded",
    sheetHostname: "Hostname",
    sheetRecordType: "Record Type",
    sheetResolver: "Resolver",
    sheetExpectedValues: "Expected Values",
    sheetResolvedValues: "Resolved Values",
    sheetNoValues: "None",
    triageEndpointAction: "Endpoint Triage",
    triageDnsAction: "DNS Diagnostics",
    openEndpointTriage: "Open in Endpoint Triage",
    openDnsDiagnostics: "Open in DNS Diagnostics",
    close: "Close",
  },
  zh: {
    title: "边缘健康",
    refresh: "刷新",
    probeNow: "立即探测",
    probing: "探测中...",
    probeFailed: "立即探测失败",
    loadingTitle: "加载边缘健康状态",
    errorTitle: "边缘健康加载失败",
    errorFallback: "无法访问 edge_health 后端接口。",
    unconfiguredTitle: "边缘健康未配置",
    unconfiguredDescription: "请在 edge_health 插件中配置端点、TLS 域名或 DNS 检查目标。",
    allHealthy: "全部正常",
    issuesBadge: "项异常",
    degradedBadge: "降级",
    downBadge: "离线",
    certsAlertBadge: "证书告警",
    dnsAlertBadge: "DNS 异常",
    lastProbed: "探测于",
    statEndpoints: "健康端点",
    statTlsExpiry: "最近证书到期",
    statDnsHealth: "DNS 健康",
    statAvgLatency: "平均延迟",
    statDegradedDown: "降级 / 离线",
    statCertSummary: "即将过期 / 已过期",
    statDnsFailing: "异常",
    statLatencySamples: "个探测样本",
    daysUnit: "天",
    tabEndpoints: "端点探测",
    tabTls: "TLS 证书",
    tabDns: "DNS 检查",
    searchEndpoints: "搜索端点名称、URL 或主机...",
    searchTls: "搜索域名、主体、签发机构或 SAN...",
    searchDns: "搜索主机名、解析器或记录...",
    emptyEndpoints: "暂无端点探测配置",
    emptyTls: "暂无 TLS 证书监控",
    emptyDns: "暂无 DNS 检查配置",
    colName: "名称",
    colKind: "类型",
    colTarget: "目标",
    colStatus: "状态",
    colCode: "状态码",
    colLatency: "延迟",
    colTrend: "趋势",
    colDetail: "详情",
    colDomain: "域名",
    colSubject: "证书主体",
    colRemaining: "剩余",
    colIssuer: "签发机构",
    colExpires: "到期时间",
    colSans: "SAN",
    colHostname: "主机名",
    colRecordType: "类型",
    colResolver: "解析器",
    colExpected: "期望值",
    colResolved: "解析结果",
    statusHealthy: "健康",
    statusDegraded: "降级",
    statusDown: "离线",
    statusUnknown: "未知",
    statusExpiringSoon: "即将过期",
    statusExpired: "已过期",
    statusError: "异常",
    statusMismatch: "不匹配",
    sheetIssuer: "签发机构",
    sheetSubject: "证书主体",
    sheetExpiresAt: "到期时间",
    sheetCheckedAt: "上次检查",
    sheetDetail: "详情",
    sheetSansTitle: "备用名称 (SAN)",
    sheetNoSans: "无 SAN 记录",
    sheetTarget: "目标地址",
    sheetKind: "探测类型",
    sheetStatusCode: "状态码",
    sheetLatency: "响应延迟",
    sheetTrendTitle: "近期延迟采样",
    sheetNoTrend: "暂无延迟采样记录",
    sheetHostname: "主机名",
    sheetRecordType: "记录类型",
    sheetResolver: "解析器",
    sheetExpectedValues: "期望结果",
    sheetResolvedValues: "实际解析结果",
    sheetNoValues: "无",
    triageEndpointAction: "端点排障",
    triageDnsAction: "DNS 诊断",
    openEndpointTriage: "前往端点排障",
    openDnsDiagnostics: "前往 DNS 诊断",
    close: "关闭",
  },
} as const

export function getEdgeHealthCopy(locale: SdkLocale) {
  return edgeHealthCopy[locale]
}

const RDN_KEY_SPLIT =
  /,\s*(?=(?:countryName|stateOrProvinceName|localityName|organizationName|organizationalUnitName|commonName|emailAddress|C|ST|L|O|OU|CN)=)/

function parseRdnAttrs(raw: string): Record<string, string> | null {
  const trimmed = raw.trim()
  if (!trimmed || !/(?:^|,\s*)(?:organizationName|commonName|countryName|O|CN)=/.test(trimmed)) {
    return null
  }
  const attrs: Record<string, string> = {}
  for (const part of trimmed.split(RDN_KEY_SPLIT)) {
    const eqIdx = part.indexOf("=")
    if (eqIdx <= 0) continue
    const key = part.slice(0, eqIdx).trim()
    const val = part.slice(eqIdx + 1).trim()
    if (key && val && !(key in attrs)) {
      attrs[key] = val
    }
  }
  return Object.keys(attrs).length > 0 ? attrs : null
}

export function formatCertIssuer(rawIssuer: string): string {
  const attrs = parseRdnAttrs(rawIssuer)
  if (!attrs) return rawIssuer
  const org = attrs.organizationName ?? attrs.O ?? ""
  const cn = attrs.commonName ?? attrs.CN ?? ""
  if (org && cn && org !== cn) return `${org} (${cn})`
  if (cn || org) return cn || org
  return rawIssuer
}

export function formatCertSubject(rawSubject: string): string {
  const attrs = parseRdnAttrs(rawSubject)
  if (!attrs) return rawSubject
  const cn = attrs.commonName ?? attrs.CN ?? ""
  if (cn) return cn
  const org = attrs.organizationName ?? attrs.O ?? ""
  if (org) return org
  return rawSubject
}

export function localizeResolver(resolver: string, locale: SdkLocale): string {
  const trimmed = resolver.trim()
  if (!trimmed) return "—"
  if (locale === "zh" && trimmed.toLowerCase() === "system") {
    return "系统默认"
  }
  return trimmed
}

export function localizeDnsDetail(detail: string, locale: SdkLocale): string {
  if (!detail || locale === "en") return detail
  const resolvedTyped = detail.match(/^Resolved (\d+) ([A-Z]+) record\(s\)$/i)
  if (resolvedTyped) {
    return `已解析 ${resolvedTyped[1]} 条 ${resolvedTyped[2]} 记录`
  }
  const resolvedGeneric = detail.match(/^DNS resolved (\d+) record\(s\)$/i)
  if (resolvedGeneric) {
    return `DNS 已解析 ${resolvedGeneric[1]} 条记录`
  }
  const expectedGot = detail.match(/^Expected (.+); got (.+)$/i)
  if (expectedGot) {
    return `解析不匹配：期望 ${expectedGot[1]}，实际 ${expectedGot[2]}`
  }
  const dnsMismatch = detail.match(/^DNS mismatch[:\s]*(.+)$/i)
  if (dnsMismatch) {
    return `DNS 记录不匹配：${dnsMismatch[1]}`
  }
  if (/^(?:DNS )?mismatch$/i.test(detail.trim())) {
    return "DNS 记录不匹配"
  }
  const noRecords = detail.match(/^No ([A-Z]+) records resolved$/i)
  if (noRecords) {
    return `未解析到 ${noRecords[1]} 记录`
  }
  const resFailed = detail.match(/^DNS resolution failed:\s*(.+)$/i)
  if (resFailed) {
    return `DNS 解析失败: ${resFailed[1]}`
  }
  const dnsErr = detail.match(/^DNS probe error \(([^)]+)\)$/i)
  if (dnsErr) {
    return `DNS 探测异常 (${dnsErr[1]})`
  }
  return detail
}

export function localizeProbeDetail(detail: string, locale: SdkLocale): string {
  if (!detail || locale === "en") return detail
  const httpMatched = detail.match(/^HTTP (\d+) matched expected \d+$/i)
  if (httpMatched) {
    return `HTTP ${httpMatched[1]} 正常`
  }
  const httpOk = detail.match(/^HTTP (\d+) OK$/i)
  if (httpOk) {
    return `HTTP ${httpOk[1]} 正常`
  }
  const httpSlow = detail.match(/^Slow HTTP (\d+) response \(([^)]+)\)$/i)
  if (httpSlow) {
    return `HTTP ${httpSlow[1]} 响应偏慢 (${httpSlow[2]})`
  }
  const httpUnexpected = detail.match(/^Unexpected HTTP (\d+) \(expected (\d+)\)$/i)
  if (httpUnexpected) {
    return `返回 HTTP ${httpUnexpected[1]}（期望 ${httpUnexpected[2]}）`
  }
  const httpStatusExpected = detail.match(/^HTTP (\d+) \(expected (\d+)\)$/i)
  if (httpStatusExpected) {
    return `HTTP ${httpStatusExpected[1]}（期望 ${httpStatusExpected[2]}）`
  }
  const httpFailed = detail.match(/^HTTP probe failed \(([^)]+)\)$/i)
  if (httpFailed) {
    return `HTTP 探测失败 (${httpFailed[1]})`
  }
  const tcpOk = detail.match(/^TCP connect succeeded(?:\s*\(([^)]+)\))?$/i)
  if (tcpOk) {
    return tcpOk[1] ? `TCP 连通正常 (${tcpOk[1]})` : "TCP 连通正常"
  }
  const tcpSlow = detail.match(/^Slow TCP connect(?:\s*\(([^)]+)\))?$/i)
  if (tcpSlow) {
    return tcpSlow[1] ? `TCP 连接偏慢 (${tcpSlow[1]})` : "TCP 连接偏慢"
  }
  const tcpFailed = detail.match(/^TCP (?:probe|connect) failed \(([^)]+)\)$/i)
  if (tcpFailed) {
    return `TCP 连接失败 (${tcpFailed[1]})`
  }
  const probeErr = detail.match(/^Probe error \(([^)]+)\)$/i)
  if (probeErr) {
    return `探测异常 (${probeErr[1]})`
  }
  return localizeDnsDetail(detail, locale)
}

export function localizeTlsDetail(detail: string, locale: SdkLocale): string {
  if (!detail || locale === "en") return detail
  const validDays = detail.match(/^Valid for (\d+) day\(s\)$/i)
  if (validDays) {
    return `剩余有效 ${validDays[1]} 天`
  }
  const expiresIn = detail.match(/^Certificate expires in (\d+) day\(s\)$/i)
  if (expiresIn) {
    return `将在 ${expiresIn[1]} 天后过期`
  }
  const expiredMatch = detail.match(/^Certificate expired(?:\s*\((-?\d+)d remaining\))?$/i)
  if (expiredMatch) {
    const days = expiredMatch[1] !== undefined ? Number(expiredMatch[1]) : 0
    return days < 0 ? `证书已过期（已超期 ${Math.abs(days)} 天）` : "证书已过期"
  }
  const verifyFailed = detail.match(/^TLS verification failed:\s*(.+)$/i)
  if (verifyFailed) {
    return `TLS 校验失败: ${verifyFailed[1]}`
  }
  const handshakeFailed = detail.match(/^TLS handshake failed \(([^)]+)\)$/i)
  if (handshakeFailed) {
    return `TLS 握手失败 (${handshakeFailed[1]})`
  }
  const tlsErr = detail.match(/^TLS probe error \(([^)]+)\)$/i)
  if (tlsErr) {
    return `TLS 探测异常 (${tlsErr[1]})`
  }
  if (/^Peer certificate metadata unavailable$/i.test(detail.trim())) {
    return "无法获取对端证书元数据"
  }
  if (/^Certificate missing notAfter field$/i.test(detail.trim())) {
    return "证书缺少有效期 (notAfter) 字段"
  }
  return detail
}

export function formatSampleCount(count: number, locale: SdkLocale): string {
  if (locale === "zh") {
    return `${count} 次采样`
  }
  return count === 1 ? "1 sample" : `${count} samples`
}

export function formatUtcTimestamp(iso: string | null): string | null {
  if (!iso) return null
  const parsed = new Date(iso)
  if (Number.isNaN(parsed.getTime())) return iso
  return `${parsed.toISOString().slice(0, 19).replace("T", " ")} UTC`
}

export function formatProbeCompletedNotice(
  summary: { targets_total: number; certs_total: number; dns_total: number },
  lastProbedAt: string | null,
  locale: SdkLocale,
): string {
  const ts = formatUtcTimestamp(lastProbedAt)
  const base =
    locale === "zh"
      ? `已探测 ${summary.targets_total} 个端点、${summary.certs_total} 张 TLS 证书、${summary.dns_total} 项 DNS 检查`
      : `Probed ${summary.targets_total} endpoint(s), ${summary.certs_total} TLS cert(s), ${summary.dns_total} DNS check(s)`
  return ts ? `${base} · ${ts}` : base
}
