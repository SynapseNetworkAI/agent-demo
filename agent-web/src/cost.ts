import { Coverage, type CostSummary } from './contracts'

export const coverageLabels: Record<Coverage, string> = {
  [Coverage.Unknown]: '暂无计量',
  [Coverage.Partial]: '已知小计',
  [Coverage.Complete]: '完整估算',
}

// 只格式化服务端小计，不汇兑，不将任务合计和步骤小计相加。
export function amounts(summary: CostSummary): string[] {
  if (!summary.known_costs.length) {
    if (summary.coverage === Coverage.Complete && !summary.record_count) return ['0']
    return [summary.unpriced_records ? '未计价' : '—']
  }
  return summary.known_costs.map(({ currency, cost_amount }) => {
    // 主币小数点向左移动九位。至少显示两位小数，保留小额费用的最后一位。
    const digits = cost_amount.padStart(10, '0')
    const decimals = digits.slice(-9).replace(/0+$/, '').padEnd(2, '0')
    return `${digits.slice(0, -9)}.${decimals} ${currency}`
  })
}

export function callCount(summary: CostSummary): string {
  // 一行整轮用量可能来自多次调用。仅在确认没有发出请求时显示 0 次。
  if (summary.call_records) return summary.call_records.toLocaleString('zh-CN')
  return summary.coverage === Coverage.Complete && !summary.record_count ? '0' : '—'
}

export function coverageNote(summary: CostSummary): string {
  if (summary.coverage === Coverage.Unknown) {
    return summary.attempt_count
      ? `已登记 ${summary.attempt_count} 次尝试，均缺少可核实的用量。`
      : '尚未登记 Agent 调用。'
  }
  // 不能使用 complete_attempts。它还要求每条都已定价，会把缺价误报为缺用量。
  const gaps = summary.attempt_count - summary.collected_attempts
  const turns = summary.record_count - summary.call_records
  const notes = []
  if (gaps) notes.push(`${gaps} 次尝试的用量采集不完整`)
  if (summary.unpriced_records) {
    const split = summary.missing_breakdown_records
    const pending = summary.unpriced_records - split
    // 这里只知道有没有价格快照。价目可能刚配置、还没补价，不能断言用户漏配。
    if (pending) notes.push(`${pending} 条用量未计价，请检查价目并补价`)
    if (split) notes.push(`${split} 条用量未计价，缺少输入拆分`)
  }
  if (turns) notes.push(`${turns} 轮仅有汇总，未计入调用次数`)
  if (!summary.record_count && !gaps) notes.push('已确认没有模型消耗')
  return notes.join('。') + (notes.length ? '。' : '')
}
