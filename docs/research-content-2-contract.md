# 研究内容二：基于实时学情与动态行为序列的学生画像 · 接口与契约规范

## 1. 概述与版本定义
本文档定义了教育智能体项目中**研究内容二**（学生学情画像与动态时序建模）的核心数据结构、生命周期状态机、算法实现以及向下游（推荐模块 C、质量评估模块 D）和前端（S08/T11）的交付契约。

- **规范版本**：`contract-v2.2-online-java-profiling`
- **基线版本**：基于 `education-agent-main` 与 V2 Demo 规范（`demo/learnhouse-v2`）
- **测试覆盖**：根回归测试 197 项（1 项条件跳过）、V2 在线画像集成测试 4/4、V2 出题集成测试 18/18、前端基准测试 4/4 全部通过

---

## 2. 阶段一：统一学习事件与证据契约规范

### 2.1 学习事件（LearningEvent）
模块：`profiling.events`
涵盖教育智能体全生命周期的 8 类核心事件：
- `submission_received`：学生提交作答已接收
- `auto_graded`：客观题系统自动评分
- `teacher_graded`：教师在 T10 完成人工批阅
- `grade_revised`：教师复核后修改更正评分
- `recheck_requested`：学生在 S07 提出成绩复核申请
- `recheck_resolved`：教师对复核做出保留或修订裁决
- `access_granted`：管理员授权学生加入课程/班级
- `access_revoked`：学生退班或撤销课程权限

**数据格式**：
```json
{
  "event_id": "evt_019283...",
  "event_type": "grade_revised",
  "student_id": "student_01",
  "course_id": "java_basics",
  "timestamp": "2026-11-24T12:00:00+08:00",
  "payload": {
    "submission_id": "sub_101",
    "record_id": "submission:abc...",
    "reason": "订正逻辑符合题意，补充给分",
    "revised_grade": {
      "score": 100,
      "max_score": 100,
      "status": "effective",
      "graded_by": "teacher_01",
      "graded_at": "2026-11-24T12:00:00+08:00"
    }
  },
  "provenance": {
    "resource_id": "res_java_01",
    "version": 1,
    "operator_id": "teacher_01"
  },
  "event_sha256": "..."
}
```

### 2.2 扩展证据模型（EvidencePacket）
模块：`profiling.evidence`
支持多题型与多源评分，扩展字段：
- `evidence_kind`: `code_submission` | `boolean_choice` | `teacher_grade` | `tool_observation`
- `lifecycle_status`: `active`（有效） | `superseded`（被更正替代） | `revoked`（已撤销作废）
- `effective_grade`: 包含 `score`、`max_score`、`status` (`effective` / `under_review` / `revoked`)、`graded_by`、`graded_at`

---

## 3. 阶段二：画像失效与显式重建逻辑

### 3.1 核心原则
- **增量更新不等于纠错**：原有 `incremental.py` 仅向前追加证据。当教师改分或学生撤权时，必须先将原画像标记为失效，再基于纯净的有效证据全集执行重建。
- **历史留痕不覆盖**：旧画像保留完整只读审计链，新画像通过 `revisions` 记录 `supersedes_profile_sha256`。

### 3.2 核心函数
- `invalidate_profile(base_profile, reason, operator_id)`: 将画像置为 `is_active: false`, `status: "invalidated"`。
- `reconstruct_profile(store, client, base_profile, catalog, correction_event, ...)`: 过滤被作废的证据，重新运行提取与聚合，产出版本化新画像。
- `rebuild_profile(student_id, course_id, valid_evidences_only, catalog, client)`: 算法入口，剔除全部失效证据直接重建。
- CLI 入口：`python reconstruct_profile.py --base-profile <path> --revoke-record-id <id> --reason <text>`

---

## 4. 阶段三：动态行为序列建模与合成样例

### 4.1 输入与输出架构
模块：`profiling.sequence`
- **输入 Schema**: `dynamic-learning-sequence-input-v1`
  记录按时间排序的动作流：`material_read`（阅读资料）、`draft_save`（保存草稿）、`submission_attempt`（提交作答）、`grade_feedback`（成绩反馈）、`recheck_request`（复核）、`correction_revision`（订正）。
- **输出 Schema**: `dynamic-learning-sequence-output-v1`
  按知识点计算轨迹：
  - `current_state`: `Good` | `Bad` | `Unknown` | `no_observation`（**绝无伪造概率**）
  - `trend`: `improving` | `regressing` | `stable` | `fluctuating` | `insufficient_data`
  - `temporal_confidence`: `high` | `medium` | `none`

### 4.2 交付的 3 组标准合成数据集
模块：`profiling.synthetic_sequence`
命令行一键生成：`python run_sequence.py --generate-synthetic`
产物位于 `runs/synthetic-sequences/`：
1. `scenario_1_seq_synth_prog_student_synth_01.json`：**常规递进掌握**（阅读 -> 初次试错 -> 练习巩固 -> 掌握，趋势 `improving`）。
2. `scenario_2_seq_synth_misconception_student_synth_01.json`：**持续试错误解**（边界条件反复试错，缺乏纠错反馈，状态 `Bad`）。
3. `scenario_3_seq_synth_revision_student_synth_01.json`：**改分订正恢复**（格式误判申请复核，教师在 T10 人工复核改分后恢复有效状态）。

---

## 5. 阶段四：下游交接与前端对接契约

模块：`profiling.adapter`

### 5.1 向推荐模块 C（盛瑞轩）交接
- **接口**：`export_profile_for_recommendation(profile, student_id, course_id)`
- **边界**：当画像 `is_active == false` 时返回 `is_eligible_for_recommendation: false`，阻断推荐；仅向 C 提供有效、带指纹和知识点微观计数的画像。

### 5.2 向评估模块 D 交接
- **接口**：`export_evidence_for_evaluation(profile, events, student_id)`
- **边界**：仅交付经过校验的有效证据列表，包含来源哈希 `source_hash` 与接收时间戳。

### 5.3 前端页面
- **S08（我的学习状态）**：`get_learning_state_for_s08()` 提供知识点状态标签卡（良好/需巩固/待评估/无观察）与证据抽屉数据。
- **T11（班级学情与学生详情）**：`get_class_learning_summary_for_t11()` 严格执行班级范围隔离与 P15 权限过滤。

---

## 6. 阶段五：真实事件接入与画像版本持久化（V2.1 交付）

### 6.1 真实事件接入契约（`profiling.ingestion`）
- **V2 领域事件映射**：支持接入 `submission.accepted`、`grade.effective`、`grade.corrected`、`review.requested`、`review.resolved`、`access.granted`、`access.revoked`、`consent.revoked`，并兼容本地 `submission-receipt-v1` 回执摄入。
- **多题型诚实处理**：严格按 `evidence_kind` 区分 `code_submission`、`boolean_choice`、`teacher_grade`，严禁将客观题或教师文本打分伪造成 Java 程序执行。
- **来源隔离守卫**：默认拦截 `simulated`、`test_fixture`、`synthetic_example` 进入真实学生学习事件链路。
- **数据库枚举对齐**：提供状态大小写双向转换（`Good/Bad/Unknown` ↔ `good/bad/unknown/conflict`）与 `ea.profile_version.trigger_type` 映射。

### 6.2 画像版本链持久化仓库（`profiling.version_store`）
- **统一存储协议**：定义 `ProfileStoreProtocol` 解耦业务逻辑与底层存储；提供零依赖 SQLite 默认实现 `SQLiteProfileVersionStore`，同时在 `demos/learnhouse-v2/integration/profiling_bridge.py` 提供面向 V2 PostgreSQL `ea` 表的参数化适配桥接。
- **版本链与数据库约束**：
  - 按 `(org_id, course_id, student_id)` 维护严格递增链表（`version >= 1`, `previous_version_id`），部分唯一索引确保任意时刻最多只有一个 `is_current=1` 激活版本。
  - **幂等键去重**：`(org_id, course_id, student_id, trigger_event_key, method_version)` 唯一，同键不同输入哈希直接拒绝（`IdempotencyConflictError`）。
  - **乐观锁 CAS**：通过 `expected_version` 校验阻止迟到任务或旧基线覆盖新状态（`VersionConflictError`）。
  - **防混杂校验**：`provenance='real'` 画像版本禁止引用非 `real` 来源或已失效证据（`ProvenanceIsolationError`）。
- **事件驱动管线（`profiling.pipeline.ProfileEventPipeline`）**：实现“事件摄入 → 证据落库 → 增量/确定性投影或失效后重建 → CAS 提交切换指针”，确保 `partial` 失败不覆盖或发布半成品版本。

---

## 7. 阶段六：V2 在线 Java 作答接入与按题溯源（V2.2 交付）

### 7.1 受支持题型过滤与触发路径
- **支持边界**：当前仅面向 `type == "code_text"`、`language == "java"` 且已绑定注册知识点（如 `java.condition`）的练习作答及其生效评分（`ea.grade_revision`）；布尔选择题等非目标题型经由 `build_supported_java_evidence()` 返回 `None`，回落为安全统计记录而不伪造代码分析。
- **可控开关隔离**：通过课程维度开关 `EA_PROFILING_FIXTURE_COURSE_ID`（离线可控演示模式）或 `EA_PROFILING_ENV_FILE`（受控私有模型执行）显式开启 `research_prototype` 路径；未配置的课程保持原 `rule_statistics` 默认行为。

### 7.2 重复事件幂等与教师改分重建
- **重复事件**：`project_grade()` 基于 `pg_advisory_xact_lock` + `trigger_event_key = 'grade:' + grade_id` 检查 `ea.profile_version`，叠加 `ea.evidence_event` 的 `ON CONFLICT (org_id, source_event_key, knowledge_point_id) DO NOTHING`，保证同次评分重放只生成唯一事件和画像版本。
- **教师改分重建**：当 `grade['revision'] > 1` 时，`force_rebuild=True` 会脱离旧快照中的旧推断，重新从数据库中当前有效（未被 `supersedes_id` 覆盖）的 `ea.grade_revision` 集合重新构建画像，并在 `ea.profile_version` 追加 `trigger_type = 'grade_corrected'` 的新版本，确保旧误判不会继续泄露给推荐 C。

### 7.3 向下游与前端暴露“哪一题暴露了什么问题”
- **核心扩展字段**：在 `ea.profile_version.research_fields` 及 `GET /api/v1/education/courses/{course_id}/students/{student_id}/learning-state`（及 `profiling/adapter.py`）中输出：
  - `concept_summaries`：按知识点编码归纳 `counts`（`Good`/`Bad`/`Unknown`）、`evaluation` 评价及 `evidence_ids`；
  - `exposed_issues`：按题定位的待巩固问题列表，每条携带 `evidence_id`、`submission_id`、`binding_id`、`problem_title`、`knowledge_point_id`、`concept_code`、`status`、`issue_description`、`effective_grade`；
  - `observations`：全量逐题观察记录（受 `evidence.read` 权限控制：缺失时 `observations` 置空且 `exposed_issues.issue_description` 脱敏）。
- **依据回查路径**：下游及前端 S08/T11 可依据 `issue.evidence_id` 直接调用 `GET /api/v1/education/evidence/{evidence_id}/content` 核对原始题目要求、学生提交源码与生效评分历史。详细跨模块对齐协议见 `demos/learnhouse-v2/deliverables/03-demo/research-profiling-recommendation-handoff.md`。

---

## 8. 验证报告
运行全量回归测试与 V2 在线画像集成测试（均严禁外部网络 socket，0 付费模型消耗）：
- V2 在线画像集成测试：`PYTHONPATH=demos/learnhouse-v2/integration;. python -B -m unittest demos/learnhouse-v2/integration/tests/test_profiling_runner.py -v` -> `Ran 4 tests` 全部通过（含 `business_schema.json` OpenAPI `LearningStateView` 校验）。
- V2 出题集成测试：`demos/learnhouse-v2/integration/tests/test_g*.py` -> `Ran 18 tests` 全部通过。
- 研究二专项测试：`python -B -m unittest tests.test_profile_persistence tests.test_research_two -v` -> `Ran 21 tests` 全部通过。
- 全仓根测试集：`python -B -m unittest discover tests` -> `Ran 197 tests OK (skipped=1)`；前端 `node tests/test_frontend.cjs` -> `4/4 pass`。
- **WSL2（Ubuntu）单机实库与网页验收步骤**：在安装好 PostgreSQL 14（含 `pgvector`）、Redis、Node 20+、Bun、uv 与 Python 3.14.7 的本机 WSL2 中按 `README_RESEARCH_TWO.md` 第 3.2 节执行 `configure_demo.py`、`prepare_demo.py`、开启 `EA_PROFILING_FIXTURE_COURSE_ID=1` 后运行 `local_demo.py start` 与 `test_v2_demo.py`，随后在同一浏览器普通窗口（教师 A）与无痕窗口（学生 A）完成「第 1 轮暴露问题 `v1` → 第 2 轮增量 `v2` → 教师改分重建 `v3` → `查看依据` 原文回查 → `ea.profile_version` 不可变链表核验」。
