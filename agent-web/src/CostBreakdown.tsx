import { Coverage, type CostSummary, type TaskCost } from './contracts'
import { amounts, callCount, coverageLabels, coverageNote } from './cost'
import { purposeNames } from './domain'

export function CostStatus({ coverage }: { coverage: Coverage }) {
  return (
    <span className="cost-status" data-coverage={coverage}>
      {coverageLabels[coverage]}
    </span>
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
      {summary.coverage !== Coverage.Unknown && (
        <dl className="cost-totals">
          <div>
            <dt>{summary.coverage === Coverage.Complete ? '估算费用' : '已知费用'}</dt>
            <dd><Fees summary={summary} /></dd>
          </div>
          <div>
            <dt>已知 Token</dt>
            <dd>{summary.known_tokens.toLocaleString('zh-CN')}</dd>
          </div>
          <div>
            <dt>已知模型调用</dt>
            <dd>{callCount(summary)}</dd>
          </div>
          <div>
            <dt>计量完整 / 总尝试</dt>
            <dd>{summary.complete_attempts} / {summary.attempt_count}</dd>
          </div>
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
                    <span>计量完整 {item.complete_attempts} / {item.attempt_count}</span>
                    {item.coverage !== Coverage.Unknown && (
                      <span>{item.known_tokens.toLocaleString('zh-CN')} Token</span>
                    )}
                    {item.call_records > 0 && <span>已知调用 {callCount(item)} 次</span>}
                  </small>
                </div>
                <div>
                  {item.coverage !== Coverage.Unknown && <Fees summary={item} />}
                  <CostStatus coverage={item.coverage} />
                </div>
              </li>
            ))}
          </ul>
        </details>
      )}
    </>
  )
}
