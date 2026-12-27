import { expect, it } from 'vitest'
import { Coverage, costSummary, taskCost } from './contracts'
import { amounts, callCount, coverageNote } from './cost'

const empty = {
  coverage: Coverage.Unknown,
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
  const zero = { ...empty, coverage: Coverage.Complete, attempt_count: 1, complete_attempts: 1 }
  expect(amounts(zero)).toEqual(['0'])
  expect(callCount(zero)).toBe('0')
})

it('已知价目逐币种展示，保留纳单位、已知零价及大整数精度', () => {
  const summary = costSummary.parse({
    ...empty, coverage: Coverage.Partial, attempt_count: 3, complete_attempts: 1,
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
    record_count: 1, unpriced_records: 1, known_tokens: 11 }
  expect(callCount(turn)).toBe('—')
  expect(amounts(turn)).toEqual(['未计价'])
  expect(coverageNote(turn)).toContain('1 轮')
  expect(coverageNote(turn)).toContain('1 条用量未计价')
  expect(callCount({ ...turn, record_count: 4, call_records: 3 })).toBe('3')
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
