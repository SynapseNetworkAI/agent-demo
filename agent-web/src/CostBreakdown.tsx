import { Coverage, PricingStatus, UsageStatus, type CostSummary, type TaskCost } from './contracts'
import { amounts, callCount, coverageLabels, coverageNote } from './cost'
import { purposeNames } from './domain'

export function CostStatus({ summary }: { summary: CostSummary }) {
  return (
    <span className="cost-status" data-coverage={summary.coverage}>
      {summary.pricing_status === PricingStatus.Unpriced ? '待计价' : coverageLabels[summary.coverage]}
    </span>
  )
}

// 进度的分母为零时没有可衡量的比例。例如已证实零消耗的尝试采集完整，
// 但没有任何记录需要计价。保留破折号，不展示误导性的 0% 或 100%。
function Completion({ label, unit, done, total, complete }: {
  label: string; unit: string; done: number; total: number; complete: boolean
}) {
  return (
    <div className="cost-progress" data-complete={complete}>
      <dt>{label} · {unit}</dt>
      <dd>
        {total ? `${done} / ${total}` : '—'}
        {total > 0 && <progress aria-label={label} value={done} max={total} />}
      </dd>
    </div>
  )
}

function Fees({ summary }: { summary: CostSummary }) {
  return amounts(summary).map((amount) => <span className="cost-money" key={amount}>{amount}</span>)
}

export function CostBreakdown({ report }: { report: TaskCost }) {
  const { summary, steps } = report
  const note = coverageNote(summary)
  return (
    <>
      {summary.attempt_count > 0 && (
        <dl className="cost-totals">
          <div>
            <dt>{summary.coverage === Coverage.Complete ? '估算费用' : '已知费用'}</dt>
            <dd><Fees summary={summary} /></dd>
          </div>
          <div>
            <dt>已知 Token</dt>
            <dd>{summary.usage_status === UsageStatus.Unknown ? '—' : summary.known_tokens.toLocaleString('zh-CN')}</dd>
          </div>
          <div>
            <dt>已知模型调用</dt>
            <dd>{callCount(summary)}</dd>
          </div>
          <Completion label="用量采集完整度" unit="尝试" done={summary.collected_attempts}
            total={summary.attempt_count} complete={summary.usage_status === UsageStatus.Complete} />
          <Completion label="计价完成度" unit="记录" done={summary.priced_records}
            total={summary.record_count} complete={summary.pricing_status === PricingStatus.Priced} />
        </dl>
      )}
      {note && <p className="cost-note">{note}</p>}
      {steps.length > 0 && (
        <details className="cost-steps">
          <summary>费用明细 · {steps.length} 个步骤</summary>
          <ul>
            {steps.map(({ step_id, purpose, summary: item }) => (
              <li key={step_id}>
                <div>
                  <strong>{purpose ? purposeNames[purpose] : '执行'}</strong> <code>{step_id}</code>
                  <small>
                    <span>采集 {item.collected_attempts} / {item.attempt_count}</span>
                    <span>计价 {item.record_count ? `${item.priced_records} / ${item.record_count}` : '—'}</span>
                    {item.coverage !== Coverage.Unknown && (
                      <span>{item.known_tokens.toLocaleString('zh-CN')} Token</span>
                    )}
                    {item.call_records > 0 && <span>已知调用 {callCount(item)} 次</span>}
                  </small>
                </div>
                <div>
                  {item.coverage !== Coverage.Unknown && <Fees summary={item} />}
                  <CostStatus summary={item} />
                </div>
              </li>
            ))}
          </ul>
        </details>
      )}
    </>
  )
}
