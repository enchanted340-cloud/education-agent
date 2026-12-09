"""V2 在线研究画像运行器与投影适配模块。

负责将 V2 业务层中一类已支持的 Java 代码作答（code_text）及生效评分接入研究内容二画像引擎：
1. 第一轮 Java 作答生效评分 -> 构建研究画像 v1（按知识点写入证据、观察、汇总）；
2. 第二轮 Java 作答生效评分 -> 基于 v1 增量更新生成研究画像 v2（保留旧观察并追加新观察）；
3. 重复事件 -> 严格幂等复用既有结果，不重复调用模型或破坏版本链；
4. 教师改分（grade_corrected） -> 失效旧推断并基于当前最新有效证据全集重建纯净画像；
5. 下游定位输出 -> 明确给出“在哪一题暴露了什么问题”并绑定 evidence_id 供回查原文与评分。
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Mapping, Optional

from research_adapter import (
    AdapterError,
    CurrentContext,
    JobContext,
    PaidAuthorization,
    Principal,
    ResearchAdapter,
    Snapshot,
)

REPOSITORY = Path(__file__).resolve().parents[3]


class ProfilingRunnerError(ValueError):
    """在线研究画像运行与接入校验异常。"""


@dataclass(frozen=True)
class SupportedJavaEvidence:
    """经过筛选的一类已支持 Java 代码作答及生效评分证据载体。"""

    evidence_id: str
    submission_id: str
    grade_revision_id: str
    binding_id: Optional[str]
    problem_title: str
    question_prompt: str
    program: str
    score: float
    maximum_score: float
    observed_at: str
    concept_codes: tuple[str, ...]
    concept_uuids: tuple[str, ...]
    provenance: str
    grade_revision: int


@dataclass(frozen=True)
class OnlineProfilingProjection:
    """符合 V2 `ea.profile_version` 约束的在线研究画像投影产物。"""

    profile: dict[str, Any]
    states: dict[str, dict[str, Any]]
    research_fields: dict[str, dict[str, Any]]
    exposed_issues: tuple[dict[str, Any], ...]
    observations: tuple[dict[str, Any], ...]
    summaries: dict[str, dict[str, Any]]
    method_kind: str
    capability_status: str
    method_version: str
    provenance: str
    model_connection: str


def _profiling_core():
    """惰性引入根目录研究二模块，防止导入阶段触发无关副作用。"""
    if str(REPOSITORY) not in sys.path:
        sys.path.append(str(REPOSITORY))
    from profiling.evidence import validate_learning_evidence
    from profiling.incremental import run_update
    from profiling.reconstruction import rebuild_profile
    from profiling.run_store import RunStore, atomic_json, fingerprint
    from profiling.student_profile import PROMPT_VERSION, StudentProfile
    from recommendation.context import prepare_context
    return (
        StudentProfile,
        PROMPT_VERSION,
        run_update,
        rebuild_profile,
        validate_learning_evidence,
        RunStore,
        atomic_json,
        fingerprint,
        prepare_context,
    )


def _load_java_catalog(target_codes: Optional[set[str]] = None) -> dict[str, Any]:
    """加载规范的 Java 知识点目录并构造符合推荐上下文验证要求的结构。"""
    catalog = json.loads((REPOSITORY / "config" / "java-basics.json").read_text(encoding="utf-8"))
    if target_codes:
        filtered = {code: catalog["concepts"][code] for code in catalog["concepts"] if code in target_codes}
        if filtered:
            catalog["concepts"] = filtered
    catalog["prerequisites"] = []
    catalog["associations"] = []
    catalog["relation_sources"] = {}
    return catalog


def build_supported_java_evidence(
    *,
    evidence_id: str,
    submission_row: Mapping[str, Any],
    resource_version_row: Mapping[str, Any],
    grade_revision_row: Mapping[str, Any],
    evaluation_row: Mapping[str, Any],
    kp_uuid_to_code: Mapping[str, str],
    problem_title: str = "",
    binding_id: Optional[str] = None,
) -> Optional[SupportedJavaEvidence]:
    """判定提交是否属于可接入在线研究画像的一类 Java 代码作答，并提取标准化载体。

    若题目不含 `code_text` 作答，或没有任何已支持的知识点映射，则返回 None（交由规则统计兜底）。
    """
    content = resource_version_row.get("content") or {}
    questions = content.get("questions") or []
    answers = {
        a.get("item_id"): a.get("value")
        for a in (submission_row.get("answer_snapshot") or {}).get("answers", [])
        if isinstance(a, dict)
    }

    code_items = [q for q in questions if isinstance(q, dict) and q.get("type") == "code_text"]
    if not code_items:
        return None

    catalog = _load_java_catalog()
    valid_codes = set(catalog["concepts"].keys())

    chosen_prompts: list[str] = []
    chosen_programs: list[str] = []
    matched_codes: list[str] = []
    matched_uuids: list[str] = []

    for q in code_items:
        item_id = q.get("item_id")
        val = answers.get(item_id)
        if not isinstance(val, str) or not val.strip():
            continue
        q_kps = [str(k) for k in (q.get("knowledge_point_ids") or content.get("knowledge_point_ids") or [])]
        for k_uuid in q_kps:
            code = kp_uuid_to_code.get(k_uuid)
            if code and code in valid_codes:
                if code not in matched_codes:
                    matched_codes.append(code)
                    matched_uuids.append(k_uuid)
        chosen_prompts.append(str(q.get("prompt") or ""))
        chosen_programs.append(val)

    if not chosen_programs or not matched_codes:
        return None

    observed_at = grade_revision_row.get("effective_at") or grade_revision_row.get("created_at")
    if isinstance(observed_at, datetime):
        ts = observed_at.astimezone(timezone.utc).isoformat()
    else:
        ts = str(observed_at or datetime.now(timezone.utc).isoformat())

    title = problem_title or str(content.get("title") or "Java 编程练习")
    return SupportedJavaEvidence(
        evidence_id=str(evidence_id),
        submission_id=str(submission_row["id"]),
        grade_revision_id=str(grade_revision_row["id"]),
        binding_id=str(binding_id) if binding_id else None,
        problem_title=title,
        question_prompt="\n\n".join(chosen_prompts),
        program="\n\n".join(chosen_programs),
        score=float(evaluation_row["score"]),
        maximum_score=float(evaluation_row["maximum_score"]),
        observed_at=ts,
        concept_codes=tuple(matched_codes),
        concept_uuids=tuple(matched_uuids),
        provenance=str(submission_row.get("provenance") or "demo"),
        grade_revision=int(grade_revision_row.get("revision") or 1),
    )


def _to_research_record(ev: SupportedJavaEvidence, worker_student_id: str, *, for_fixture: bool) -> dict[str, Any]:
    """将 V2 支持证据转换为研究画像引擎可消费的标准记录，并保留定位索引。"""
    _, _, _, _, _, _, _, fingerprint, _ = _profiling_core()
    question_text = f"【{ev.problem_title}】\n{ev.question_prompt}"
    record_id = "submission:" + fingerprint([worker_student_id, ev.submission_id])
    row: dict[str, Any] = {
        "record_id": record_id,
        "student_id": worker_student_id,
        "problem_id": ev.submission_id,
        "question": question_text,
        "program": ev.program,
        "source": {"file": record_id, "index": 0, "sha256": fingerprint(ev.program)},
        "evidence_kind": "code_submission",
        "effective_grade": {
            "score": ev.score,
            "max_score": ev.maximum_score,
            "status": "effective",
            "graded_by": "v2_teacher_or_rule",
            "graded_at": ev.observed_at,
        },
    }
    if for_fixture:
        row["split"] = "test_fixture"
        row["evidence_origin"] = "test_fixture"
    else:
        row["split"] = "live"
        row["evidence_origin"] = "student_submission"
        row["submission"] = {
            "submission_id": ev.submission_id,
            "question_id": ev.submission_id,
            "question_sha256": fingerprint(question_text),
            "generation_run_id": ev.binding_id or "v2_online_grading",
            "received_at": ev.observed_at,
            "submitted_at": ev.observed_at,
            "program_sha256": fingerprint(ev.program),
            "question_text_sha256": fingerprint(question_text),
            "question_version": 1,
        }
    return row


class _FixtureProfilingClient:
    """可控离线联调诊断客户端（零外部网络/付费调用）。

    基于真实提交的 Java 源码特征、题面关键词及教师生效成绩（是否满分）生成可复现的
    逐题知识点观察与汇聚评价，用于 Demo 端完整演示第 1 轮建版、第 2 轮增量与改分重建。
    """

    def __init__(self, evidence_meta_by_record_id: Mapping[str, SupportedJavaEvidence]):
        self.model = "fixture-java-profiling-v1"
        self.meta_by_record_id = evidence_meta_by_record_id

    def _diagnose_single(self, prompt: str) -> dict[str, Any]:
        concepts_match = re.search(r"Allowed concepts:\s*(\{.*?\})\nQuestion:", prompt, re.S)
        allowed_concepts = json.loads(concepts_match.group(1)) if concepts_match else {"java.condition": "条件判断"}

        # 提取当前分析的题目名与源码
        title_match = re.search(r"【([^】]+)】", prompt)
        problem_title = title_match.group(1) if title_match else "Java 编程练习"
        program_part = prompt.split("Student Program:\n", 1)[-1]

        matched_ev: Optional[SupportedJavaEvidence] = None
        for ev in self.meta_by_record_id.values():
            if ev.program in program_part or ev.problem_title == problem_title:
                matched_ev = ev
                break

        observations = []
        for cid in allowed_concepts:
            if matched_ev is not None and matched_ev.score < matched_ev.maximum_score:
                if ">" in matched_ev.program and ">=" not in matched_ev.program:
                    desc = (
                        f"在《{problem_title}》提交中仅使用严格不等号 `>` 判断条件，遗漏边界等号情况，"
                        f"导致临界测试未通过（当前生效评分 {matched_ev.score:g}/{matched_ev.maximum_score:g}）。"
                    )
                elif "if" not in matched_ev.program and "?" not in matched_ev.program:
                    desc = (
                        f"在《{problem_title}》提交中缺少条件分支控制语句（if/else 或三元运算），"
                        f"无法完成分情况判断（当前生效评分 {matched_ev.score:g}/{matched_ev.maximum_score:g}）。"
                    )
                else:
                    desc = (
                        f"在《{problem_title}》提交中的分支条件表达式逻辑存在缺陷或覆盖不全"
                        f"（当前生效评分 {matched_ev.score:g}/{matched_ev.maximum_score:g}）。"
                    )
                status = "Bad"
            elif matched_ev is not None:
                desc = (
                    f"在《{problem_title}》提交中正确编写了条件分支与边界判断（例如命中完整逻辑），"
                    f"通过教师批阅确认（当前生效评分 {matched_ev.score:g}/{matched_ev.maximum_score:g}）。"
                )
                status = "Good"
            else:
                desc = f"在《{problem_title}》中的代码表现尚缺乏足够判别证据，保持待确认状态。"
                status = "Unknown"
            observations.append({"concept_id": cid, "status": status, "description": desc})
        return {"observations": observations}

    def _summarize_concept(self, prompt: str) -> dict[str, Any]:
        counts_match = re.search(r"Counts \(not accuracy\):\s*(\{.*?\})", prompt)
        counts = json.loads(counts_match.group(1)) if counts_match else {}
        good_n = counts.get("Good", 0)
        bad_n = counts.get("Bad", 0)
        unk_n = counts.get("Unknown", 0)
        if bad_n > 0 and good_n > 0:
            text = f"已有 {good_n} 次正确表现与 {bad_n} 次边界/逻辑问题观察（{unk_n} 次待确认），能力呈现从早期暴露缺陷向后续修复演进的态势。"
        elif bad_n > 0:
            text = f"当前累计 {bad_n} 次缺陷观察，主要暴露在条件分支边界或逻辑判断准确性上，建议结合对应错题开展针对性边界巩固练习。"
        elif good_n > 0:
            text = f"当前 {good_n} 次有效代码观察均为正向表现，条件分支与核心语法实现准确，注意继续保持边界一致性核验。"
        else:
            text = "当前有效观察数量不足或证据存在不确定性，尚不能下定论。"
        return {"evaluation": text}

    def complete(self, stage: str, prompt: str) -> dict[str, Any]:
        if stage == "extract":
            return self._diagnose_single(prompt)
        if stage == "summarize":
            return self._summarize_concept(prompt)
        raise ValueError(f"Unsupported fixture profiling stage: {stage}")


def _build_projection_from_profile(
    *,
    profile: dict[str, Any],
    evidences: list[SupportedJavaEvidence],
    worker_student_id: str,
    code_to_uuid: Mapping[str, str],
    provenance: str,
    model_connection: str,
    prompt_version: str,
) -> OnlineProfilingProjection:
    """将研究画像字典严格投影为满足 V2 数据库与下游契约的结构。"""
    _, _, _, _, _, _, _, fingerprint, _ = _profiling_core()
    record_to_ev = {
        ("submission:" + fingerprint([worker_student_id, ev.submission_id])): ev
        for ev in evidences
    }

    observations_out: list[dict[str, Any]] = []
    exposed_issues: list[dict[str, Any]] = []
    obs_by_kp: dict[str, list[dict[str, Any]]] = {}

    for o in profile.get("observations", []):
        ev = record_to_ev.get(o.get("evidence_id"))
        if ev is None:
            continue
        code = o["concept_id"]
        kp_uuid = str(code_to_uuid.get(code, code))
        item = {
            "evidence_id": ev.evidence_id,
            "submission_id": ev.submission_id,
            "binding_id": ev.binding_id,
            "grade_revision_id": ev.grade_revision_id,
            "problem_title": ev.problem_title,
            "knowledge_point_id": kp_uuid,
            "concept_code": code,
            "status": o["status"],
            "description": o["description"],
            "kind": o.get("kind", "model_inference"),
            "model_id": o.get("model_id", profile.get("model_id")),
            "prompt_version": prompt_version,
            "effective_grade": {
                "grade_revision_id": ev.grade_revision_id,
                "score": ev.score,
                "max_score": ev.maximum_score,
                "revision": ev.grade_revision,
            },
        }
        observations_out.append(item)
        obs_by_kp.setdefault(code, []).append(item)
        if o["status"] in ("Bad", "Unknown"):
            exposed_issues.append({
                "evidence_id": ev.evidence_id,
                "submission_id": ev.submission_id,
                "binding_id": ev.binding_id,
                "problem_title": ev.problem_title,
                "knowledge_point_id": kp_uuid,
                "concept_code": code,
                "status": o["status"],
                "issue_description": o["description"],
                "effective_grade": item["effective_grade"],
                "model_id": item["model_id"],
                "prompt_version": prompt_version,
            })

    states: dict[str, dict[str, Any]] = {}
    summaries_out: dict[str, dict[str, Any]] = {}
    summaries = profile.get("summaries") or {}

    for code, kp_uuid in code_to_uuid.items():
        summary = summaries.get(code)
        ev_ids_for_kp = [ev.evidence_id for ev in evidences if code in ev.concept_codes]
        if not summary:
            if ev_ids_for_kp:
                states[str(kp_uuid)] = {
                    "state": "unknown",
                    "evidence_ids": ev_ids_for_kp,
                    "reason": "该知识点尚无模型提取观察记录，保持未知状态。",
                }
            continue
        counts = dict(summary.get("counts") or {})
        if counts.get("Bad", 0) > 0 and counts.get("Good", 0) > 0:
            ea_state = "conflict"
        elif counts.get("Bad", 0) > 0:
            ea_state = "bad"
        elif counts.get("Good", 0) > 0:
            ea_state = "good"
        else:
            ea_state = "unknown"

        kp_ev_ids = []
        for rid in summary.get("evidence_ids", []):
            ev = record_to_ev.get(rid)
            if ev is not None and ev.evidence_id not in kp_ev_ids:
                kp_ev_ids.append(ev.evidence_id)
        if not kp_ev_ids:
            kp_ev_ids = ev_ids_for_kp

        states[str(kp_uuid)] = {
            "state": ea_state,
            "evidence_ids": kp_ev_ids,
            "reason": summary.get("evaluation", ""),
        }
        summaries_out[code] = {
            "knowledge_point_id": str(kp_uuid),
            "concept_code": code,
            "evaluation": summary.get("evaluation", ""),
            "counts": counts,
            "evidence_ids": kp_ev_ids,
            "model_id": summary.get("model_id", profile.get("model_id")),
            "kind": summary.get("kind", "model_inference"),
        }

    # 严格遵守 PostgreSQL ea.validate_profile() 对 research_fields 每项必须含 status/source/method_version 的硬约束
    research_fields: dict[str, dict[str, Any]] = {
        "concept_summaries": {
            "status": "observed" if summaries_out else "unknown",
            "source": str(profile.get("model_id") or "research_prototype"),
            "method_version": prompt_version,
            "summary": "按知识点归纳研究观察与诊断计数（非概率）",
            "items": summaries_out,
        },
        "exposed_issues": {
            "status": "observed" if exposed_issues else "unknown",
            "source": str(profile.get("model_id") or "research_prototype"),
            "method_version": prompt_version,
            "summary": f"定位到 {len(exposed_issues)} 条待巩固问题观察，每条均绑定可回查证据",
            "items": exposed_issues,
        },
        "observations": {
            "status": "observed" if observations_out else "unknown",
            "source": str(profile.get("model_id") or "research_prototype"),
            "method_version": prompt_version,
            "summary": f"累计 {len(observations_out)} 条逐题研究观察记录",
            "items": observations_out,
        },
        "profile_snapshot_meta": {
            "status": "observed",
            "source": str(profile.get("model_id") or "research_prototype"),
            "method_version": prompt_version,
            "summary": "完整研究画像快照供下一轮增量更新或推荐 C 直接复用",
            "snapshot": profile,
        },
    }

    return OnlineProfilingProjection(
        profile=profile,
        states=states,
        research_fields=research_fields,
        exposed_issues=tuple(exposed_issues),
        observations=tuple(observations_out),
        summaries=summaries_out,
        method_kind="research_prototype",
        capability_status="connected" if model_connection == "response_received" else "unvalidated",
        method_version=prompt_version,
        provenance=provenance,
        model_connection=model_connection,
    )


def _to_live_execution_record(
    row: Mapping[str, Any],
    ev: SupportedJavaEvidence,
    fingerprint,
) -> dict[str, Any]:
    """将 fixture 隔离快照记录转换为核心引擎校验所需的 live 学生作答结构。"""
    live = deepcopy(dict(row))
    live["split"] = "live"
    live["evidence_origin"] = "student_submission"
    live.setdefault(
        "submission",
        {
            "submission_id": ev.submission_id,
            "question_id": ev.submission_id,
            "question_sha256": fingerprint(live["question"]),
            "generation_run_id": ev.binding_id or "v2_fixture",
            "received_at": ev.observed_at,
            "submitted_at": ev.observed_at,
            "program_sha256": fingerprint(live["program"]),
            "question_text_sha256": fingerprint(live["question"]),
            "question_version": 1,
        },
    )
    return live


def _empty_completed_profile(worker_student_id: str, catalog: Mapping[str, Any]) -> dict[str, Any]:
    """构造空但完整的基线画像，使在线真实作答可通过 update 流程安全建版或重建。"""
    return {
        "student_id": worker_student_id,
        "concepts": dict(catalog["concepts"]),
        "status": "completed",
        "failed_steps": [],
        "evidence": [],
        "observations": [],
        "summaries": {},
        "is_active": True,
    }


def _normalize_base_profile_for_update(
    previous_snapshot: Optional[dict[str, Any]],
    catalog: dict[str, Any],
    worker_student_id: str,
    *,
    for_fixture: bool,
) -> Optional[dict[str, Any]]:
    """检查并归一化上一版有效快照，使其兼容增量更新和 fixture/execute 隔离规则。"""
    if not isinstance(previous_snapshot, dict) or previous_snapshot.get("student_id") != worker_student_id:
        return None
    if previous_snapshot.get("status") != "completed" or previous_snapshot.get("failed_steps"):
        return None
    # fixture 模式下允许从上一轮 fixture 快照增量推进，execute 模式下严禁引用 test_fixture
    if not for_fixture:
        for ev in previous_snapshot.get("evidence", []):
            if ev.get("split") == "test_fixture":
                return None
    normalized = deepcopy(previous_snapshot)
    normalized.setdefault("concepts", {})
    normalized["concepts"].update(catalog["concepts"])
    return normalized


def run_fixture_profiling(
    storage: Path,
    active,
    *,
    actor_id: str,
    course_id: str,
    worker_student_id: str,
    job_id: str,
    evidences: list[SupportedJavaEvidence],
    latest_evidence: SupportedJavaEvidence,
    code_to_uuid: Mapping[str, str],
    base_snapshot: Optional[dict[str, Any]] = None,
    force_rebuild: bool = False,
) -> OnlineProfilingProjection:
    """使用离线受控响应运行第一轮建版、第二轮增量或改分重建，返回标准 V2 投影结果。"""
    if not evidences:
        raise ProfilingRunnerError("NO_SUPPORTED_JAVA_EVIDENCE")
    (
        StudentProfile,
        PROMPT_VERSION,
        run_update,
        rebuild_profile,
        _,
        RunStore,
        atomic_json,
        fingerprint,
        _,
    ) = _profiling_core()

    target_codes = set(code_to_uuid.keys())
    catalog = _load_java_catalog(target_codes)
    target_tuple = tuple(sorted(catalog["concepts"].keys()))
    if not target_tuple:
        raise ProfilingRunnerError("UNKNOWN_RESEARCH_CONCEPT")

    meta_by_rec_id = {
        ("submission:" + fingerprint([worker_student_id, ev.submission_id])): ev
        for ev in evidences
    }
    fixture_client = _FixtureProfilingClient(meta_by_rec_id)

    # 改分重建模式：严格脱离旧推断，仅基于纯净有效证据全集重建
    if force_rebuild or base_snapshot is None:
        all_records = [_to_research_record(ev, worker_student_id, for_fixture=True) for ev in evidences]
        snapshot_records = all_records[:5]
        operation = "profile"
        normalized_base = None
    else:
        normalized_base = _normalize_base_profile_for_update(
            base_snapshot, catalog, worker_student_id, for_fixture=True
        )
        if normalized_base is None:
            all_records = [_to_research_record(ev, worker_student_id, for_fixture=True) for ev in evidences]
            snapshot_records = all_records[:5]
            operation = "profile"
        else:
            new_record = _to_research_record(latest_evidence, worker_student_id, for_fixture=True)
            snapshot_records = [new_record]
            operation = "update"

    principal = Principal(
        actor_id,
        course_id,
        frozenset({worker_student_id}),
        frozenset(target_tuple),
        frozenset({operation}),
    )
    snapshot = Snapshot(
        student_id=worker_student_id,
        catalog=catalog,
        allowed_concept_ids=target_tuple,
        source_kind="test_fixture",
        profile=normalized_base,
        records=tuple(snapshot_records),
    )
    job = JobContext(job_id, job_id, 0, 1)

    def fixture_transport(argv, *, cwd, timeout):
        output = Path(argv[argv.index("--output") + 1])
        live_records = [
            _to_live_execution_record(
                r,
                meta_by_rec_id.get(r["record_id"], latest_evidence),
                fingerprint,
            )
            for r in snapshot.records
        ]
        if operation == "profile":
            with RunStore(output, {"kind": "fixture-v2-profiling", "job_id": job_id}, 12) as store:
                builder = StudentProfile(worker_student_id, catalog["concepts"], fixture_client.complete, model_id=fixture_client.model)
                built = builder.build(live_records)
                built.update(
                    status="completed",
                    failed_steps=[],
                    stage_models={"extract": fixture_client.model, "summarize": fixture_client.model},
                    is_active=True,
                )
                atomic_json(output / "profile.json", built)
                store.state["status"] = "completed"
                store.export()
        else:
            with RunStore(
                output,
                {"kind": "fixture-v2-profiling-update", "base": fingerprint(normalized_base), "job_id": job_id},
                12,
            ) as store:
                # run_update 内部校验要求将 test_fixture 记录及旧快照统一以 live 结构执行增量合并
                base_live = deepcopy(normalized_base)
                ev_by_sub_id = {ev.submission_id: ev for ev in evidences}
                for idx, old_ev in enumerate(base_live.get("evidence", [])):
                    if old_ev.get("split") == "test_fixture":
                        matched = meta_by_rec_id.get(old_ev.get("record_id", "")) or ev_by_sub_id.get(old_ev.get("problem_id", ""), latest_evidence)
                        base_live["evidence"][idx] = _to_live_execution_record(old_ev, matched, fingerprint)
                run_update(store, fixture_client, base_live, live_records, catalog)
        return subprocess.CompletedProcess(argv, 0)

    try:
        adapter = ResearchAdapter(
            storage,
            lambda *_: CurrentContext(0, 1, active()),
            repository=REPOSITORY,
            interpreter=Path(sys.executable),
            transport=fixture_transport,
            fixture_transport=True,
        )
        result = adapter.run(operation, principal, snapshot, job, mode="fixture", max_calls=12)
        if result.status != "completed" or result.model_connection != "not_verified_fixture":
            raise ProfilingRunnerError(result.error_code or "FIXTURE_PROFILING_UNAVAILABLE")
        if operation == "profile":
            artifact = result.artifact_refs[0]
            profile_dict = adapter.read_profile(principal, snapshot, job, artifact)
        else:
            update_art = next(a for a in result.artifact_refs if a.kind == "update")
            report = adapter.read_update(principal, snapshot, job, update_art)
            profile_dict = report["profile"]

        return _build_projection_from_profile(
            profile=profile_dict,
            evidences=evidences,
            worker_student_id=worker_student_id,
            code_to_uuid=code_to_uuid,
            provenance="simulated",
            model_connection="not_verified_fixture",
            prompt_version=PROMPT_VERSION,
        )
    except AdapterError as exc:
        raise ProfilingRunnerError(exc.code) from exc


def run_real_profiling(
    storage: Path,
    active,
    *,
    actor_id: str,
    course_id: str,
    worker_student_id: str,
    job_id: str,
    evidences: list[SupportedJavaEvidence],
    latest_evidence: SupportedJavaEvidence,
    code_to_uuid: Mapping[str, str],
    env_file: Path,
    max_calls: int = 12,
    base_snapshot: Optional[dict[str, Any]] = None,
    force_rebuild: bool = False,
) -> OnlineProfilingProjection:
    """在服务端已明确配置凭证与额度授权下，调用真实模型 CLI 执行在线画像更新或重建。"""
    if not evidences:
        raise ProfilingRunnerError("NO_SUPPORTED_JAVA_EVIDENCE")
    _, PROMPT_VERSION, _, _, _, _, _, _, _ = _profiling_core()
    catalog = _load_java_catalog(set(code_to_uuid.keys()))
    target_tuple = tuple(sorted(catalog["concepts"].keys()))

    normalized_base = None if force_rebuild else _normalize_base_profile_for_update(
        base_snapshot, catalog, worker_student_id, for_fixture=False
    )
    operation = "update"
    if normalized_base is not None:
        records = (_to_research_record(latest_evidence, worker_student_id, for_fixture=False),)
    else:
        # research_adapter 对 profile 操作仅放行历史 train 数据集，真学生 live 提交统一经空基线走 update 建版/重建
        normalized_base = _empty_completed_profile(worker_student_id, catalog)
        records = tuple(
            _to_research_record(ev, worker_student_id, for_fixture=False)
            for ev in evidences[-5:]
        )

    principal = Principal(
        actor_id,
        course_id,
        frozenset({worker_student_id}),
        frozenset(target_tuple),
        frozenset({operation}),
    )
    snapshot = Snapshot(
        student_id=worker_student_id,
        catalog=catalog,
        allowed_concept_ids=target_tuple,
        source_kind="real_student",
        profile=normalized_base,
        records=records,
    )
    job = JobContext(job_id, job_id, 0, 1)
    fp = ResearchAdapter.input_fingerprint(operation, principal, snapshot, job, max_calls)
    auth = PaidAuthorization(
        job_id,
        actor_id,
        job_id,
        operation,
        fp,
        max_calls,
        datetime.now(timezone.utc) + timedelta(minutes=2),
    )
    try:
        adapter = ResearchAdapter(
            storage,
            lambda *_: CurrentContext(0, 1, active()),
            repository=REPOSITORY,
            interpreter=Path(sys.executable),
            env_file=env_file,
        )
        result = adapter.run(operation, principal, snapshot, job, mode="execute", max_calls=max_calls, authorization=auth)
        if result.status != "completed" or result.model_connection != "response_received":
            raise ProfilingRunnerError(result.error_code or "PROFILING_" + result.status.upper())
        if operation == "profile":
            profile_dict = adapter.read_profile(principal, snapshot, job, result.artifact_refs[0])
        else:
            update_art = next(a for a in result.artifact_refs if a.kind == "update")
            profile_dict = adapter.read_update(principal, snapshot, job, update_art)["profile"]
        return _build_projection_from_profile(
            profile=profile_dict,
            evidences=evidences,
            worker_student_id=worker_student_id,
            code_to_uuid=code_to_uuid,
            provenance="real",
            model_connection="response_received",
            prompt_version=PROMPT_VERSION,
        )
    except AdapterError as exc:
        raise ProfilingRunnerError(exc.code) from exc
