-- SQLite 离线初始化。在 agent-core 目录执行以下两条命令。
-- mkdir -p data
-- sqlite3 -bail data/sessions-v2.sqlite3 < sql/schema.sql
-- 可重复执行，保留已有记录。此脚本只补齐缺失的对象，不迁移旧表字段。

PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;

-- Python 对应 session/session.py 的 Session，由 InMemorySession 在运行时持有消息。
-- 一个会话可以有多轮问答，也允许先保存一个空会话。
CREATE TABLE IF NOT EXISTS sessions (
    -- 会话主键。创建任务时先登记空会话，后续每次执行或修复都用同一编号恢复历史。
    session_id TEXT PRIMARY KEY NOT NULL
);

-- Python 对应 contracts.py 的 Message。session_id 和 position 由仓储写入。
-- position 从 0 开始，在整个会话内递增。每次用户提问产生一个 turn_id，
-- 同轮的所有工具调用和回答共用该 ID。会话级系统消息可以没有 turn_id。
CREATE TABLE IF NOT EXISTS messages (
    -- 消息所属会话，取自 Session.session_id。与 position 共同定位一条消息。
    session_id  TEXT NOT NULL REFERENCES sessions(session_id),
    -- 会话内从 0 开始的连续下标。每追加一条消息加 1，跨轮次继续计数，写入时由仓储分配。
    position    INTEGER NOT NULL,
    -- 一次 engine.run 生成的轮次号，同轮的提问、工具往返和回答共用。会话级系统消息可为空。
    turn_id     TEXT,
    -- 消息来源。system 提供指令，user 提问，assistant 回答或请求工具，tool 返回执行结果。
    role        TEXT NOT NULL CHECK (role IN ('system', 'user', 'assistant', 'tool')),
    -- 问答保存正文，工具请求保存参数 JSON，工具响应保存执行结果。
    text        TEXT NOT NULL,
    -- 配对一次工具请求与结果。同轮可有多次调用，普通消息为空。
    call_id     TEXT,
    -- 工具注册名，请求和结果使用相同名称。没有调用工具的消息留空。
    tool_name   TEXT,
    -- 模型适配器回放助手消息所需的原始数据，可能含扩展字段。无需回放时可为空。
    raw_message TEXT,
    PRIMARY KEY (session_id, position)
);

-- 同一轮只有一条用户提问。工具消息和助手消息不受该唯一索引限制。
CREATE UNIQUE INDEX IF NOT EXISTS unique_turn_question
    ON messages(session_id, turn_id)
    WHERE role = 'user' AND turn_id IS NOT NULL;

-- Python 对应 session/summary_store.py 的 Checkpoint，查询键由 SummaryStore 提供。
-- 每个会话和摘要策略只保留最新的检查点，原始消息仍在 messages 中。
CREATE TABLE IF NOT EXISTS context_summaries (
    -- 被摘要的会话编号。与 policy 共同定位检查点，原文仍按此编号从 messages 读取。
    session_id TEXT NOT NULL,
    -- 摘要策略标识。更换不兼容的模型或提示词版本时切换此值，隔离旧检查点。
    policy     TEXT NOT NULL,
    -- 已处理原文的右开边界，下一段从该 position 开始。例如 stop=8 时已处理下标 0～7。
    stop       INTEGER NOT NULL CHECK (stop > 0),
    -- 历次增量合并后的摘要正文，对应 Checkpoint.text。发送给模型时再添加背景提示。
    summary    TEXT NOT NULL,
    -- 原始消息前缀 history[:stop] 的 SHA-256 指纹，复用摘要前用于核对原文是否变化。
    digest     TEXT NOT NULL,
    -- 同一会话和策略下从 1 递增的检查点版本，保存前核对旧版本，避免覆盖并发更新。
    version    INTEGER NOT NULL CHECK (version > 0),
    PRIMARY KEY (session_id, policy)
);

-- 以下为任务看板的持久化设计。时间一律用 UTC Unix 毫秒，避免跨时区比较租约。
-- 下方七张表的实体都在 workflow/entities.py 中。WorkflowRun 从 TaskSpec 继承七个任务输入字段。
-- 一张任务卡对应一个工作流实例，run_id 同时作为看板任务编号。
-- 先插入空 sessions 行，再在同一事务内插入任务。普通 CLI 会话不必拥有任务。
CREATE TABLE IF NOT EXISTS workflow_runs (
    -- 任务自增主键。看板显示 AG-17 时这里存 17，后续步骤、候选和事件都按此编号关联。
    run_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    -- 任务独占的主会话。首次执行与后续修复共享历史，每次提问另有 turn_id。
    session_id    TEXT NOT NULL UNIQUE REFERENCES sessions(session_id),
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
    -- 关联本次 EXECUTE 已保存的对话轮次，配合任务的 session_id 查询消息。其他步骤留空。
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
