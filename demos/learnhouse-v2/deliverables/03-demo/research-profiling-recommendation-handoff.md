# 研究二（在线画像）↔ 研究三（自适应推荐）本周联调对接说明

> **文档状态**：本周联合开发对齐契约（待双方确认后按此实现）  
> **对齐基线**：`upstream/demo/learnhouse-v2` @ `eb6fceb`  
> **涉及人员与模块**：  
> - **研究内容二（易杨稀）**：在线 Java 作答及生效评分接入研究画像、版本持久化、重复事件幂等、改分失效重建、单题问题定位与依据回查  
> - **研究内容三（盛瑞轩）**：基于同一份研究画像接入推荐目标、推荐理由、练习入口打开提交、改分/画像更新后旧推荐失效拦截  

---

## 1. 本周联合闭环目标

双方在 V2 Demo 中共同打通并演示以下完整链路：

```text
[第1轮 Java 代码作答 + 教师批阅生效]
   └─▶ 研究二写入证据/观察/汇总 → 生成研究画像 v1 (profile_version_id = P1)
          └─▶ 研究三读取 P1 → 产出推荐 R1（含目标知识点、问题理由、evidence_id、练习入口）
                 └─▶ 学生在 Demo 看到“为什么推荐这题” → 打开推荐练习并提交第2轮作答
                        └─▶ [第2轮评分生效] 研究二增量生成画像 v2 (P2, previous = P1)
                               ├─▶ 校验旧推荐 R1 因版本变化 (P1 != P2) 不再继续生效
                               ├─▶ 校验重复事件投递幂等，不重复生成版本
                               └─▶ [教师改分] 标记旧结果失效并重建 v3 (P3)，旧推荐拦截，依据可回查
```

---

## 2. 共同前提与防冲突约定（开工前必对齐）

### 2.1 共用联调环境与题型口径
1. **接入题型范围**：本轮仅针对**已支持的 Java 代码作答题**（题目类型为 `code_text`，知识点属于 `config/java-basics.json` 且在课程 `ea.knowledge_point` 中已注册，如 `java.condition`）且已形成**生效评分（`ea.grade_revision`）**的提交。
2. **联调演示脚手架**：在 V2 Demo 同一门 Java 课程中预置/创建**至少 2 道 `code_text` 练习**（第 1 题用于触发画像 `v1`，第 2 题作为被推荐练习由学生打开作答以触发 `v2`），并确保第 2 题已通过审核、发布并布置给当前测试学生（存在有效的 `assignment_binding` 与 `assignment_recipient`）。
3. **无外部模型 Key 时的联调模式**：对标 PR #1（`research-generation-handoff.md`）范式，双方在未配置真实付费模型凭证时统一使用 **`fixture` 离线联调模式**（零外部调用费用），并约定在联调课程中对产物来源标记（如 `provenance='demo'` 或 `'simulated'`）保持双向认可，避免各自校验互相拦截。

### 2.2 解决 `project_grade()` 兜底逻辑与研究链路的写入冲突
核查 [business.py](file:///C:/Users/User/Desktop/毕设/education-agent-main/demos/learnhouse-v2/upstream/learnhouse/apps/api/src/education/business.py#L330-L353) 现状：目前每次 `apply_grade` / `resolve_review` 都会调用 `project_grade()`，同事务写入一条 `method_kind='rule_statistics'` 的 `ea.profile_version` 和一条 `method_version='course-deadline-rule-v1'` 的 `ea.recommendation_version`。

为防止兜底统计覆盖双方研究结果，本周开发按以下规则协同：
1. **版本链共链递增**：所有写入 `ea.profile_version` 的版本必须严格遵守 `version = prev + 1` 与 `previous_version_id` 单链，严禁抢号或覆盖已有版本号。
2. **研究版本优先展示与触发时机**：
   - 对于已接入在线研究画像的课程/Java 代码作答，评分生效后**由研究二主流程产出 `method_kind='research_prototype'` 的画像版本作为最新有效头**（若研究任务尚未执行完成或配置未开启，则保留确定性 `rule_statistics` 兜底标记，不得冒充研究画像）；
   - 研究三只基于 `method_kind='research_prototype'` 且处于有效状态（未失效/`ready`）的最新画像生成自适应推荐，避免被 `course-deadline-rule-v1` 静默顶替；研究任务完成后再由推荐链路写入绑定该 `profile_version_id` 的 `ea.recommendation_version`。

---

## 3. 研究二向研究三交付的核心信息与契约

### 3.1 数据库层唯一权威锚点（对齐 [schema.sql](file:///C:/Users/User/Desktop/毕设/education-agent-main/demos/learnhouse-v2/deliverables/02-design/schema.sql#L492-L593)）

盛同学写入 `ea.recommendation_version` 和 `ea.recommendation_item` 时，受数据库以下复合外键硬约束，**必须严格引用易杨稀写入的真实记录**：

| 研究三写入目标表 | 强依赖字段 | 来自研究二的对应数据来源 |
| --- | --- | --- |
| `ea.recommendation_version` | `profile_version_id` | 关联当前最新有效 `ea.profile_version.id`（同 `org_id/course_id/student_id`） |
| `ea.recommendation_version` | `provenance` | 继承所引用 `ea.profile_version.provenance`，不得把 `simulated`/`demo` 推荐洗白为 `real` |
| `ea.recommendation_item` | `knowledge_point_id` | 来自 `ea.profile_version.states` 中的知识点 UUID 键（同课程 `ea.knowledge_point.id`） |
| `ea.recommendation_item` | `evidence_id` | **必填非空外键**，来自 `ea.evidence_event.id`，且必须对应暴露该知识点问题的有效证据 |

### 3.2 “在哪一题暴露了什么问题 + 如何核对依据”数据结构约定

为了让研究三明确知道“学生在哪一道题暴露了什么问题”，进而生成可解释推荐理由并支持点击核对依据，研究二在以下两处提供完整溯源信息（注意：`business_schema.json` 开启了 `additionalProperties: false`，若直接扩展 HTTP 响应字段需同步更新 Schema；研究明细优先承载于 `ea.profile_version.research_fields` 及扩展后的读取 DTO 中）：

#### A. 在 V2 画像输出中的标准化表达（拟同步扩展 `LearningStateView` / `research_fields`）
1. **知识点状态与汇总（`states[knowledge_point_id]`）**：
   - `state`: `'good' | 'bad' | 'unknown' | 'conflict'`（绝不输出掌握概率百分比）
   - `evidence_ids`: 支撑该知识点判断的 `ea.evidence_event.id` 列表
   - `reason`: 该知识点的综合定性汇总评语（对应研究二 `summaries[concept_code].evaluation`）
2. **逐题观察与问题定位（拟通过 `research_fields` / 专用读取接口提供 `exposed_issues` 与 `observations`）**：
   每条问题记录包含如下固定结构（供研究三生成推荐理由和前端溯源展示）：
   ```json
   {
     "evidence_id": "uuid (对应 ea.evidence_event.id)",
     "submission_id": "uuid (对应 ea.submission.id)",
     "binding_id": "uuid (对应原练习作业布置 ID)",
     "problem_title": "字符串（如：条件判断第一轮练习）",
     "knowledge_point_id": "uuid",
     "concept_code": "java.condition",
     "status": "Bad",
     "counts": { "Good": 0, "Bad": 1, "Unknown": 0 },
     "issue_description": "在边界条件判断中遗漏了等于阈值的分支处理。",
     "effective_grade": {
       "grade_revision_id": "uuid",
       "score": 60,
       "max_score": 100,
       "revision": 1
     },
     "model_id": "实际模型标识或 fixture 标记",
     "prompt_version": "embracing-adapted-v4-execution-evidence"
   }
   ```
3. **依据回查接口**：
   - 盛同学/前端拿到 `evidence_id` 后，直接调用现有鉴权接口 **`GET /api/v1/education/evidence/{evidence_id}/content`**，即可查回：
     - 原题干 `question_content`
     - 学生提交的代码作答快照 `answer_snapshot`
     - 所属提交编号 `submission_id` 及当前有效成绩链 `effective_grade`（含教师评语与改分理由）
     - 前端并可跳转 `/submissions/{submission_id}` 查看完整批阅与复核历史。

#### B. Python 底座直连接口（供 `recommendation/context.py` 与离线测试联调）
* 推荐模块调用 [adapter.py](file:///C:/Users/User/Desktop/毕设/education-agent-main/profiling/adapter.py) 的：
  - `export_profile_for_recommendation_from_store(store, student_id, course_id, org_id='default')`
  - 返回字典除 `profile_fingerprint`、`concepts`、`summaries`（含 `evaluation`、`counts`、`evidence_ids`）外，本周将确保一并携带：
    - `profile_version_id` / `version`
    - `method_kind` / `capability_status` / `provenance`
    - `exposed_issues`（按知识点和 `evidence_id` 索引的问题观察列表，含 `submission_id`、`problem_id`、`status`、`description`）
* 快照兼容性保障：研究二持久化写入的 `profile_snapshot` 严格保证包含 `student_id`、`status='completed'`、`failed_steps=[]`、`concepts`、`observations`、`summaries`、`evidence`，确保直接传入盛同学的 `prepare_context(...)` 时 100% 通过校验。

### 3.3 编码与状态枚举双向映射规范
研究三在衔接 V2 数据库（UUID + 小写状态）与研究推荐引擎（`concept_code` + 首字母大写状态）时，遵循统一映射规则（由研究二提供标准映射工具）：
* 知识点标识：`ea.knowledge_point.id` (UUID) ↔ `ea.knowledge_point.code`（如 `java.condition`）
* 状态枚举：`'good' ↔ 'Good'`，`'bad' ↔ 'Bad'`，`'unknown' ↔ 'Unknown'`，`'conflict' ↔ 'Unknown'`（遇冲突或无观察均不得伪造掌握度）

---

## 4. 改分与画像更新后的“旧推荐失效”联动协议

为验证盛同学本周核心要求——**“改分或画像更新后，旧推荐不会继续生效，且推荐记录能核对到具体画像版本和证据”**，双方严格执行以下 4 条检查规则：

1. **画像侧状态信号（研究二保证）**：
   - **第 2 轮作答生效**：新增版本 `v2`（`profile_version_id = P2`, `previous_version_id = P1`, `trigger_type = 'grade_effective'`），当前有效头切换至 `P2`。
   - **教师改分生效（`grade_corrected`）**：
     1. 先使原证据对应的旧推断失效：若重建尚未完成，当前画像状态处于 `update_status = 'stale'`（Python 侧 `is_eligible_for_recommendation = False`）；
     2. 重建完成后生成新版本 `v3`（`profile_version_id = P3`, `trigger_type = 'grade_corrected'`, `trigger_grade_id = <新评分版本ID>`），其中仅包含纯净有效证据。
   - **重复事件处理**：相同 `trigger_event_key` 重放时，研究二严格幂等返回原 `profile_version_id`，不产生虚增版本，避免误触发推荐频繁失效。

2. **推荐侧失效拦截门禁（研究三执行，研究二提供核对字段）**：
   - 在以下**任一接口**执行时：`GET /api/v1/education/courses/{course_id}/students/{student_id}/recommendations` 以及学生**打开推荐练习 / 开始作答前**：
     1. 读取当前学生在该课程的**最新有效 `ea.profile_version`**（记为 `current_profile`）；
     2. 读取旧推荐 `ea.recommendation_version` 绑定的 `profile_version_id`（记为 `rec.profile_version_id`）：
        - **规则 A（画像已更新或改分重建）**：若 `rec.profile_version_id != current_profile.id`，旧推荐立即判定为 **`stale`（已过期）**，**不得返回为当前可开始的有效推荐，阻止直接继续生效**，提示需基于 `current_profile`（如 `v2` 或 `v3`）重新生成推荐；
        - **规则 B（改分重建中/画像失效态）**：若当前画像处于 `stale` / `invalidated` / `running`，同样阻断旧推荐直接启动；
        - **规则 C（证据修订头失效校验）**：若推荐条目引用的 `ea.evidence_event.grade_revision_id` 已有后继节点（即 `EXISTS (SELECT 1 FROM ea.grade_revision next WHERE next.supersedes_id = g.id)`），该旧证据已过期，对应旧推荐条目必须失效。

3. **Demo 核对展示（对学生与测试验收可见）**：
   - 推荐记录返回体中（或通过推荐详情/记录核对）明确暴露其绑定的 **`profile_version_id`**（以及对应画像 `version` 号）和推荐条目的 **`evidence_id`**；
   - 点击推荐条目的依据链接可调用 `/evidence/{evidence_id}/content`，核对“因为第 X 轮作答在某题暴露了某问题，基于画像 `v1` 生成本次推荐”；改分或第 2 轮更新后，界面/接口清晰体现旧推荐已失效、需或已切换为基于新版本 `v2`/`v3` 的推荐。

---

## 5. 本周联合验收核对清单

双方各自模块开发完成后，使用同一组 Demo 数据联合验收以下 6 个场景：

| 序号 | 验收场景 | 研究二（易杨稀）预期行为 | 研究三（盛瑞轩）预期行为 |
| --- | --- | --- | --- |
| **1** | **第 1 轮 Java 作答 + 评分生效** | 写入 `ea.evidence_event`、`observations`、`summaries`，生成 `research_prototype` 画像 **`v1`**，指明第 1 题暴露的问题及 `evidence_id`。 | 读取 `v1`，产出推荐 `R1`（关联 `v1` 与第 1 题 `evidence_id`），给出推荐理由和第 2 题练习入口。 |
| **2** | **学生看理由 → 打开推荐 → 提交第 2 轮** | — | 学生在 Demo 看到基于 `v1` 和第 1 题证据的推荐理由，打开第 2 题入口并成功提交。 |
| **3** | **第 2 轮评分生效** | 在 `v1` 基础上增量生成 **`v2`**（保留第 1 轮观察，写入第 2 轮观察与新汇总，`previous_version_id = v1`）。 | 检测到当前有效画像已变为 `v2`（`v1 != v2`），旧推荐 **`R1` 标记失效、不再继续生效**；可基于 `v2` 生成新推荐 `R2`。 |
| **4** | **重复事件投递** | 同一 `grade_revision` / 事件键重放时幂等返回原版本，版本号不跳变、不重复调模型。 | 绑定的 `profile_version_id` 未变，不发生无意义推荐作废。 |
| **5** | **教师改分（`grade_corrected`）** | 标记旧证据/旧画像失效并重建纯净新版本（如 `v3`），`trigger_type='grade_corrected'`，旧错误推断清除。 | 检测到改分导致画像失效/版本切换且原 `evidence_id` 过期，**阻断旧推荐继续生效**。 |
| **6** | **依据回查与版本核对** | `/learning-state` 与 `/evidence/{id}/content` 可核对版本链及每题暴露问题、原题干、原代码与评分历史。 | 推荐记录可明确核对到所绑定的 `profile_version_id` 与对应 `evidence_id`。 |
