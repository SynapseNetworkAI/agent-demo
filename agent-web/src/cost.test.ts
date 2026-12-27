import { expect, it } from 'vitest'
import { Coverage, PricingStatus, UsageStatus, costSummary, taskCost } from './contracts'
import { amounts, callCount, coverageNote } from './cost'

const empty = {
  coverage: Coverage.Unknown,
  usage_status: UsageStatus.Unknown,
  pricing_status: PricingStatus.Unknown,
  collected_attempts: 0,
  priced_records: 0,
  missing_breakdown_records: 0,
  attempt_count: 0,
  complete_attempts: 0,
  record_count: 0,
  call_records: 0,
  unpriced_records: 0,
  known_tokens: 0,
  known_costs: [],
}

it('缺失证据与确认未发出请求分开展示，零消耗不猜币种', () => {
  expect(amounts(empty)).toEqual(['—'])
  expect(callCount(empty)).toBe('—')
  const zero = { ...empty, coverage: Coverage.Complete, usage_status: UsageStatus.Complete,
    attempt_count: 1, complete_attempts: 1, collected_attempts: 1 }
  expect(amounts(zero)).toEqual(['0'])
  expect(callCount(zero)).toBe('0')
})

it('已知价目逐币种展示，保留纳单位、已知零价及大整数精度', () => {
  const summary = costSummary.parse({
    ...empty, coverage: Coverage.Partial, attempt_count: 3, complete_attempts: 1,
    usage_status: UsageStatus.Partial, collected_attempts: 1,
    pricing_status: PricingStatus.Priced, priced_records: 4,
    record_count: 4, call_records: 4, known_tokens: 467479,
    known_costs: [
      { currency: 'CNY', cost_amount: '71257000' },
      { currency: 'EUR', cost_amount: '1' },
      { currency: 'JPY', cost_amount: '0' },
      { currency: 'USD', cost_amount: '9007199254740993' },
    ],
  })
  expect(amounts(summary)).toEqual(['0.071257 CNY', '0.000000001 EUR', '0.00 JPY', '9007199.254740993 USD'])
  expect(coverageNote(summary)).toContain('2 次尝试')
})

it('整轮用量无法拆分调用次数，缺失价格时仍能展示 Token', () => {
  const turn = { ...empty, coverage: Coverage.Partial, attempt_count: 1,
    usage_status: UsageStatus.Complete, collected_attempts: 1, missing_breakdown_records: 1,
    pricing_status: PricingStatus.Unpriced,
    record_count: 1, unpriced_records: 1, known_tokens: 11 }
  expect(callCount(turn)).toBe('—')
  expect(amounts(turn)).toEqual(['未计价'])
  expect(coverageNote(turn)).toContain('1 轮')
  expect(coverageNote(turn)).toContain('1 条用量未计价')
  expect(coverageNote(turn)).toContain('缺少输入拆分')
  expect(callCount({ ...turn, record_count: 4, call_records: 3 })).toBe('3')
})

it('用量已经全部采集时，未计价的 28 条记录不会被误报成丢失两次尝试', () => {
  const full = costSummary.parse({
    ...empty, coverage: Coverage.Partial, usage_status: UsageStatus.Complete,
    pricing_status: PricingStatus.Unpriced, collected_attempts: 2, attempt_count: 2,
    record_count: 28, call_records: 28, unpriced_records: 28, known_tokens: 791590,
  })
  expect(coverageNote(full)).not.toContain('尝试')
  expect(coverageNote(full)).toContain('28 条用量未计价')
  expect(costSummary.safeParse({ ...full, priced_records: 1 }).success).toBe(false)
  expect(costSummary.safeParse({ ...full, collected_attempts: 3 }).success).toBe(false)
})

it('拒绝金额浮点数、非法币种和不可能的计量行数', () => {
  for (const value of [
    { known_costs: [{ currency: 'CNY', cost_amount: 1.7 }] },
    { known_costs: [{ currency: 'usd', cost_amount: '100' }] },
    { call_records: 1 }, { unpriced_records: 1 }, { complete_attempts: 1 },
  ]) {
    expect(taskCost.safeParse({ run_id: 1, summary: { ...empty, ...value }, steps: [] }).success).toBe(false)
  }
})
