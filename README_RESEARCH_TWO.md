# 研究内容二：基于实时学情与动态行为序列的学生画像

## 1. 模块定位与核心功能
本模块负责教育智能体系统中的**研究内容二**，核心功能是**“根据真实学习事件与多源证据，生成、持久化、失效重建并向上下游输出可追溯的学生画像”**。

### 核心特性
1. **真实事件接入与来源隔离（Real Event Ingestion）**：
   - 支持直接接入 LearnHouse V2 领域事件（提交接收 `submission.accepted`、规则评分/教师生效 `grade.effective`、教师改分 `grade.corrected`、复核请求/裁决 `review.requested`/`review.resolved`、权限或笔记同意撤权 `access.revoked`/`consent.revoked`）以及本地工作台提交回执 `submission-receipt-v1`。
   - 严格区分题型类别（`code_submission`、`boolean_choice`、`teacher_grade`），**绝不将客观题或教师评分伪造为 Java 代码执行**；默认硬性拦截 `simulated` / `test_fixture` 混入真实学生学习链路。
2. **画像版本链持久化与并发控制（Profile Version Persistence）**：
   - 采用“统一存储接口（`ProfileStoreProtocol`）+ 双后端适配”设计：
     - **SQLite 默认可运行仓库（`SQLiteProfileVersionStore`）**：零外部数据库依赖，方便研究三（推荐 C）与研究四（评估 D）直接本地测试与联调；
     - **V2 PostgreSQL `ea` 桥接层（`demos/learnhouse-v2/integration/profiling_bridge.py`）**：与 `ea.evidence_event`、`ea.profile_version` 数据库表结构和 `ea.validate_profile()` 触发器规则保持 1:1 对齐。
   - 强约束支持：版本号单调递增链表（`previous_version_id`）、唯一有效指针 `is_current=1`、基于 `(trigger_event_key, method_version)` 的幂等去重、基于 `expected_version` 的乐观锁 CAS 防并发覆盖，以及 `partial` 失败不切指针保护。
3. **改分与撤权失效重建（Invalidate & Rebuild）**：
   - 当发生教师改分或撤权时，先显式失效当前画像版本（保留不可变失效审计）并即时阻断下游推荐，随后仅基于纯净有效证据全集显式重建后继版本。
4. **动态行为时序轨迹（Dynamic Sequence Modeling）**：
   - 捕捉学生的连续行为时序（阅读、草稿、耗时、试错、订正），推断知识点定性演变趋势（`improving`/`regressing`/`stable`/`fluctuating`），绝无虚假概率。
5. **上下游交接与权限控制**：
   - 向**自适应学习推荐（模块 C）**交付带版本指纹的有效画像（支持从内存对象或 `ProfileVersionStore` 直接读取，失效时自动阻断推题）；
   - 向**序列教学质量评估（模块 D）**交付带来源哈希的有效证据引用与版本链路；
   - 为**学生端 S08（我的学习状态）**与**教师端 T11（班级学情）**提供脱敏且遵循 P15 权限的视图数据。

---

## 2. 代码与测试文件清单

### A. 核心实现代码文件
* `profiling/events.py`：统一学习事件契约，定义 `LearningEvent`、`create_learning_event()`、8 种核心事件类型及范围过滤。
* `profiling/evidence.py`：扩展多源证据模型，提供 `create_evidence_packet()`、多题型 `evidence_kind`、有效评分 `effective_grade`、生命周期状态 `lifecycle_status` 及作废函数 `invalidate_evidence()`。
* `profiling/ingestion.py` **[新增]**：真实学习事件摄入与标准化网关，提供 `ingest_v2_domain_event()`、`ingest_submission_receipt()` 及 `ea` 状态枚举/触发类型双向映射（`to_ea_state()` / `from_ea_state()` / `to_ea_trigger_type()`）。
* `profiling/version_store.py` **[新增]**：定义 `ProfileStoreProtocol` 统一存储协议并实现 `SQLiteProfileVersionStore`，落地不可变版本链、幂等防重放、CAS 版本冲突检测（`VersionConflictError`）与 `real` 来源防混杂校验（`ProvenanceIsolationError`）。
* `profiling/pipeline.py` **[新增]**：事件驱动持久化闭环引擎 `ProfileEventPipeline`，负责协调事件摄入、证据落库、增量更新/无模型确定性投影、改分撤权失效及纯净重建。
* `profiling/reconstruction.py`：画像失效与显式重建算法，实现 `invalidate_profile()`、`rebuild_profile()`、`reconstruct_profile()`。
* `profiling/sequence.py`：动态行为序列规范与轨迹评估器，包含 Schema `dynamic-learning-sequence-input-v1` / `output-v1` 及 `compute_sequence_trajectories()`。
* `profiling/synthetic_sequence.py`：3 种典型教学时序场景生成器，显式打标 `synthetic_demo_data`。
* `profiling/adapter.py` **[增强]**：上下游交付与页面适配层，新增直接面向持久化仓库的 `export_profile_for_recommendation_from_store()`、`export_evidence_for_evaluation_from_store()`、`get_learning_state_for_s08_from_store()`、`get_class_learning_summary_for_t11_from_store()`。
* `profiling/__init__.py`：通过惰性加载机制对外导出核心 API 与持久化接口，避免循环导入。
* `demos/learnhouse-v2/integration/profiling_bridge.py`：V2 PostgreSQL `ea` 桥接适配器，实现 `ea` 业务行到标准领域事件的构造与参数化持久化写入。
* `demos/learnhouse-v2/integration/profiling_runner.py` **[新增]**：V2 在线 Java `code_text` 作答与生效评分画像接入器，负责受支持题型过滤（客观题等其他题型安全忽略）、证据与逐题观察转换、`exposed_issues` 按题暴露问题归因、可控离线联调模式（`fixture`）与真实模型受控执行模式（`execute`）编排。
* `demos/learnhouse-v2/integration/research_adapter.py` **[增强]**：为 `profile` 与 `update` 扩展 `mode="fixture"` 隔离校验，新增公共产物完整性校验读取 `read_profile()` / `read_update()`。
* `demos/learnhouse-v2/upstream/learnhouse/apps/api/src/education/business.py` 与 `business_schema.json` **[增强]**：在 `project_grade()` 内接入在线 `research_prototype` 路径（未配置研究开关时保持 `rule_statistics` 兼容），实现同键事件幂等守卫与教师改分后基于有效成绩集洁净重建；在 `learning_state()` 内向前端与下游输出 `concept_summaries`、`exposed_issues`、`observations`，并严格执行 `evidence.read` 脱敏保护。
* `demos/learnhouse-v2/upstream/learnhouse/apps/web/components/education/EducationApp.tsx` **[增强]**：新增在线研究画像版本横幅、`v{version}` 版本延续提示、知识点观察计数摘要以及「暴露问题定位（按题溯源）」交互卡片（支持点击 `查看依据` 调取 `/api/v1/education/evidence/{id}/content`）。

### B. 独立 CLI 命令行入口
* `manage_profile_store.py` **[新增]**：持久化仓库命令行管理工具，支持 `--event-file` 摄入真实事件、`--history` 查看完整版本谱系及 `--rebuild` 显式重建。
* `reconstruct_profile.py`：显式画像重建命令行工具，支持 `--base-profile`、`--revoke-record-id`、`--reason` 与预览/执行模式。
* `run_sequence.py`：时序分析与生成命令行工具，支持 `--generate-synthetic` 与 `--sequence-file` 轨迹解析。
* `webapp/commands.py`：将 `reconstruct`、`sequence` 与 `profile_store` 注册进本地 Web 工作台调度元数据。

### C. 自动化测试文件
* `demos/learnhouse-v2/integration/tests/test_profiling_runner.py` **[新增]**：覆盖 V2 Java `code_text` 过滤、第 1 轮建版 → 重复事件幂等 → 第 2 轮增量更新 → 教师改分洁净重建、权限受限脱敏以及 OpenAPI `LearningStateView` Schema 合规校验（4 项测试）。
* `tests/test_profile_persistence.py`：覆盖真实事件摄入、来源隔离、非代码题型诚实处理、SQLite 版本链持久性、幂等重放、CAS 冲突、`partial` 失败保护、改分撤权全闭环阻断推荐及 V2 `ea` 离线桥接验证（10 项测试）。
* `tests/test_research_two.py`：研究二基础契约、失效重建、时序轨迹推断及适配器测试套件（11 项测试）。

### D. 数据与契约规范文档
* `demos/learnhouse-v2/deliverables/03-demo/research-profiling-recommendation-handoff.md` **[新增]**：研究二（学情画像）与研究三（推荐 C）面向本周联调的字段、版本失效联动与依据回查对齐契约。
* `docs/research-content-2-contract.md`：详细的接口字段定义、真实事件接入与版本链持久化 Schema 规范、V2 在线 Java 闭环规则、上下游交接契约与验收记录。
* `docs/reference-code.md`：核心参考论文（*Embracing Imperfection*, ACL 2025）与相关工作登记、选型理由、优劣分析及本项目改造边界。
* `README_RESEARCH_TWO.md`：本说明文档。

---

## 3. 运行与测试说明

### 3.1 运行 V2 在线画像集成测试与研究二专项测试（零外部网络/模型消耗）
在项目根目录运行：
```powershell
$env:PYTHONPATH='demos/learnhouse-v2/integration;.'
python -B -m unittest demos/learnhouse-v2/integration/tests/test_profiling_runner.py -v
python -B -m unittest tests.test_profile_persistence tests.test_research_two -v
```
**预期输出**：`test_profiling_runner.py` 4 项通过；研究二专项测试 `21 tests OK`。

### 3.2 WSL2（Ubuntu）单机完整环境与 V2 实库演示验证（无需另一台电脑）
Windows 本机测试仅能覆盖 Python 单元测试；**PostgreSQL 14 触发器（`immutable_fact`、`ea.validate_profile()`）、行级锁及 Next.js 网页完整联调**需在当前同一台电脑的 WSL2（Ubuntu）中完成（无需购买或准备第二台电脑，也不要求配置付费大模型 Key）。

#### 步骤 1：在 Windows 确认并进入 WSL2（Ubuntu）
在 Windows PowerShell 运行以下命令确认已存在版本为 `2` 的 `Ubuntu`：
```powershell
wsl --list --verbose
```
* 若尚未安装 Ubuntu，在管理员 PowerShell 中运行 `wsl --install -d Ubuntu` 并按提示重启。
* 确认就绪后打开 Ubuntu 终端（或运行 `wsl -d Ubuntu`）。建议将项目目录复制到 Ubuntu 主目录运行，以避免跨盘文件读写导致前端编译极慢：
  ```bash
  cp -r /mnt/c/Users/<你的用户名>/Desktop/毕设/education-agent-main ~/education-agent-main
  cd ~/education-agent-main/demos/learnhouse-v2
  ```

#### 步骤 2：准备 WSL2 依赖与独立测试库（仅首次需要）
参照 `demos/learnhouse-v2/RUN_LOCAL.md`，确认 Ubuntu 内已具备 `Node >= 20.9`（实测 `20.19.5`）、`Bun 1.4.4`、`uv`、`Python 3.14.7`、`PostgreSQL 14+`（需启用 `pgvector` 扩展 `CREATE EXTENSION vector;`）与 `Redis`：
1. 安装后端依赖：
   ```bash
   mkdir -p .runtime
   UV_PROJECT_ENVIRONMENT="$PWD/.runtime/api-venv" uv sync --project upstream/learnhouse/apps/api --frozen --no-dev --no-install-project --python 3.14.7
   uv pip install --python .runtime/api-venv/bin/python -r requirements-demo.txt
   ```
2. 安装前端依赖（`node_modules` 体积较大，仅保留在 WSL2 本地目录）：
   ```bash
   (cd upstream/learnhouse/apps/web && bun install --frozen-lockfile)
   ```
3. 准备专用空库 `learnhouse_v2_demo`（开启 `vector` 扩展），随后交互式配置连接串与初始化演示数据：
   ```bash
   python scripts/configure_demo.py
   .runtime/api-venv/bin/python scripts/prepare_demo.py
   ```
   初始化完成后，演示账号（`teacher_a`、`student_a` 等）及课程 ID 保存在 `.runtime/demo-accounts.local.json`。

#### 步骤 3：配置研究二开关、启动 V2 服务并校验基线
从 `.runtime/demo-accounts.local.json` 读取 `objects.courses[0].id`（通常为 `1`）：
* **方式 A（推荐优先使用：离线可控联调模式，无需大模型 API Key）**：
  ```bash
  export EA_PROFILING_FIXTURE_COURSE_ID=1
  export EA_PROFILING_STORAGE_DIR="$PWD/.runtime/profiling-state"
  ```
* **方式 B（可选最终抽检：接入真实私有大模型配置）**：
  ```bash
  unset EA_PROFILING_FIXTURE_COURSE_ID
  export EA_PROFILING_ENV_FILE="/绝对路径/to/.env"
  ```
  *（注：未设置上述环境变量的课程保持原 `rule_statistics` 确定性统计逻辑。）*

随后在 `demos/learnhouse-v2` 目录执行环境体检、启动前后端服务并跑通基线验收脚本：
```bash
python scripts/local_demo.py doctor
python scripts/local_demo.py start
.runtime/api-venv/bin/python scripts/test_v2_demo.py
```

#### 步骤 4：单机双窗口浏览器端到端实操验收
无需第二台设备，在 Windows 桌面浏览器中**用普通窗口登录教师 A**、**按 `Ctrl+Shift+N` 打开无痕窗口登录学生 A**，同时访问 `http://localhost:3300/education/login`（账号密码见 `.runtime/demo-accounts.local.json`）：
1. **第 1 轮作答（暴露问题 → `v1`）**：
   * 教师 A 给 A 班布置一道绑定知识点 `java.condition`、题型为 `code_text`（Java）的编程练习；
   * 学生 A 提交漏写边界等号的代码（例如 `if (t > 30)` 未处理 `t == 30`）；教师 A 批改给 `60/100` 并保存生效；
   * **核验点**：打开学生 A 的「学习状态（S08）」页面，确认顶部显示**在线研究画像（版本 v1）**、状态为 `bad`（`问题 1`），下方出现 **「暴露问题定位（按题溯源）」** 列表；点击 **「查看依据」**，应能弹窗核对第 1 题原题、学生代码与 60 分生效评分。
2. **第 2 轮作答（巩固修复 → 增量 `v2`）**：
   * 教师 A 布置第 2 道边界巩固题，学生 A 使用 `>=` 写对边界并获得 `100/100` 生效；
   * **核验点**：刷新 S08 页面，确认版本递增为 **v2（已衔接上一版本）**、观察计数为 **正向 1 · 问题 1**、知识点状态转为 `conflict`。
3. **教师改分重建（彻底清理旧误判 → `v3`）**：
   * 教师 A 回到第 1 轮答卷执行**成绩修订**，改为 `100/100` 生效（`revision=2`）；
   * **核验点**：刷新 S08 页面，确认顶部显示 **版本 v3 · 改分后已重建**、观察计数变为 **正向 2 · 问题 0**、状态转为 `good`，且旧「暴露问题定位」列表清空。
4. **非目标题型隔离核验**：
   * 布置并批改一道 `boolean` 客观题或未绑定 Java 知识点的题目，确认系统安全退回统计投影，不报错也不伪造代码分析。

#### 步骤 5：PostgreSQL 实库核对、接口抓包与停止服务
1. **数据库审计链路核对**：在 `learnhouse_v2_demo` 中查询 `ea.profile_version` 与 `ea.evidence_event`，确认 `v1 → v2 → v3` 均以只增不改的方式完整保留（`previous_version_id` 首尾相连、`trigger_type` 依次为 `grade_effective`/`grade_corrected`），旧行未被更新或删除。
2. **下游交接接口核对**：在浏览器 F12 网络面板检查 `GET /api/v1/education/courses/{course_id}/students/{student_id}/learning-state` 响应中 `profile_version_id`、`version`、`concept_summaries`、`exposed_issues[]` 是否就绪，并确认点击「查看依据」能成功请求 `GET /api/v1/education/evidence/{evidence_id}/content`。
3. **停止服务（保留数据库历史）**：
   ```bash
   python scripts/local_demo.py stop
   ```

### 3.3 运行系统基线回归测试
在项目根目录运行（PowerShell 示例）：
```powershell
python -B -m unittest discover tests
```
**实测结果**：
```text
Ran 197 tests in ~23s

OK (skipped=1)
```

### 3.4 命令行接入真实事件与查询版本链
1. 将一条真实学习事件 JSON 摄入持久化仓库并生成/更新画像版本（默认无模型消耗、执行确定性投影）：
   ```bash
   python manage_profile_store.py --db "runs/profile_store.sqlite3" --course "java_basics" --student "stu_01" --event-file "path/to/event.json"
   ```
2. 查询学生当前有效画像版本与完整不可变版本谱系：
   ```bash
   python manage_profile_store.py --db "runs/profile_store.sqlite3" --course "java_basics" --student "stu_01" --history
   ```
3. 从仓库有效证据显式触发重建新版本：
   ```bash
   python manage_profile_store.py --db "runs/profile_store.sqlite3" --course "java_basics" --student "stu_01" --rebuild --reason "教师复核改分重建"
   ```

### 3.5 命令行运行动态时序生成与单次重建预览
1. 生成 3 组标准合成时序数据集：
   ```bash
   python run_sequence.py --generate-synthetic
   ```
   产物输出至：`runs/synthetic-sequences/`
2. 分析场景一（常规递进掌握）并输出轨迹报告：
   ```bash
   python run_sequence.py --sequence-file "runs/synthetic-sequences/scenario_1_seq_synth_prog_student_synth_01.json" --output "runs/test_seq_out.json"
   ```
3. 安全预览单份画像文件改分失效重建：
   ```bash
   python reconstruct_profile.py --base-profile "runs/sample_base_profile.json" --revoke-record-id "e1" --reason "T10教师改分作废"
   ```

---

## 4. 模块交付与下游对接规范

### 4.1 对接接口摘要
* **自适应学习推荐（模块 C - 盛瑞轩）**：
  * 持久化直连接口：`export_profile_for_recommendation_from_store(store, student_id, course_id, org_id='default')`
  * 内存快照接口：`export_profile_for_recommendation(profile, student_id, course_id)`
  * 交付保障：画像失效时（`status == 'invalidated'` 或 `is_active == false`）自动阻断推荐推题，向 C 端返回失效原因；有效时下发完整 `version_id`、`version`、`profile_sha256`、`provenance` 与知识点状态摘要。
* **序列教学质量评估（模块 D）**：
  * 持久化直连接口：`export_evidence_for_evaluation_from_store(store, student_id, course_id, org_id='default')`
  * 交付保障：仅下发当前处于 `active` 状态的证据列表与来源哈希引用，附带不可变版本计数与最新状态。
* **前端展示页面（S08 / T11）**：
  * S08（我的学习状态）：`get_learning_state_for_s08_from_store()` 输出当前有效版本号、方法模式、知识点定性状态（良好/需巩固/待评估/无观察）与脱敏证据抽屉数据。
  * T11（班级学情与学生详情）：`get_class_learning_summary_for_t11_from_store()` 严格执行班级成员与 P15 权限边界隔离。

### 4.2 核心验收标准达成核对
1. **旧画像不被覆盖，失效结果不能作为当前有效结果**：
   * 数据库唯一约束与 CAS 机制保障每次更新/重建仅追加新节点（`version = prev + 1`），原节点顺次置为 `superseded` 或 `invalidated`；
   * 改分或撤权后当前有效指针 `is_current=1` 立即清零并记录不可变失效审计，重建完成前下游推荐一律被阻断；更新途中的 `partial` 异常绝不切换指针。
2. **未知状态不能伪造成掌握概率，模拟数据不能进入真实证据集**：
   * 无模型推断或非代码题型坚守 `unknown` 状态与确定性事实摘要，绝不生成未经验证的百分比；
   * 事件摄入网关与持久化存储层双重拦截 `simulated` / `test_fixture` 混入 `real` 画像版本。
