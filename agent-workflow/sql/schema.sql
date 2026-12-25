-- SQLite 离线初始化。在 agent-workflow/ 执行以下两条命令。
-- mkdir -p data
-- sqlite3 -bail data/workflow.sqlite3 < sql/schema.sql
-- 可重复执行，保留已有记录。此脚本只补齐缺失的对象，不迁移旧表字段。

PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;

-- 时间一律用 UTC Unix 毫秒，避免跨时区比较租约。
-- 任务实体见 workflow/entities.py。WorkflowRun 从 TaskSpec 继承七个任务输入字段。
-- 一张任务卡对应一个工作流实例，run_id 同时作为看板任务编号。
-- session_id 为跨 SDK 的逻辑标识，任务提交不需要创建或访问会话表。
CREATE TABLE IF NOT EXISTS workflow_runs (
    -- 任务自增主键。看板显示 AG-17 时这里存 17，后续步骤、候选和事件都按此编号关联。
    run_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    -- 任务独占的主会话。首次执行与后续修复共享历史，每次提问另有 turn_id。
    session_id    TEXT NOT NULL UNIQUE CHECK (length(trim(session_id)) > 0),
    -- 工单创建时绑定的服务端执行配置。调整默认值不改变已有任务的 SDK。
    harness_profile TEXT NOT NULL DEFAULT 'local_v1' CHECK (length(trim(harness_profile)) > 0),
    -- DeepSeek 返回的会话标识。首次提交输入前持久化，修复步骤从该会话恢复。
    external_session_id TEXT CHECK (external_session_id IS NULL OR length(trim(external_session_id)) > 0),
    -- 服务端确认的提交人身份，用于筛选本人任务及区分不同用户的创建请求。
    submitted_by  TEXT NOT NULL,
    -- 创建请求的幂等键。同一提交人重发同一次请求时复用，内容一致时返回已有任务。
    request_id    TEXT NOT NULL,
    -- 看板标题，也是执行提示词中的任务名称。去除首尾空格后保留 1～100 个字符。
    title         TEXT NOT NULL CHECK (length(trim(title)) BETWEEN 1 AND 100),
    -- 用户给出的验收条件，用于指导执行与独立检查。去除首尾空格后保留 1～800 个字符。
    criteria      TEXT NOT NULL CHECK (length(trim(criteria)) BETWEEN 1 AND 800),
    -- 任务的业务分类，例如缺陷修复。Worker 按 workflow_steps.kind 分派具体工作。
    kind          TEXT NOT NULL CHECK (kind IN ('新功能', '缺陷修复', '优化', '文档', '测试')),
    -- 看板显示的优先级。当前 Worker 按可领取步骤的创建时间排序。
    priority      TEXT NOT NULL CHECK (priority IN ('高', '中', '低')),
    -- 任务选择的 Agent 角色。实际可用的模型、工具和权限由服务端控制。
    agent         TEXT NOT NULL CHECK (agent IN ('Code Agent', 'Core Agent', 'Test Agent', 'Docs Agent', 'Ops Agent')),
    -- 服务端登记的仓库标识，通过受控配置解析，禁止直接当作用户指定的本地目录。
    repository    TEXT NOT NULL,
    -- 草稿 PR 希望合入的目标分支，例如 main。提交所在的源分支记录在候选表中。
    target_branch TEXT NOT NULL,
    -- 整张任务卡的阶段，对应 WorkflowState。从 PENDING 开始，按状态机事件流转。
    status        TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN (
        'PENDING', 'EXECUTING', 'VERIFYING', 'WAITING_APPROVAL', 'DELIVERING',
        'UNKNOWN', 'BLOCKED', 'READY', 'CANCELLED'
    )),
    -- 任务快照版本，从 1 开始。写入时比较并递增，用于拒绝基于旧快照的更新。
    version       INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    -- 验收失败后还可安排的修复次数。过期接管同一步不扣减，引擎循环步数另计。
    retries_left  INTEGER NOT NULL DEFAULT 1 CHECK (retries_left >= 0),
    -- 当前候选的完整提交号。初始为空，先登记候选再切换指针，旧提交及报告仍可追溯。
    candidate_sha TEXT,
    -- 用户首次提交任务的时间，重发同一创建请求时保持原值。
    created_at    INTEGER NOT NULL,
    -- 任务最近一次更新的时间，看板按此字段倒序展示，同一毫秒再按 run_id 排序。
    updated_at    INTEGER NOT NULL,
    UNIQUE (submitted_by, request_id),
    FOREIGN KEY (run_id, candidate_sha) REFERENCES workflow_candidates(run_id, candidate_sha),
    CHECK (status NOT IN ('VERIFYING','WAITING_APPROVAL','DELIVERING','UNKNOWN','READY','CANCELLED')
           OR candidate_sha IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS workflow_board ON workflow_runs(status, updated_at DESC, run_id DESC);

-- WorkflowStep 记录一项工作。同一任务可以有 execute-1、verify-1、execute-2 等多个步骤。
-- 重领同一步时保留 step_id 并递增 epoch。修复另建步骤、生成新 turn_id，继续使用原会话。
CREATE TABLE IF NOT EXISTS workflow_steps (
    -- 所属工单编号。与 step_id 共同定位步骤，不同工单都可以有 execute-1。
    run_id      INTEGER NOT NULL REFERENCES workflow_runs(run_id),
    -- 工单内的步骤编号。重领仍用原编号，新的修复步骤另取编号，例如 execute-2。
    step_id     TEXT NOT NULL,
    -- Worker 要执行的动作。EXECUTE 生成或修复提交，VERIFY 验收，DELIVER 交付，RECONCILE 核对远端。
    kind        TEXT NOT NULL CHECK (kind IN ('EXECUTE','VERIFY','DELIVER','RECONCILE')),
    -- 单个步骤的运行状态。验收步骤可以成功完成检查，同时报告结论为 FAIL。
    status      TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING','RUNNING','SUCCEEDED','FAILED')),
    -- 当前持有租约的 Worker 标识。只在 RUNNING 时有值，结束本次领取后清空。
    owner       TEXT,
    -- 本步骤的领取代次。初值 0，成功领取或接管时加 1，续租不增加。用于识别过期票据。
    epoch       INTEGER NOT NULL DEFAULT 0 CHECK (epoch >= 0),
    -- 租约截止时间。当前时间大于或等于该值时旧票据失效，未运行的步骤为空。
    lease_until INTEGER,
    -- 关联本次 EXECUTE 已保存的对话轮次，交给对应 SDK 配合 session_id 查询。其他步骤留空。
    turn_id     TEXT,
    -- 受阻或失败时供看板展示的脱敏原因。没有错误时为空。
    error       TEXT,
    -- 本步骤入队时间，查询候选步骤时用于排序。重新领取同一步时保留原值。
    created_at  INTEGER NOT NULL,
    -- 步骤最近一次变更时间，例如领取、接管或提交结果的时间。
    updated_at  INTEGER NOT NULL,
    PRIMARY KEY (run_id, step_id),
    UNIQUE (run_id, turn_id),
    CHECK (turn_id IS NULL OR kind = 'EXECUTE'),
    CHECK ((status = 'RUNNING' AND owner IS NOT NULL AND lease_until IS NOT NULL AND epoch > 0)
        OR (status <> 'RUNNING' AND owner IS NULL AND lease_until IS NULL))
);
CREATE INDEX IF NOT EXISTS workflow_claim ON workflow_steps(status, lease_until, created_at);

-- 只记录外部 SDK 的执行凭据。每个执行步骤只能登记一次调用意图。
CREATE TABLE IF NOT EXISTS workflow_agent_turns (
    -- 任务和步骤联合标识一次逻辑执行。重领同一步不得自动再次调用服务。
    run_id      INTEGER NOT NULL,
    step_id     TEXT NOT NULL,
    -- 本地追踪编号。用于 StepResult.turn_id，不复用 SDK 的 session_id。
    turn_id     TEXT NOT NULL UNIQUE,
    -- 登记意图时的租约代次，用于恢复核对。
    epoch       INTEGER NOT NULL CHECK (epoch > 0),
    -- STARTED 也包含结果尚不确定的调用，须人工核实，不能按失败自动重放。
    status      TEXT NOT NULL CHECK (status IN ('STARTED', 'COMPLETED')),
    -- 对应 SDK 最后一个 turn/end 的序号。外部编号可能只在该会话内唯一。
    external_turn INTEGER,
    -- 只记录输入输出长度，不把用户原文、密钥、文件或原始通知复制到工作流表。
    prompt_chars INTEGER NOT NULL CHECK (prompt_chars >= 0),
    answer_chars INTEGER CHECK (answer_chars >= 0),
    -- 记录调用意图和确认结果的 UTC 毫秒时间。
    started_at INTEGER NOT NULL,
    completed_at INTEGER,
    PRIMARY KEY (run_id, step_id),
    FOREIGN KEY (run_id, step_id) REFERENCES workflow_steps(run_id, step_id),
    CHECK ((status = 'STARTED' AND completed_at IS NULL AND answer_chars IS NULL)
        OR (status = 'COMPLETED' AND completed_at IS NOT NULL AND answer_chars IS NOT NULL))
);

-- Candidate 记录执行步骤实际产出的提交。修复产生新提交后，旧报告不能证明新提交已通过。
CREATE TABLE IF NOT EXISTS workflow_candidates (
    -- 候选所属工单。与 candidate_sha 共同标识本任务的一个具体代码版本。
    run_id        INTEGER NOT NULL,
    -- 在工作区核实的完整 Git 提交号，40 或 64 位小写十六进制字符。验收和审批均绑定此值。
    candidate_sha TEXT NOT NULL CHECK (length(candidate_sha) IN (40,64) AND candidate_sha NOT GLOB '*[^0-9a-f]*'),
    -- 产出该候选的执行步骤编号。每个工单的同一步最多登记一个候选。
    step_id       TEXT NOT NULL,
    -- 承载候选提交的源分支，例如 agent/17。交付时与工单的目标分支配对。
    source_branch TEXT NOT NULL,
    -- 受控的代码差异引用，由服务端解析并脱敏展示，不能作为任意文件路径打开。
    diff_ref      TEXT NOT NULL,
    -- 候选版本登记时间，用于追溯各次修复产生的提交。
    created_at    INTEGER NOT NULL,
    PRIMARY KEY (run_id, candidate_sha),
    UNIQUE (run_id, step_id),
    FOREIGN KEY (run_id, step_id) REFERENCES workflow_steps(run_id, step_id)
);

-- VerificationReport 保存一次验收结论，多项 CheckResult 序列化到同一行的 checks_json 中。
CREATE TABLE IF NOT EXISTS workflow_reports (
    -- 一次独立验收的唯一报告编号。同一候选可以复测，审批需要准确引用其中一份。
    report_id     TEXT PRIMARY KEY NOT NULL,
    -- 被验收的工单编号。与 candidate_sha 共同关联实际检查的候选。
    run_id        INTEGER NOT NULL,
    -- 本次实际检查的完整提交号。修复产生新提交后，旧报告只适用于原版本。
    candidate_sha TEXT NOT NULL,
    -- 整份报告的结论。PASS 通过，FAIL 确认失败，INCONCLUSIVE 表示证据不足。
    verdict       TEXT NOT NULL CHECK (verdict IN ('PASS','FAIL','INCONCLUSIVE')),
    -- 逐项检查结果的 JSON 数组，对应 VerificationReport.checks。每项包含 label 和 passed。
    checks_json   TEXT NOT NULL CHECK (json_valid(checks_json) AND json_type(checks_json) = 'array'),
    -- 验收器保存的原始日志或报告的受控引用，供复核时查阅。
    evidence_ref  TEXT NOT NULL,
    -- 报告生成时间。未做人工决定时，用它选取当前候选最近的一份报告。
    created_at    INTEGER NOT NULL,
    CHECK (verdict <> 'PASS' OR json_array_length(checks_json) > 0),
    UNIQUE (run_id, candidate_sha, report_id, verdict),
    FOREIGN KEY (run_id, candidate_sha) REFERENCES workflow_candidates(run_id, candidate_sha)
);

-- Approval 绑定一个任务的一个候选和一份通过报告。相反决定并发时主键只允许一条。
CREATE TABLE IF NOT EXISTS workflow_approvals (
    -- 被审批的工单编号。与 candidate_sha 组成主键，防止同一版本写入两次决定。
    run_id         INTEGER NOT NULL,
    -- 审批人实际审阅的完整提交号。新候选需要重新验收和审批。
    candidate_sha  TEXT NOT NULL,
    -- 审批时依据的具体报告编号，后续复测不会改变这次决定的依据。
    report_id      TEXT NOT NULL,
    -- 固定为 PASS，与报告复合外键一起保证只对通过验收的候选作出人工决定。
    report_verdict TEXT NOT NULL DEFAULT 'PASS' CHECK (report_verdict = 'PASS'),
    -- 本次审批请求的幂等键。同一工单内重发相同请求时复用，独立于创建请求。
    request_id     TEXT NOT NULL,
    -- 服务端认证的审批人身份，用于追溯谁作出了决定。
    reviewer       TEXT NOT NULL,
    -- 人工决定。APPROVE 授权交付已审阅的候选，REJECT 拒绝该版本。
    decision       TEXT NOT NULL CHECK (decision IN ('APPROVE','REJECT')),
    -- 审批人补充的意见或拒绝理由，未填写时为空。
    comment        TEXT,
    -- 人工决定写入时间，记录本次授权或拒绝的发生时刻。
    created_at     INTEGER NOT NULL,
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
    operation_id  TEXT PRIMARY KEY NOT NULL,
    -- 交付所属工单，提供目标仓库与目标分支。与 candidate_sha 一起限定一次交付。
    run_id        INTEGER NOT NULL,
    -- 获批并准备交付的完整提交号。确认成功前必须与远端实际提交号一致。
    candidate_sha TEXT NOT NULL,
    -- 固定为 APPROVE，通过复合外键保证该任务的该候选已获人工批准。
    decision      TEXT NOT NULL DEFAULT 'APPROVE' CHECK (decision = 'APPROVE'),
    -- 单次交付进度。UNKNOWN 表示结果未确认，需先查询远端，CONFLICT 表示发现冲突。
    status        TEXT NOT NULL CHECK (status IN ('PENDING','SENDING','UNKNOWN','CONFIRMED','CONFLICT')),
    -- 目标仓库中草稿 PR 的正整数编号。确认交付前可能未知，CONFIRMED 时必填。
    pr_number     INTEGER CHECK (pr_number > 0),
    -- 远端草稿 PR 的访问地址，尚未取得时可为空，确认交付时必填。
    pr_url        TEXT,
    -- 从远端读到的 PR 源分支头提交号，尚未查询到时可为空。用于核对交付版本。
    remote_sha    TEXT,
    -- 首次登记交付意图的时间，后续核对沿用同一条记录。
    created_at    INTEGER NOT NULL,
    -- 最近一次发送、核对或更新交付状态的时间。
    updated_at    INTEGER NOT NULL,
    UNIQUE (run_id, candidate_sha),
    FOREIGN KEY (run_id, candidate_sha, decision) REFERENCES workflow_approvals(run_id, candidate_sha, decision),
    CHECK (status <> 'CONFIRMED' OR
          (pr_number IS NOT NULL AND pr_url IS NOT NULL AND remote_sha IS NOT NULL AND remote_sha = candidate_sha))
);

-- OutboxEvent 与业务变更在同一事务中写入。保留已投递的行，同时作为看板的事件时间线。
-- seq 为每个任务独立递增的游标。事件 ID 用于消费去重，和 turn_id、call_id 无关。
CREATE TABLE IF NOT EXISTS workflow_outbox (
    -- 全局唯一的事件编号。同一事件可能重复投递，消费者据此去重。
    event_id      TEXT PRIMARY KEY NOT NULL,
    -- 事件所属工单编号。看板按此编号查询一张任务卡的完整时间线。
    run_id        INTEGER NOT NULL REFERENCES workflow_runs(run_id),
    -- 每张工单从 1 开始递增的事件序号，用作增量查询游标，独立于任务版本和消息位置。
    seq           INTEGER NOT NULL CHECK (seq > 0),
    -- 事件名称，既包括状态机事件，也包括 SUBMITTED、STEP_RECLAIMED 等通知。
    event_type    TEXT NOT NULL,
    -- 产生事件时的任务快照版本，便于看板判断是否需要重新读取任务。
    run_version   INTEGER NOT NULL CHECK (run_version > 0),
    -- 需去重的用户命令编号，与 run_id、event_type 联合去重。内部事件可为空。
    request_id    TEXT,
    -- 可展示的事件摘要。不得保存密钥、完整日志或原始模型响应。
    detail        TEXT NOT NULL,
    -- 事件随业务变更一起写入数据库的时间，待投递队列按此时间排序。
    created_at    INTEGER NOT NULL,
    -- 确认事件投递成功的时间。为空表示尚未确认，已投递的记录仍保留供时间线查询。
    dispatched_at INTEGER,
    UNIQUE (run_id, seq),
    UNIQUE (run_id, event_type, request_id)
);
CREATE INDEX IF NOT EXISTS workflow_pending_events ON workflow_outbox(created_at)
    WHERE dispatched_at IS NULL;

COMMIT;
