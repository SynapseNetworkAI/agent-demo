-- 在 agent-workflow/ 离线初始化，自动读取 workflow.data_root 并设置文件权限。
-- ../.venv/bin/python infra/init_db.py
-- 默认数据库为 ~/.agent_workflow/data/workflow.sqlite3。
-- 同版本可重复执行，保留已有记录。只补齐缺失的表和索引，刷新字段说明视图。
-- 在 DBeaver 中打开视图 column_descriptions，或按表名查询。
-- SELECT * FROM column_descriptions WHERE table_name = 'workflow_steps' ORDER BY ordinal_position;

PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;

-- 绝对时间统一存为 UTC+08:00 的 YYYY-MM-DD HH:MM:SS 文本，固定宽度可直接排序。
-- CHECK 对照 SQLite 规范化后的日期，拒绝数字时间戳和无效日期。可选字段仍允许 NULL。
-- 任务实体见 workflow/domain/entities.py。WorkflowRun 从 TaskSpec 继承七个任务输入字段。
-- 一张任务卡对应一个工作流实例，run_id 同时作为看板任务编号。
-- session_id 为跨 SDK 的逻辑标识，任务提交不需要创建或访问会话表。
CREATE TABLE IF NOT EXISTS workflow_runs (
    -- 任务自增主键。看板显示 AG-17 时这里存 17，后续步骤、候选和事件都按此编号关联。
    run_id        INTEGER PRIMARY KEY AUTOINCREMENT,  -- 任务编号
    -- 由 Workflow 分配，仅用于任务追踪和工作区隔离，不作为 SDK 会话编号。
    session_id    TEXT NOT NULL UNIQUE CHECK (length(trim(session_id)) > 0),  -- 任务的逻辑会话编号
    -- 工单创建时绑定的服务端执行配置。调整默认值不改变已有任务的 SDK。
    harness_profile TEXT NOT NULL DEFAULT 'local_v1' CHECK (length(trim(harness_profile)) > 0),  -- 任务绑定的执行配置
    -- 当前执行步骤的 SDK 会话。切换到写测试或修复步骤时清空，原始绑定保存在执行日志。
    external_session_id TEXT CHECK (external_session_id IS NULL OR length(trim(external_session_id)) > 0),  -- 外部 SDK 会话编号
    -- 服务端确认的提交人身份，用于筛选本人任务及区分不同用户的创建请求。
    submitted_by  TEXT NOT NULL,  -- 任务提交人
    -- 创建请求的幂等键。同一提交人重发同一次请求时复用，内容一致时返回已有任务。
    request_id    TEXT NOT NULL,  -- 创建任务的幂等键
    -- 看板标题，也是执行提示词中的任务名称。去除首尾空格后保留 1～100 个字符。
    title         TEXT NOT NULL CHECK (length(trim(title)) BETWEEN 1 AND 100),  -- 任务标题
    -- 用户给出的验收条件，用于指导执行与独立检查。去除首尾空格后保留 1～800 个字符。
    criteria      TEXT NOT NULL CHECK (length(trim(criteria)) BETWEEN 1 AND 800),  -- 验收条件
    -- 任务的业务分类，例如缺陷修复。Worker 按 workflow_steps.kind 分派具体工作。
    kind          TEXT NOT NULL CHECK (kind IN ('新功能', '缺陷修复', '优化', '文档', '测试')),  -- 任务分类
    -- 看板显示的优先级。当前 Worker 按可领取步骤的创建时间排序。
    priority      TEXT NOT NULL CHECK (priority IN ('高', '中', '低')),  -- 看板优先级
    -- 任务选择的 Agent 角色。实际可用的模型、工具和权限由服务端控制。
    agent         TEXT NOT NULL CHECK (agent IN ('Code Agent', 'Core Agent', 'Test Agent', 'Docs Agent', 'Ops Agent')),  -- Agent 角色
    -- 完整 Git 地址。服务端核验仓库归属，工作副本路径由统一配置派生。
    repository    TEXT NOT NULL,  -- 目标仓库标识
    -- 草稿 PR 希望合入的目标分支，例如 main。提交所在的源分支记录在候选表中。
    target_branch TEXT NOT NULL,  -- 目标分支
    -- 整张任务卡的阶段，对应 WorkflowState。从 PENDING 开始，按状态机事件流转。
    status        TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN (  -- 任务阶段
        'PENDING', 'EXECUTING', 'VERIFYING', 'WAITING_APPROVAL', 'DELIVERING',
        'UNKNOWN', 'BLOCKED', 'READY', 'CANCELLED'
    )),
    -- 任务快照版本，从 1 开始。写入时比较并递增，用于拒绝基于旧快照的更新。
    version       INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),  -- 任务快照版本
    -- 验收失败后还可安排的修复次数。过期接管同一步不扣减，引擎循环步数另计。
    retries_left  INTEGER NOT NULL DEFAULT 1 CHECK (retries_left >= 0),  -- 剩余修复次数
    -- 当前候选的完整提交号。初始为空，先登记候选再切换指针，旧提交及报告仍可追溯。
    candidate_sha TEXT,  -- 当前候选提交号
    -- 用户首次提交任务的时间，重发同一创建请求时保持原值。
    created_at     TEXT NOT NULL CHECK (created_at IS datetime(created_at, '+0 seconds')),  -- 任务创建时间（UTC+8）
    -- 任务最近一次更新的时间，看板按此字段倒序展示，同一秒再按 run_id 排序。
    updated_at     TEXT NOT NULL CHECK (updated_at IS datetime(updated_at, '+0 seconds')),  -- 任务更新时间（UTC+8）
    UNIQUE (submitted_by, request_id),
    FOREIGN KEY (run_id, candidate_sha) REFERENCES workflow_candidates(run_id, candidate_sha),
    CHECK (status NOT IN ('VERIFYING','WAITING_APPROVAL','DELIVERING','UNKNOWN','READY','CANCELLED')
           OR candidate_sha IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS workflow_board ON workflow_runs(status, updated_at DESC, run_id DESC);

-- 同一执行配置下两个任务不能共用一个 SDK 会话。首次运行前允许多条 NULL。
CREATE UNIQUE INDEX IF NOT EXISTS workflow_sdk_session
    ON workflow_runs(harness_profile, external_session_id) WHERE external_session_id IS NOT NULL;

-- WorkflowStep 记录一项工作。同一任务可以有 execute-1、verify-1、execute-2 等多个步骤。
-- 重领同一步时保留 step_id 并递增 epoch。修复另建步骤，分配独立 SDK 会话与新的 turn_id。
CREATE TABLE IF NOT EXISTS workflow_steps (
    -- 所属工单编号。与 step_id 共同定位步骤，不同工单都可以有 execute-1。
    run_id      INTEGER NOT NULL REFERENCES workflow_runs(run_id),  -- 所属任务编号
    -- 工单内的步骤编号。重领仍用原编号，新的修复步骤另取编号，例如 execute-2。
    step_id     TEXT NOT NULL,  -- 任务内步骤编号
    -- Worker 据此分派工作。EXECUTE 执行或修复，VERIFY 验收，DELIVER 交付，RECONCILE 核对远端。
    kind        TEXT NOT NULL CHECK (kind IN ('EXECUTE','VERIFY','DELIVER','RECONCILE')),  -- 步骤类型
    -- PENDING 待领取，RUNNING 运行中，SUCCEEDED 已完成，FAILED 执行失败。验收执行成功时报告也可能为 FAIL。
    status      TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING','RUNNING','SUCCEEDED','FAILED')),  -- 步骤执行状态
    -- 当前持有租约的 Worker 标识。只在 RUNNING 时有值，结束本次领取后清空。
    owner       TEXT,  -- 当前持有租约的 Worker
    -- 初始为 0，首次领取变为 1，过期接管变为 2，续租不增加。提交结果时据此拒绝旧持有人的写入。
    epoch       INTEGER NOT NULL DEFAULT 0 CHECK (epoch >= 0),  -- 领取代次
    -- 仅 RUNNING 有值。将此列与 lease_fraction 合起来比较，达到截止时间后允许接管。
    lease_until    TEXT CHECK (lease_until IS datetime(lease_until, '+0 seconds')),  -- 租约到期时间（UTC+8）
    -- 仅 EXECUTE 可填写。两种 SDK 统一关联 workflow_agent_turns 中已确认的 turn_id。
    turn_id     TEXT,  -- 关联的执行轮次编号
    -- 受阻或失败时供看板展示的脱敏原因。没有错误时为空。
    error       TEXT,  -- 脱敏后的失败原因
    -- 本步骤入队时间，查询候选步骤时用于排序。重新领取同一步时保留原值。
    created_at     TEXT NOT NULL CHECK (created_at IS datetime(created_at, '+0 seconds')),  -- 步骤入队时间（UTC+8）
    -- 步骤最近一次变更时间，例如领取、接管或提交结果的时间。
    updated_at     TEXT NOT NULL CHECK (updated_at IS datetime(updated_at, '+0 seconds')),  -- 步骤更新时间（UTC+8）
    -- 仅保留截止时间的小数部分，例如 09:00:00.203 对应 '203'。整秒和未领取时使用 '000'。
    lease_fraction TEXT NOT NULL DEFAULT '000' CHECK (lease_fraction GLOB '[0-9][0-9][0-9]'),  -- 租约毫秒尾数
    -- 技术尝试上限，含首次。模型步骤按调用日志计数，验收与核对按领取代次限次。
    max_attempts INTEGER NOT NULL DEFAULT 3 CHECK (typeof(max_attempts) = 'integer' AND max_attempts > 0),
    -- 仅重新排队的步骤有值。按东八区整秒保存，毫秒目标向上取整，防止提前重试。
    next_retry_at TEXT CHECK (next_retry_at IS datetime(next_retry_at, '+0 seconds')),
    -- Agent 步骤的职责。非执行步骤留空。
    purpose TEXT CHECK (purpose IS NULL OR (kind='EXECUTE' AND purpose IN ('DEVELOP','WRITE_TESTS','REPAIR'))),
    PRIMARY KEY (run_id, step_id),
    UNIQUE (run_id, turn_id),
    CHECK (next_retry_at IS NULL OR status = 'PENDING'),
    CHECK (turn_id IS NULL OR kind = 'EXECUTE'),
    CHECK ((status = 'RUNNING' AND owner IS NOT NULL AND lease_until IS NOT NULL AND epoch > 0)
        OR (status <> 'RUNNING' AND owner IS NULL AND lease_until IS NULL AND lease_fraction = '000'))
);
CREATE INDEX IF NOT EXISTS workflow_claim ON workflow_steps(status, lease_until, lease_fraction, created_at);

-- 一个 EXECUTE 可以对应多次尝试。先提交 STARTED 再调用 SDK，恢复和续租不生成新的尝试。
-- 登记时同时受两条唯一性规则保护：同一领取代次最多一条，同一步内尝试序号不重复。
CREATE TABLE IF NOT EXISTS workflow_agent_turns (
    -- 工单编号，与 step_id 一起指向原步骤。技术重试不创建新工单。
    run_id INTEGER NOT NULL,
    -- 步骤编号。修复轮使用新的 step_id，重新拥有该步骤的技术尝试预算。
    step_id TEXT NOT NULL,
    -- 仅 COMPLETED 有值。自研 SDK 使用真实轮次号，DeepSeek 沿用本地 invocation_id。
    turn_id TEXT UNIQUE CHECK (turn_id IS NULL OR length(trim(turn_id)) > 0),
    -- 首次登记这次尝试时的领取代次。接管只核对旧凭据，不改写原 epoch。
    epoch INTEGER NOT NULL CHECK (typeof(epoch) = 'integer' AND epoch > 0),
    -- STARTED 已登记；COMPLETED 有成功回执；FAILED 已确认失败；UNKNOWN 需先核实。
    status TEXT NOT NULL CHECK (status IN ('STARTED','COMPLETED','FAILED','UNKNOWN')),
    -- 外部 SDK 轮次序号只在其会话内有意义。可能无法取得，不能自行推断。
    external_turn INTEGER,
    -- 提示词字符数，不记录原文，不等同于输入 Token 数。
    prompt_chars INTEGER NOT NULL CHECK (prompt_chars >= 0),
    -- 仅成功时记录最终回答的字符数。SDK 保留实际正文。
    answer_chars INTEGER CHECK (answer_chars >= 0),
    -- 占用本次尝试预算的时间。此时不能证明 SDK 已经收到输入。
    started_at TEXT NOT NULL CHECK (started_at IS datetime(started_at, '+0 seconds')),
    -- 本次状态落定的时间（含结果未明时的记录时间），不代表远端实际停止时间。
    completed_at TEXT CHECK (completed_at IS datetime(completed_at, '+0 seconds')),
    -- SDK 句柄。历史数据可能缺失，不能据此伪造首次绑定。
    sdk_session_id TEXT CHECK (sdk_session_id IS NULL OR length(trim(sdk_session_id)) > 0),
    -- 本次登记的稳定追踪号。更新成功回执时保留它，避免和 SDK 的 turn_id 混淆。
    invocation_id TEXT NOT NULL UNIQUE CHECK (length(trim(invocation_id)) > 0),
    -- 同一步内从 1 开始。中间可能有只核查不重发的代次，因此允许小于 epoch。
    attempt_no INTEGER NOT NULL CHECK (typeof(attempt_no) = 'integer' AND attempt_no BETWEEN 1 AND epoch),
    -- 发起尝试的 Worker。旧库没有可靠的持有人快照时保留 NULL。
    worker_id TEXT CHECK (worker_id IS NULL OR length(trim(worker_id)) > 0),
    -- 尝试时的执行配置快照，避免后续切换 Harness 时丢失原会话归属。
    harness_profile TEXT NOT NULL CHECK (length(trim(harness_profile)) > 0),
    -- 稳定的失败分类，用于恢复判断，禁止从异常文案猜测能否重试。
    error_code TEXT CHECK (error_code IS NULL OR length(trim(error_code)) BETWEEN 1 AND 64),
    -- 仅保存可展示的脱敏短句，不写堆栈、密钥、原始提示词或 SDK 响应。
    error_message TEXT CHECK (error_message IS NULL OR
        (length(trim(error_message)) > 0 AND length(error_message) <= 500)),
    -- 1 表示已经证实失败且安全重做。超时、断电和失租本身不足以作为证据。
    retryable INTEGER NOT NULL DEFAULT 0 CHECK (retryable IN (0, 1)),
    -- SDK 的结束原因（例如 completed）。不要用它替代工作流的状态判断。
    finish_reason TEXT CHECK (finish_reason IS NULL OR length(trim(finish_reason)) BETWEEN 1 AND 80),
    -- 可审计的结果或核验凭据引用，实际文件和对话由受控存储管理。
    result_ref TEXT CHECK (result_ref IS NULL OR length(trim(result_ref)) > 0),
    -- 新持有人经核实采纳旧回执时填写。原始 epoch、尝试序号和调用 ID 均保留。
    adopted_epoch INTEGER CHECK (adopted_epoch IS NULL OR
        (typeof(adopted_epoch) = 'integer' AND adopted_epoch > epoch AND status = 'COMPLETED')),
    PRIMARY KEY (run_id, step_id, epoch),
    UNIQUE (run_id, step_id, attempt_no),
    FOREIGN KEY (run_id, step_id) REFERENCES workflow_steps(run_id, step_id),
    CHECK (completed_at IS NULL OR completed_at >= started_at),
    CHECK (retryable = 0 OR status = 'FAILED'),
    CHECK (
        (status = 'STARTED' AND completed_at IS NULL AND turn_id IS NULL AND answer_chars IS NULL
            AND error_code IS NULL AND error_message IS NULL)
        OR (status = 'COMPLETED' AND completed_at IS NOT NULL AND turn_id IS NOT NULL
            AND answer_chars IS NOT NULL AND error_code IS NULL AND error_message IS NULL)
        OR (status IN ('FAILED','UNKNOWN') AND completed_at IS NOT NULL AND turn_id IS NULL
            AND answer_chars IS NULL AND error_code IS NOT NULL AND error_message IS NOT NULL)
    )
);
-- 只有已确认可重试的失败记录可以有多条。防止两个未决请求并存，或在成功后再次登记。
-- 是否已到重试时间、是否有预算、当前持有者是否合法，仍须在登记事务中复查。
CREATE UNIQUE INDEX IF NOT EXISTS workflow_one_unresolved_or_final
    ON workflow_agent_turns(run_id, step_id) WHERE retryable = 0;

-- 第 13 题。计量侧只引用已登记的 invocation_id，不修改执行状态、重试次数或租约。
-- 一个批次表示一次 SDK 输入。没有批次表示未采集，不能据此判断任务免费。
CREATE TABLE IF NOT EXISTS workflow_usage_batches (
    -- 执行尝试编号，与 ExecutionJournal.begin 的返回值相同。接管旧结果沿用原编号。
    invocation_id TEXT NOT NULL PRIMARY KEY REFERENCES workflow_agent_turns(invocation_id),
    -- CALL 保存模型调用明细，TURN 只保存一次 SDK 输入的汇总。同一尝试只能选一种。
    granularity TEXT NOT NULL CHECK (granularity IN ('CALL','TURN')),
    -- 应有的计量记录数。NULL 表示尚未核实范围，0 只用于能证明没有消耗的尝试。
    expected_count INTEGER CHECK (expected_count IS NULL OR
        (typeof(expected_count) = 'integer' AND expected_count >= 0 AND (granularity = 'CALL' OR expected_count <= 1))),
    UNIQUE (invocation_id, granularity)
);

-- 明细和批次由计量仓储在同一事务内保存。缺失用量不插占位明细，报告按批次核对条数。
CREATE TABLE IF NOT EXISTS workflow_model_calls (
    -- 本地明细主键，仅用于定位行。重复上报按执行尝试编号和来源编号去重。
    id INTEGER PRIMARY KEY,
    -- 关联计量批次，再通过执行日志找到任务和步骤。失败和重试的费用也保留。
    invocation_id TEXT NOT NULL,
    -- 计量粒度。复合外键保证与批次一致，防止将整轮汇总再次叠加到明细上。
    granularity TEXT NOT NULL CHECK (granularity IN ('CALL','TURN')),
    -- 来源稳定编号。逐次计量使用会话和模型消息标识，整轮汇总固定为 @turn。
    source_call_id TEXT NOT NULL CHECK (length(trim(source_call_id)) > 0),
    -- 实际计费供应商或计费路由，不存服务地址和密钥。
    provider TEXT NOT NULL CHECK (length(trim(provider)) > 0),
    -- 本次调用的模型标识，与供应商和计价时间共同决定价格。
    model TEXT NOT NULL CHECK (length(trim(model)) > 0),
    -- 未缓存输入数量。无法拆分的整轮汇总将三类输入一起留空。
    input_tokens INTEGER CHECK (input_tokens IS NULL OR (typeof(input_tokens) = 'integer' AND input_tokens >= 0)),
    -- 命中缓存的输入数量，已从普通输入中剔除。
    cache_read_tokens INTEGER CHECK (cache_read_tokens IS NULL OR (typeof(cache_read_tokens) = 'integer' AND cache_read_tokens >= 0)),
    -- 单列的缓存写入数量。未单列时由适配器确认统计口径。
    cache_write_tokens INTEGER CHECK (cache_write_tokens IS NULL OR (typeof(cache_write_tokens) = 'integer' AND cache_write_tokens >= 0)),
    -- 模型输出数量，已包含在输出中的推理 Token 不再累加。
    output_tokens INTEGER NOT NULL CHECK (typeof(output_tokens) = 'integer' AND output_tokens >= 0),
    -- 来源总用量。能拆分输入时必须等于四项之和。
    total_tokens INTEGER NOT NULL CHECK (typeof(total_tokens) = 'integer' AND total_tokens >= 0),
    -- 本条记录的耗时，单位毫秒。未观测时留空，不能用整轮时间代替每次请求。
    duration_ms INTEGER CHECK (duration_ms IS NULL OR (typeof(duration_ms) = 'integer' AND duration_ms >= 0)),
    -- 计价时匹配的不可变价目版本。缺少可核实单价时整组金额字段为空。
    price_version TEXT CHECK (price_version IS NULL OR length(trim(price_version)) > 0),
    -- 估算金额，以十亿分之一货币单位保存。NULL 表示未定价，0 表示已知零费用。
    cost_amount INTEGER CHECK (cost_amount IS NULL OR (typeof(cost_amount) = 'integer' AND cost_amount >= 0)),
    -- 计价币种，例如 CNY。跨币种必须分组，不自动换算。
    currency TEXT CHECK (currency IS NULL OR currency GLOB '[A-Z][A-Z][A-Z]'),
    -- 用量事件发生时间，固定东八区，精确到秒。不得将历史补录时间当成计价时间。
    created_at TEXT NOT NULL CHECK (created_at IS datetime(created_at, '+0 seconds')),
    FOREIGN KEY (invocation_id, granularity) REFERENCES workflow_usage_batches(invocation_id, granularity),
    UNIQUE (invocation_id, source_call_id),
    CHECK ((granularity = 'TURN' AND source_call_id = '@turn')
        OR (granularity = 'CALL' AND source_call_id <> '@turn')),
    CHECK ((input_tokens IS NOT NULL AND cache_read_tokens IS NOT NULL AND cache_write_tokens IS NOT NULL
            AND total_tokens = input_tokens + cache_read_tokens + cache_write_tokens + output_tokens)
        OR (granularity = 'TURN' AND input_tokens IS NULL AND cache_read_tokens IS NULL
            AND cache_write_tokens IS NULL AND total_tokens >= output_tokens AND cost_amount IS NULL)),
    CHECK ((price_version IS NULL AND cost_amount IS NULL AND currency IS NULL)
        OR (price_version IS NOT NULL AND cost_amount IS NOT NULL AND currency IS NOT NULL))
);

-- Candidate 记录执行步骤实际产出的提交。修复产生新提交后，旧报告不能证明新提交已通过。
CREATE TABLE IF NOT EXISTS workflow_candidates (
    -- 候选所属工单。与 candidate_sha 共同标识本任务的一个具体代码版本。
    run_id        INTEGER NOT NULL,  -- 所属任务编号
    -- 在工作区核实的完整 Git 提交号，40 或 64 位小写十六进制字符。验收和审批均绑定此值。
    candidate_sha TEXT NOT NULL CHECK (length(candidate_sha) IN (40,64) AND candidate_sha NOT GLOB '*[^0-9a-f]*'),  -- 候选提交号
    -- 产出该候选的执行步骤编号。每个工单的同一步最多登记一个候选。
    step_id       TEXT NOT NULL,  -- 产出候选的步骤编号
    -- 承载候选提交的源分支，例如 agent/17。交付时与工单的目标分支配对。
    source_branch TEXT NOT NULL,  -- 候选提交所在分支
    -- 受控的代码差异引用，由服务端解析并脱敏展示，不能作为任意文件路径打开。
    diff_ref      TEXT NOT NULL,  -- 代码差异引用
    -- 候选版本登记时间，用于追溯各次修复产生的提交。
    created_at     TEXT NOT NULL CHECK (created_at IS datetime(created_at, '+0 seconds')),  -- 候选登记时间（UTC+8）
    PRIMARY KEY (run_id, candidate_sha),
    UNIQUE (run_id, step_id),
    FOREIGN KEY (run_id, step_id) REFERENCES workflow_steps(run_id, step_id)
);

-- VerificationReport 保存一次验收结论，多项 CheckResult 序列化到同一行的 checks_json 中。
CREATE TABLE IF NOT EXISTS workflow_reports (
    -- 一次独立验收的唯一报告编号。同一候选可以复测，审批需要准确引用其中一份。
    report_id     TEXT PRIMARY KEY NOT NULL,  -- 验收报告编号
    -- 被验收的工单编号。与 candidate_sha 共同关联实际检查的候选。
    run_id        INTEGER NOT NULL,  -- 所属任务编号
    -- 本次实际检查的完整提交号。修复产生新提交后，旧报告只适用于原版本。
    candidate_sha TEXT NOT NULL,  -- 被验收的提交号
    -- 整份报告的结论。PASS 通过，FAIL 确认失败，INCONCLUSIVE 表示证据不足。
    verdict       TEXT NOT NULL CHECK (verdict IN ('PASS','FAIL','INCONCLUSIVE')),  -- 验收结论
    -- 逐项检查结果的 JSON 数组，对应 VerificationReport.checks。每项包含 label 和 passed。
    checks_json   TEXT NOT NULL CHECK (json_valid(checks_json) AND json_type(checks_json) = 'array'),  -- 逐项检查结果
    -- 验收器保存的原始日志或报告的受控引用，供复核时查阅。
    evidence_ref  TEXT NOT NULL,  -- 验收证据引用
    -- 报告生成时间。未做人工决定时，用它选取当前候选最近的一份报告。
    created_at     TEXT NOT NULL CHECK (created_at IS datetime(created_at, '+0 seconds')),  -- 报告生成时间（UTC+8）
    CHECK (verdict <> 'PASS' OR json_array_length(checks_json) > 0),
    UNIQUE (run_id, candidate_sha, report_id, verdict),
    FOREIGN KEY (run_id, candidate_sha) REFERENCES workflow_candidates(run_id, candidate_sha)
);

-- Approval 绑定一个任务的一个候选和一份通过报告。相反决定并发时主键只允许一条。
CREATE TABLE IF NOT EXISTS workflow_approvals (
    -- 被审批的工单编号。与 candidate_sha 组成主键，防止同一版本写入两次决定。
    run_id         INTEGER NOT NULL,  -- 所属任务编号
    -- 通过验收的完整提交号。新候选需要重新验收并单独登记。
    candidate_sha  TEXT NOT NULL,  -- 被审批的提交号
    -- 审批时依据的具体报告编号，后续复测不会改变这次决定的依据。
    report_id      TEXT NOT NULL,  -- 审批依据的报告编号
    -- 固定为 PASS，与报告复合外键一起保证只允许通过验收的候选获得交付授权。
    report_verdict TEXT NOT NULL DEFAULT 'PASS' CHECK (report_verdict = 'PASS'),  -- 报告通过标志
    -- 本次审批请求的幂等键。同一工单内重发相同请求时复用，独立于创建请求。
    request_id     TEXT NOT NULL,  -- 审批请求幂等键
    -- 授权来源。自动验收固定使用 system:verifier，避免误记为用户的决定。
    reviewer       TEXT NOT NULL,  -- 审批人
    -- 交付决定。APPROVE 授权交付已审阅的候选，REJECT 拒绝该版本。
    decision       TEXT NOT NULL CHECK (decision IN ('APPROVE','REJECT')),  -- 审批决定
    -- 审批人补充的意见或拒绝理由，未填写时为空。
    comment        TEXT,  -- 审批意见
    -- 授权记录写入时间，记录本次授权或拒绝的发生时刻。
    created_at     TEXT NOT NULL CHECK (created_at IS datetime(created_at, '+0 seconds')),  -- 审批时间（UTC+8）
    PRIMARY KEY (run_id, candidate_sha),
    UNIQUE (run_id, request_id),
    UNIQUE (run_id, candidate_sha, decision),
    FOREIGN KEY (run_id, candidate_sha, report_id, report_verdict)
        REFERENCES workflow_reports(run_id, candidate_sha, report_id, verdict)
);

-- DeliveryOperation 记录一次创建草稿 PR 的意图。UNKNOWN 时核对原 operation_id，不创建第二行。
-- 目标仓库和分支来自不可变的任务输入与候选，只有 APPROVE 的版本才能登记交付。
CREATE TABLE IF NOT EXISTS workflow_operations (
    -- 一次交付意图的唯一编号。远端结果未知时沿用它核对，避免重复创建草稿 PR。
    operation_id  TEXT PRIMARY KEY NOT NULL,  -- 交付操作编号
    -- 交付所属工单，提供目标仓库与目标分支。与 candidate_sha 一起限定一次交付。
    run_id        INTEGER NOT NULL,  -- 所属任务编号
    -- 获批并准备交付的完整提交号。确认成功前必须与远端实际提交号一致。
    candidate_sha TEXT NOT NULL,  -- 获批的提交号
    -- 固定为 APPROVE，通过复合外键保证该任务的该候选已获授权，自动任务由通过报告授权。
    decision      TEXT NOT NULL DEFAULT 'APPROVE' CHECK (decision = 'APPROVE'),  -- 交付授权决定
    -- 单次交付进度。UNKNOWN 表示结果未确认，需先查询远端，CONFLICT 表示发现冲突。
    status        TEXT NOT NULL CHECK (status IN ('PENDING','SENDING','UNKNOWN','CONFIRMED','CONFLICT')),  -- 交付状态
    -- 目标仓库中草稿 PR 的正整数编号。确认交付前可能未知，CONFIRMED 时必填。
    pr_number     INTEGER CHECK (pr_number > 0),  -- 草稿 PR 编号
    -- 远端草稿 PR 的访问地址，尚未取得时可为空，确认交付时必填。
    pr_url        TEXT,  -- 草稿 PR 链接
    -- 从远端读到的 PR 源分支头提交号，尚未查询到时可为空。用于核对交付版本。
    remote_sha    TEXT,  -- 远端源分支的头提交号
    -- 首次登记交付意图的时间，后续核对沿用同一条记录。
    created_at     TEXT NOT NULL CHECK (created_at IS datetime(created_at, '+0 seconds')),  -- 交付登记时间（UTC+8）
    -- 最近一次发送、核对或更新交付状态的时间。
    updated_at     TEXT NOT NULL CHECK (updated_at IS datetime(updated_at, '+0 seconds')),  -- 交付更新时间（UTC+8）
    UNIQUE (run_id, candidate_sha),
    FOREIGN KEY (run_id, candidate_sha, decision) REFERENCES workflow_approvals(run_id, candidate_sha, decision),
    CHECK (status <> 'CONFIRMED' OR
          (pr_number IS NOT NULL AND pr_url IS NOT NULL AND remote_sha IS NOT NULL AND remote_sha = candidate_sha))
);

-- OutboxEvent 与业务变更在同一事务中写入。保留已投递的行，同时作为看板的事件时间线。
-- seq 为每个任务独立递增的游标。事件 ID 用于消费去重，和 turn_id、call_id 无关。
CREATE TABLE IF NOT EXISTS workflow_outbox (
    -- 全局唯一的事件编号。同一事件可能重复投递，消费者据此去重。
    event_id      TEXT PRIMARY KEY NOT NULL,  -- 全局事件编号
    -- 事件所属工单编号。看板按此编号查询一张任务卡的完整时间线。
    run_id        INTEGER NOT NULL REFERENCES workflow_runs(run_id),  -- 所属任务编号
    -- 每张工单从 1 开始递增的事件序号，用作增量查询游标，独立于任务版本和消息位置。
    seq           INTEGER NOT NULL CHECK (seq > 0),  -- 任务内事件序号
    -- 事件名称，既包括状态机事件，也包括 SUBMITTED、STEP_RECLAIMED 等通知。
    event_type    TEXT NOT NULL,  -- 事件类型
    -- 产生事件时的任务快照版本，便于看板判断是否需要重新读取任务。
    run_version   INTEGER NOT NULL CHECK (run_version > 0),  -- 事件发生时的任务版本
    -- 需去重的用户命令编号，与 run_id、event_type 联合去重。内部事件可为空。
    request_id    TEXT,  -- 触发事件的请求编号
    -- 可展示的事件摘要。不得保存密钥、完整日志或原始模型响应。
    detail        TEXT NOT NULL,  -- 可展示的事件摘要
    -- 事件随业务变更一起写入数据库的时间，待投递队列按此时间排序。
    created_at     TEXT NOT NULL CHECK (created_at IS datetime(created_at, '+0 seconds')),  -- 事件写入时间（UTC+8）
    -- 确认事件投递成功的时间。为空表示尚未确认，已投递的记录仍保留供时间线查询。
    dispatched_at  TEXT CHECK (dispatched_at IS datetime(dispatched_at, '+0 seconds')),  -- 投递确认时间（UTC+8）
    UNIQUE (run_id, seq),
    UNIQUE (run_id, event_type, request_id)
);
CREATE INDEX IF NOT EXISTS workflow_pending_events ON workflow_outbox(created_at)
    WHERE dispatched_at IS NULL;

-- 供数据库客户端直接查询的中文字段字典。序号从 1 开始，按建表顺序排列。
-- 离线初始化只替换这个只读视图，查询时不读取业务记录，也不扫描表结构。
DROP VIEW IF EXISTS column_descriptions;
CREATE VIEW column_descriptions (table_name, ordinal_position, column_name, description) AS
VALUES
    ('workflow_usage_batches', 1, 'invocation_id', '执行尝试编号，与 ExecutionJournal.begin 的返回值相同。接管旧结果沿用原编号。'),
    ('workflow_usage_batches', 2, 'granularity', 'CALL 保存模型调用明细，TURN 只保存一次 SDK 输入的汇总。同一尝试只能选一种。'),
    ('workflow_usage_batches', 3, 'expected_count', '应有的计量记录数。NULL 表示尚未核实范围，0 只用于能证明没有消耗的尝试。'),

    ('workflow_model_calls', 1, 'id', '本地明细主键，仅用于定位行。重复上报按执行尝试编号和来源编号去重。'),
    ('workflow_model_calls', 2, 'invocation_id', '关联计量批次，再通过执行日志找到任务和步骤。失败和重试的费用也保留。'),
    ('workflow_model_calls', 3, 'granularity', '计量粒度。复合外键保证与批次一致，防止将整轮汇总再次叠加到明细上。'),
    ('workflow_model_calls', 4, 'source_call_id', '来源稳定编号。逐次计量使用会话和模型消息标识，整轮汇总固定为 @turn。'),
    ('workflow_model_calls', 5, 'provider', '实际计费供应商或计费路由，不存服务地址和密钥。'),
    ('workflow_model_calls', 6, 'model', '本次调用的模型标识，与供应商和计价时间共同决定价格。'),
    ('workflow_model_calls', 7, 'input_tokens', '未缓存输入数量。无法拆分的整轮汇总将三类输入一起留空。'),
    ('workflow_model_calls', 8, 'cache_read_tokens', '命中缓存的输入数量，已从普通输入中剔除。'),
    ('workflow_model_calls', 9, 'cache_write_tokens', '单列的缓存写入数量。未单列时由适配器确认统计口径。'),
    ('workflow_model_calls', 10, 'output_tokens', '模型输出数量，已包含在输出中的推理 Token 不再累加。'),
    ('workflow_model_calls', 11, 'total_tokens', '来源总用量。能拆分输入时必须等于四项之和。'),
    ('workflow_model_calls', 12, 'duration_ms', '本条记录的耗时，单位毫秒。未观测时留空，不能用整轮时间代替每次请求。'),
    ('workflow_model_calls', 13, 'price_version', '计价时匹配的不可变价目版本。缺少可核实单价时整组金额字段为空。'),
    ('workflow_model_calls', 14, 'cost_amount', '估算金额，以十亿分之一货币单位保存。NULL 表示未定价，0 表示已知零费用。'),
    ('workflow_model_calls', 15, 'currency', '计价币种，例如 CNY。跨币种必须分组，不自动换算。'),
    ('workflow_model_calls', 16, 'created_at', '用量事件发生时间，固定东八区，精确到秒。不得将历史补录时间当成计价时间。'),

    ('workflow_runs',  1, 'run_id', '任务编号，例如 AG-17 对应 17'),
    ('workflow_runs',  2, 'session_id', '任务的逻辑会话编号，同一任务的修复轮沿用'),
    ('workflow_runs',  3, 'harness_profile', '任务绑定的执行配置，例如 ds_v1 或 local_v1'),
    ('workflow_runs',  4, 'external_session_id', '当前执行步骤绑定的 SDK 会话编号，切换到写测试或修复时清空'),
    ('workflow_runs',  5, 'submitted_by', '任务提交人，由服务端确认身份'),
    ('workflow_runs',  6, 'request_id', '创建任务的幂等键，同一提交人重试时复用'),
    ('workflow_runs',  7, 'title', '任务标题，最多 100 个字符'),
    ('workflow_runs',  8, 'criteria', '验收条件，最多 800 个字符'),
    ('workflow_runs',  9, 'kind', '任务分类，例如缺陷修复、优化或测试'),
    ('workflow_runs', 10, 'priority', '看板优先级，可选高、中、低'),
    ('workflow_runs', 11, 'agent', 'Agent 角色，例如 Code Agent'),
    ('workflow_runs', 12, 'repository', '完整 Git 地址，由服务端校验'),
    ('workflow_runs', 13, 'target_branch', '目标分支，例如 main'),
    ('workflow_runs', 14, 'status', '任务阶段，初始为 PENDING'),
    ('workflow_runs', 15, 'version', '任务快照版本，防止基于过时状态提交结果'),
    ('workflow_runs', 16, 'retries_left', '剩余修复次数，接管原步骤不扣减'),
    ('workflow_runs', 17, 'candidate_sha', '当前候选提交号，未提交候选时为空'),
    ('workflow_runs', 18, 'created_at', '任务创建时间（UTC+8）'),
    ('workflow_runs', 19, 'updated_at', '任务更新时间（UTC+8）'),

    ('workflow_steps',  1, 'run_id', '所属任务编号，关联 workflow_runs.run_id'),
    ('workflow_steps',  2, 'step_id', '任务内步骤编号，例如 execute-1，接管时沿用原编号'),
    ('workflow_steps',  3, 'kind', '步骤类型，决定执行、验收、交付或核对'),
    ('workflow_steps',  4, 'status', '步骤执行状态，可为 PENDING、RUNNING、SUCCEEDED 或 FAILED'),
    ('workflow_steps',  5, 'owner', '当前持有租约的 Worker，仅在 RUNNING 时填写'),
    ('workflow_steps',  6, 'epoch', '领取代次，初始为 0，领取或接管加 1，续租不变'),
    ('workflow_steps',  7, 'lease_until', '租约到期时间（UTC+8），与 lease_fraction 合起来判断到期'),
    ('workflow_steps',  8, 'turn_id', '关联的执行轮次编号，仅 EXECUTE 可填写'),
    ('workflow_steps',  9, 'error', '脱敏后的失败原因，供看板展示'),
    ('workflow_steps', 10, 'created_at', '步骤入队时间（UTC+8），同一步重领时保持不变'),
    ('workflow_steps', 11, 'updated_at', '步骤更新时间（UTC+8），领取、接管或提交结果时更新'),
    ('workflow_steps', 12, 'lease_fraction', '租约毫秒尾数，三位数字，与 lease_until 合起来判断到期'),

    ('workflow_steps', 13, 'max_attempts', '同一步最多登记的 Agent 尝试数，含首次，与验收修复次数独立'),
    ('workflow_steps', 14, 'next_retry_at', '最早可重新领取的整秒时间（UTC+8），未安排延迟重试时为空'),

    ('workflow_steps', 15, 'purpose', '执行用途，开发、编写测试或按报告修复'),
    ('workflow_agent_turns',  1, 'run_id', '所属任务编号，与步骤编号一起定位工作'),
    ('workflow_agent_turns',  2, 'step_id', '调用 SDK 的执行步骤，同一步可以有多次尝试'),
    ('workflow_agent_turns',  3, 'turn_id', '确认成功后的轮次标识，供步骤提交核对'),
    ('workflow_agent_turns',  4, 'epoch', '登记时的领取代次，同一代次只能登记一次'),
    ('workflow_agent_turns',  5, 'status', '执行尝试状态，已登记、成功、确定失败或结果未知'),
    ('workflow_agent_turns',  6, 'external_turn', '外部 SDK 会话内的轮次序号'),
    ('workflow_agent_turns',  7, 'prompt_chars', '输入字符数，不记录正文'),
    ('workflow_agent_turns',  8, 'answer_chars', '回答字符数，未成功时为空'),
    ('workflow_agent_turns',  9, 'started_at', '调用登记时间（UTC+8），登记后才发送输入'),
    ('workflow_agent_turns', 10, 'completed_at', '成功、失败或结果未知的记录时间（UTC+8）'),
    ('workflow_agent_turns', 11, 'sdk_session_id', '调用前的 SDK 句柄，成功后才绑定到任务'),
    ('workflow_agent_turns', 12, 'invocation_id', '一次尝试的固定追踪号，成功后也不替换'),
    ('workflow_agent_turns', 13, 'attempt_no', '步骤内的实际尝试序号，从一开始'),
    ('workflow_agent_turns', 14, 'worker_id', '发起调用的 Worker，旧库缺失时为空'),
    ('workflow_agent_turns', 15, 'harness_profile', '发起调用时的执行配置'),
    ('workflow_agent_turns', 16, 'error_code', '失败或结果未知的稳定分类'),
    ('workflow_agent_turns', 17, 'error_message', '脱敏后的失败说明，至多五百字符'),
    ('workflow_agent_turns', 18, 'retryable', '是否已有证据证明可以安全重做，仍需检查次数限制和时间'),
    ('workflow_agent_turns', 19, 'finish_reason', '外部 SDK 的结束原因'),
    ('workflow_agent_turns', 20, 'result_ref', '结果或核验凭据的受控引用'),
    ('workflow_agent_turns', 21, 'adopted_epoch', '采纳旧成功凭据的领取代次，原始代次不变'),

    ('workflow_candidates',  1, 'run_id', '所属任务编号，与 candidate_sha 组成主键'),
    ('workflow_candidates',  2, 'candidate_sha', '候选提交号，完整 Git 提交哈希'),
    ('workflow_candidates',  3, 'step_id', '产出候选的步骤编号，每步最多一个候选'),
    ('workflow_candidates',  4, 'source_branch', '候选提交所在分支，作为草稿 PR 的源分支'),
    ('workflow_candidates',  5, 'diff_ref', '代码差异引用，由服务端解析'),
    ('workflow_candidates',  6, 'created_at', '候选登记时间（UTC+8）'),

    ('workflow_reports',  1, 'report_id', '验收报告编号，同一候选复测时生成新编号'),
    ('workflow_reports',  2, 'run_id', '所属任务编号'),
    ('workflow_reports',  3, 'candidate_sha', '被验收的提交号，报告仅适用于这个版本'),
    ('workflow_reports',  4, 'verdict', '验收结论，通过、失败或证据不足'),
    ('workflow_reports',  5, 'checks_json', '逐项检查结果，JSON 数组包含检查项及是否通过'),
    ('workflow_reports',  6, 'evidence_ref', '验收证据引用，用于查阅原始日志或报告'),
    ('workflow_reports',  7, 'created_at', '报告生成时间（UTC+8）'),

    ('workflow_approvals',  1, 'run_id', '所属任务编号'),
    ('workflow_approvals',  2, 'candidate_sha', '被审批的提交号，候选变化后需要重新审批'),
    ('workflow_approvals',  3, 'report_id', '审批依据的报告编号，指向具体的验收报告'),
    ('workflow_approvals',  4, 'report_verdict', '报告通过标志，固定为 PASS'),
    ('workflow_approvals',  5, 'request_id', '审批请求幂等键，重发同一决定时复用'),
    ('workflow_approvals',  6, 'reviewer', '授权来源，自动验收使用 system:verifier'),
    ('workflow_approvals',  7, 'decision', '审批决定，APPROVE 同意交付，REJECT 拒绝'),
    ('workflow_approvals',  8, 'comment', '审批意见，可留空'),
    ('workflow_approvals',  9, 'created_at', '审批时间（UTC+8）'),

    ('workflow_operations',  1, 'operation_id', '交付操作编号，结果未知时沿用该编号核对'),
    ('workflow_operations',  2, 'run_id', '所属任务编号，确定交付仓库和目标分支'),
    ('workflow_operations',  3, 'candidate_sha', '获批的提交号，用于核对远端实际提交'),
    ('workflow_operations',  4, 'decision', '交付授权决定，固定为 APPROVE'),
    ('workflow_operations',  5, 'status', '交付状态，UNKNOWN 时先核对远端'),
    ('workflow_operations',  6, 'pr_number', '草稿 PR 编号，确认交付时必填'),
    ('workflow_operations',  7, 'pr_url', '草稿 PR 链接，确认交付时必填'),
    ('workflow_operations',  8, 'remote_sha', '远端源分支的头提交号，确认交付时须与候选一致'),
    ('workflow_operations',  9, 'created_at', '交付登记时间（UTC+8）'),
    ('workflow_operations', 10, 'updated_at', '交付更新时间（UTC+8）'),

    ('workflow_outbox',  1, 'event_id', '全局事件编号，消费者据此去重'),
    ('workflow_outbox',  2, 'run_id', '所属任务编号，用于查询任务时间线'),
    ('workflow_outbox',  3, 'seq', '任务内事件序号，从 1 递增，用作分页游标'),
    ('workflow_outbox',  4, 'event_type', '事件类型，例如 SUBMITTED 或 CLAIMED'),
    ('workflow_outbox',  5, 'run_version', '事件发生时的任务版本，用于判断是否刷新任务'),
    ('workflow_outbox',  6, 'request_id', '触发事件的请求编号，内部事件可为空'),
    ('workflow_outbox',  7, 'detail', '可展示的事件摘要，不包含密钥和原始响应'),
    ('workflow_outbox',  8, 'created_at', '事件写入时间（UTC+8）'),
    ('workflow_outbox',  9, 'dispatched_at', '投递确认时间（UTC+8），为空表示尚未确认');

COMMIT;
