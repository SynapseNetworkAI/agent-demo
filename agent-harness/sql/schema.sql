-- SQLite 离线初始化。在 agent-harness/ 执行以下两条命令。
-- mkdir -p data
-- sqlite3 -bail data/sessions.sqlite3 < sql/schema.sql
-- 可重复执行，保留已有记录。只补齐缺失的表和索引，刷新字段说明视图。
-- 在 DBeaver 中打开视图 column_descriptions，或按表名查询。
-- SELECT * FROM column_descriptions WHERE table_name = 'messages' ORDER BY ordinal_position;

PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;

-- Python 对应 session/session.py 的 Session，由 InMemorySession 在运行时持有消息。
-- 一个会话可以有多轮问答，也允许先保存一个空会话。
CREATE TABLE IF NOT EXISTS sessions (
    -- 自研 SDK 生成独立编号，首次成功后登记。对应 Workflow 的 external_session_id。
    session_id TEXT PRIMARY KEY NOT NULL  -- 会话编号
);

-- Python 对应 contracts.py 的 Message。session_id 和 position 由仓储写入。
-- position 从 0 开始，在整个会话内递增。每次用户提问产生一个 turn_id，
-- 同轮的所有工具调用和回答共用该 ID。会话级系统消息可以没有 turn_id。
CREATE TABLE IF NOT EXISTS messages (
    -- 消息所属会话，取自 Session.session_id。与 position 共同定位一条消息。
    session_id  TEXT NOT NULL REFERENCES sessions(session_id),  -- 所属会话编号
    -- 会话内从 0 开始的连续下标。每追加一条消息加 1，跨轮次继续计数，写入时由仓储分配。
    position    INTEGER NOT NULL,  -- 会话内消息位置，从 0 开始
    -- 一次 engine.run 生成的轮次号，同轮的提问、工具往返和回答共用。会话级系统消息可为空。
    turn_id     TEXT,  -- 问答轮次编号
    -- 消息来源。system 提供指令，user 提问，assistant 回答或请求工具，tool 返回执行结果。
    role        TEXT NOT NULL CHECK (role IN ('system', 'user', 'assistant', 'tool')),  -- 消息角色
    -- 问答保存正文，工具请求保存参数 JSON，工具响应保存执行结果。
    text        TEXT NOT NULL,  -- 消息正文或工具数据
    -- 配对一次工具请求与结果。同轮可有多次调用，普通消息为空。
    call_id     TEXT,  -- 工具调用编号
    -- 工具注册名，请求和结果使用相同名称。没有调用工具的消息留空。
    tool_name   TEXT,  -- 工具注册名
    -- 模型适配器回放助手消息所需的原始数据，可能含扩展字段。无需回放时可为空。
    raw_message TEXT,  -- 模型原始消息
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
    session_id TEXT NOT NULL,  -- 所属会话编号
    -- 摘要策略标识。更换不兼容的模型或提示词版本时切换此值，隔离旧检查点。
    policy     TEXT NOT NULL,  -- 摘要策略标识
    -- 摘要覆盖范围的右开边界。stop=8 表示下一段从 position=8 开始，系统前缀仍单独保留。
    stop       INTEGER NOT NULL CHECK (stop > 0),  -- 下一条待处理消息的位置
    -- 历次增量合并后的摘要正文，对应 Checkpoint.text。发送给模型时再添加背景提示。
    summary    TEXT NOT NULL,  -- 累积摘要正文
    -- 原始消息前缀 history[:stop] 的 SHA-256 指纹，复用摘要前用于核对原文是否变化。
    digest     TEXT NOT NULL,  -- 原文前缀指纹
    -- 同一会话和策略下从 1 递增的检查点版本，保存前核对旧版本，避免覆盖并发更新。
    version    INTEGER NOT NULL CHECK (version > 0),  -- 摘要检查点版本
    PRIMARY KEY (session_id, policy)
);

-- 供数据库客户端直接查询的中文字段字典。序号从 1 开始，按建表顺序排列。
-- 离线初始化只替换这个只读视图，查询时不读取业务记录，也不扫描表结构。
DROP VIEW IF EXISTS column_descriptions;
CREATE VIEW column_descriptions (table_name, ordinal_position, column_name, description) AS
VALUES
    ('sessions',  1, 'session_id', '会话编号，后续问答沿用此编号'),

    ('messages',  1, 'session_id', '所属会话编号，关联 sessions'),
    ('messages',  2, 'position', '会话内消息位置，从 0 开始，跨轮次连续递增'),
    ('messages',  3, 'turn_id', '问答轮次编号，一次提问及其工具往返共用'),
    ('messages',  4, 'role', '消息角色，取值为 system、user、assistant 或 tool'),
    ('messages',  5, 'text', '消息正文或工具数据，工具请求存参数 JSON'),
    ('messages',  6, 'call_id', '工具调用编号，用来配对请求和结果'),
    ('messages',  7, 'tool_name', '工具注册名，普通消息为空'),
    ('messages',  8, 'raw_message', '模型原始消息，供适配器回放扩展字段'),

    ('context_summaries',  1, 'session_id', '所属会话编号，与 policy 组成主键'),
    ('context_summaries',  2, 'policy', '摘要策略标识，隔离不同版本的摘要'),
    ('context_summaries',  3, 'stop', '下一条待处理消息的位置，例如 8 表示后续从下标 8 开始'),
    ('context_summaries',  4, 'summary', '累积摘要正文，发送时再加背景提示'),
    ('context_summaries',  5, 'digest', '原文前缀指纹，用于核对 history[:stop] 是否变化'),
    ('context_summaries',  6, 'version', '摘要检查点版本，并发保存时防止覆盖新摘要');

COMMIT;
