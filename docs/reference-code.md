# 参考代码与复用登记

## 登记规则

本文件记录真正引入的第三方实现及修改。2026-10-25 已完成首批画像流程适配，见下方对应关系；只有提示词是原文摘取，编排和结构化校验为本项目改写。自有适配流程已做小批量API实验，但未完整复现原论文。

## Embracing Imperfection（核心画像参考论文）

- **论文全称**：*Embracing Imperfection: Simulating Students with Diverse Cognitive Levels Using LLM-based Agents*
- **作者与发表**：Tao Wu, Jingyuan Chen, Wang Lin, Mengze Li, Yumeng Zhu, Ang Li, Kun Kuang, Fei Wu（**ACL 2025** / [arXiv:2505.19997](https://arxiv.org/abs/2505.19997)）
- **上游开源仓库**：<https://github.com/McCartney01/student_sim>
- **本地参考**：`../../paper-repos/student_sim/`
- **本次核查的上游提交**：`8e670a4c3e58833b3435440d961946d6a13aa687`
- **开源许可**：本地根目录 LICENSE 为 MIT，声明 Copyright (c) 2024 Gustavo Ye；实际引入文件前仍需核对文件内声明及第三方依赖，保留适用声明，不将其直接改为本项目版权。

### 为什么选用这篇论文（研究内容二选型依据）
1. **可解释的语义画像替代黑盒概率**：传统知识追踪（如 BKT/DKT）仅输出单一掌握概率标量，无法解释“学生错在哪个语法结构或边界条件”。该论文基于历史代码记录构建带文字归因的“认知原型（Cognitive Prototype）”，与本项目“证据优先、向教师端 T11 和推荐端 C 提供可解释画像”的目标高度一致。
2. **Training-Free 与小样本冷启动友好**：该框架不依赖大规模标注数据训练参数化模型，仅通过 LLM 提取与结构化聚合即可运行，适合课程初期数据量有限（如 `Java_5` 仅 5 名学生、200 条训练记录）时的原型构建与工程落地。
3. **提取—汇总分层结构清晰**：上游 `src/student_profile.py` 与 `src/prompt.py` 将“单题作答分析”和“按知识点汇总”解耦，便于本项目后续改造成增量更新、双模型强弱路由以及独立工具观测融合。

### 原论文方法优劣分析与研究二针对性改进
- **主要优势**：
  1. **克服 LLM 完美助手偏见**：显式保存学生历史错误与局限，避免大模型默认假设学生具备完整知识水平；
  2. **代码级证据可追溯**：将判断直接锚定到具体编程题干与学生程序表现；
  3. **MIT 协议与模块化代码**：无重型深度学习框架耦合，便于裁剪与重构。
- **主要劣势与局限（直接导致研究二的深度改造）**：
  1. **只增不改，缺失纠错与失效重建**：原论文面向静态历史模拟，假定历史记录永不变更，无法处理真实教学中的**教师改分、复核修订、退班或笔记撤权**。研究二新增了 `profiling/events.py`、`profiling/reconstruction.py`、`profiling/version_store.py` 与 `profiling/pipeline.py`，实现旧版本显式失效（`invalidated`）、阻断下游推荐与基于纯净有效证据集的版本链重建。
  2. **强行输出 1–5 分制评分，缺乏未知态边界**：原 `summarize_kc` 要求大模型直接打 1–5 分，证据不足或矛盾时容易伪造确定性掌握程度。研究二移除了 1–5 分输出，改造成 `Good / Bad / Unknown / no_observation` 定性计数，坚守“未知不等于不会、统计/推断不伪造为掌握概率”。
  3. **直接消费外部 `desc`/`error_desc`，混淆分析真值**：原流程将预置错误描述直接喂给提示词。研究二剥离了外部描述输入，强制仅由题干、学生代码与独立受控的 `tool_observation` 构成模型输入，并区分 `model_inference` 与客观事实。
  4. **重型 GraphRAG 黑盒检索与缺乏工程并发/来源隔离**：原仓库使用 `nano_graphrag` 与向量嵌入做检索，且无版本链、幂等与来源隔离约束。研究二改用基于公开知识点目录的精确 ID 检索、标准库 SQLite/V2 `ea` 双模版本链持久化（含 CAS 乐观锁与 `real`/`simulated` 来源硬隔离），并补齐了多题型（客观题/教师评分）与动态行为序列轨迹建模（`profiling/sequence.py`）。

- 验证包括源码核对、离线测试及自有适配流程的API抽样，不是论文复现。
- 借鉴范围：`src/student_profile.py` 中历史输入、知识点汇总与检索流程；`src/prompt.py` 中相关提示词；按需评估 `src/nano_graphrag/` 依赖。
- 自有适配已实现统一ID、按学生隔离证据、增量更新、失效重建、真实事件接入与版本链持久化。
- 不引入当前主流程：`main.py` 的多模型批量实验，`src/sbs.py` 的行为预测与答案模拟。

### 已引入与修改

| 上游部分 | 本项目位置 | 处理方式 |
|---|---|---|
| `src/prompt.py` 的 get_library、summarize_kc、retrieve | `profiling/prompts.py` | 三段原文保留；当前仅使用 summarize_kc 的目标部分，get_library 和 retrieve 模板未启用 |
| `StudentProfile.insert` | `profiling/student_profile.py` 的 insert | 自行组装题目与学生代码，不传入 desc/error_desc；逐条提取，替代拼接后调用 GraphRAG；补用户、划分、来源校验 |
| `generate_desc_for_every_kc` | 同名方法 | 保留按知识点汇总 Good/Bad 的流程及原提示词目标部分；使用结构化状态计数，新增 Unknown，移除1—5分输出 |
| `retrieve` | 同名方法 | 改写为知识点 ID 精确检索画像与证据，不是迁入原图检索算法 |
| 根目录 LICENSE | `profiling/LICENSE` | 原文保留 MIT 及版权声明 |

未引入 GraphRAG 引擎、向量嵌入、上游模型封装、50线程批处理、学生模拟与缓存机制。模型由 `complete(stage, prompt) -> dict` 注入，不绑定服务商；真实提取已抽样，仍存在误归因；离线合成返回只验证程序行为，不代表真实学习表现。

## 其他真实对照与边界参考论文

以下真实发表/预印本论文已在项目设计方案（见 `docs/recommendation-plan.md`）中登记，主要用于明确上下游模块职责对照与查新边界，**本仓库未直接迁入其源码**，不称为论文复现：

1. **CBEGRec（推荐模块 C 对照）**
   - **论文全称**：*CBEGRec: Learning Path Recommendation via Concept Bundling and Exercise Generation*（Haotian Zhang, Jinze Wu, Qi Liu, Rui Lv, Liang Ding, Zhenya Huang, Jing Sha, Shijin Wang，**KDD 2026**，仓库：<https://github.com/sosweetzhang/CBEGRec>）
   - **作用与优劣**：借鉴其“目标知识点组合（Concept Bundling）”结构思路；2026-10-27 再次静态核对本地 `../../paper-repos/CBEGRec/src/concept_bundling/goal_oriented_concept_bundling.py`（SHA256 `438bea0e62977efe5e03a8982c89d6b7f64796791450c68bf856c2d3e2f42604`）。本项目 `recommendation/context.py` 与 `prepare_recommendation.py` 为自行编写，**刻意不采用其概率前沿（KT）或熵评分阈值**，正式链采用直接推荐 B 以避免在缺乏 KT 校准样本时输出伪精准度。

2. **EduAgentQG（出题模块 A 多智能体审核对照）**
   - **论文全称**：*EduAgentQG: Multi-Agent Personalized Mathematics Question Generation with Explicit Diversity and Objective-Aware Evaluation*（Rui Jia, Min Zhang, Fengrui Liu, Bo Jiang, Kun Kuang, Zhongxiang Dai，[arXiv:2511.11635](https://arxiv.org/abs/2511.11635)）
   - **作用与优劣**：仅借鉴“规划—出题—求解与教育审核—最终校验”的目标驱动分工与有限修订思路；未迁移其源码及数学难度锚点题库。

3. **CODE-GEN 与 DeepTutor（出题质量维度与个性化辅导系统边界对照）**
   - **CODE-GEN**：*CODE-GEN: A Human-in-the-Loop RAG-Based Agentic AI System for Multiple-Choice Question Generation*（[arXiv:2604.03926](https://arxiv.org/abs/2604.03926)，2026）——参考其多维教学评估维度与工具执行验证思想，将其适配为本项目六维审核（剔除不适用的选择题干扰项维度）。
   - **DeepTutor**：*DeepTutor: Towards Agentic Personalized Tutoring*（HKU Data Science Lab，[arXiv:2604.26962](https://arxiv.org/abs/2604.26962)，2026）——作为“静态知识锚定 + 动态学习者记忆”系统闭环架构的横向对照参考，未直接引入源码。

4. **课堂编程反馈实证研究（运行证据边界对照）**
   - **论文全称**：*A Classroom Study of LLM-generated Feedback Intervention in Introductory Programming*（Hasnain Heickal, Andrew Lan，**PMLR Vol. 339**, IRAISE 2026, pp. 12–21，[PMLR 链接](https://proceedings.mlr.press/v339/heickal26a.html)）
   - **作用与优劣**：该研究通过 `PROGFEED` 数据集实证对比了自然语言提示与失败测试用例反馈对编程学习的影响，提示本项目不能仅凭“传入运行日志”就宣称效果创新，从而推动研究二明确区分执行观测与掌握推断。
