"""Output formatting for DDL predictions."""

from __future__ import annotations

import json
import re
import sys
from collections import deque
from dataclasses import dataclass, field

from dbt_plan.findings import Finding
from dbt_plan.predictor import RISK_SAFETY, DDLPrediction, Safety
from dbt_plan_mcp.report_validation import report_severity

_SAFETY_ORDER = {Safety.DESTRUCTIVE: 0, Safety.WARNING: 1, Safety.SAFE: 2}
_SAFETY_ICON = {
    Safety.DESTRUCTIVE: "\U0001f534",  # red circle
    Safety.WARNING: "\u26a0\ufe0f",  # warning
    Safety.SAFE: "\u2705",  # check mark
}

# ANSI color codes for terminal output
_SAFETY_COLOR = {
    Safety.DESTRUCTIVE: "\033[31m",  # red
    Safety.WARNING: "\033[33m",  # yellow
    Safety.SAFE: "\033[32m",  # green
}
_RESET = "\033[0m"
_BOLD = "\033[1m"


_MAX_DOWNSTREAM_NAMES = 5  # Truncate long downstream lists for readability
_MAX_IMPACT_LINES = 10  # Beyond this a pull request comment is unreadable
_MAX_DATA_TEST_NAME = 50
_DATA_TEST_NAME_TAIL = 12


def _impacts_to_show(impacts: list, limit: int = _MAX_IMPACT_LINES) -> tuple[list, int]:
    """The cascade impacts to print, worst first, and how many were held back.

    A `select *` chain can put every model in the project downstream of one
    change, and a hundred bullets in a pull request comment is a wall nobody
    reads. Sorted before truncating so the cut only ever removes the least
    severe; `--format json` still carries all of them. A limit of 0 means no
    limit -- print every impact.
    """
    ordered = sorted(
        impacts, key=lambda imp: _SAFETY_ORDER[RISK_SAFETY.get(imp.risk, Safety.WARNING)]
    )
    if limit == 0:
        return ordered, 0
    return ordered[:limit], max(0, len(ordered) - limit)


def _exposure_line(exposure) -> str:
    """`name (type) -- owner`, dropping whichever half dbt does not carry."""
    parts = f"{exposure.name} ({exposure.type})" if exposure.type else exposure.name
    owner = exposure.owner()
    return f"{parts} -- owner: {owner}" if owner else parts


def _display_impact_name(impact) -> str:
    """Shorten generated data-test names without changing their stable identifier."""
    name = impact.model_name
    if not impact.risk.startswith("data_test_") or len(name) <= _MAX_DATA_TEST_NAME:
        return name
    head = _MAX_DATA_TEST_NAME - len("...") - _DATA_TEST_NAME_TAIL
    return f"{name[:head]}...{name[-_DATA_TEST_NAME_TAIL:]}"


def _display_impact_names(impacts: list) -> list[str]:
    """Keep full identifiers when distinct names would shorten identically."""
    candidates = [_display_impact_name(impact) for impact in impacts]
    originals: dict[str, set[str]] = {}
    for candidate, impact in zip(candidates, impacts, strict=True):
        originals.setdefault(candidate, set()).add(impact.model_name)
    return [
        impact.model_name if len(originals[candidate]) > 1 else candidate
        for candidate, impact in zip(candidates, impacts, strict=True)
    ]


def _format_downstream_line(downstream: list[str]) -> str:
    """Format downstream model list, truncating if too long."""
    total = len(downstream)
    if total <= _MAX_DOWNSTREAM_NAMES:
        names = ", ".join(downstream)
    else:
        shown = ", ".join(downstream[:_MAX_DOWNSTREAM_NAMES])
        names = f"{shown}, ... and {total - _MAX_DOWNSTREAM_NAMES} more"
    return f"  Downstream: {names} ({total} model(s))"


@dataclass
class CheckResult:
    """Full result of a dbt-plan check."""

    predictions: list[DDLPrediction] = field(default_factory=list)
    downstream_map: dict[str, list[str]] = field(default_factory=dict)
    parse_failures: list[str] = field(default_factory=list)
    skipped_models: list[str] = field(default_factory=list)
    # Models the manifest declares but the compile never produced. The mirror
    # image of skipped_models, and the more dangerous direction: a model absent
    # from both compiled directories produces no diff entry at all, so it is
    # silently never examined.
    uncompiled_models: list[str] = field(default_factory=list)
    # Source files newer than the manifest describing them, which means `target/`
    # may not reflect the code. Every verdict rests on it, so this is reported
    # even when nothing else is -- an empty diff from a stale compile reads as
    # "nothing changed".
    stale_sources: list[str] = field(default_factory=list)
    # Reviewed-and-accepted models. Kept here rather than on DDLPrediction so
    # the predictor stays a pure function of config x column diff, with no
    # knowledge of CI policy.
    acknowledge_models: list[str] = field(default_factory=list)
    # A baseline (base snapshot) the check could not read. "missing" is an older
    # or interrupted snapshot -- recoverable, but deleted-model detection is off.
    # "corrupt" means the manifest exists and will not parse, so the snapshot is
    # not the revision it claims to be. Either way the report must not be read
    # as safe (see #155).
    baseline_problem: str | None = None
    # Cascade impacts printed per model in text/github output; 0 means all.
    # The default is the historical cap. JSON always carries every impact.
    max_cascade_lines: int = field(default=_MAX_IMPACT_LINES, kw_only=True)

    analysis: dict = field(default_factory=dict)
    # Names resolving to more than one manifest resource cannot authorize a waiver.
    ambiguous_resources: set[str] = field(default_factory=set)
    # Actual exact-policy exclusions, never prediction rows or evidence of safety.
    ignored_models: list[str] = field(default_factory=list)
    unmatched_ignore_models: list[str] = field(default_factory=list)
    # None identifies legacy callers without producer provenance, not zero facts.
    findings: tuple[Finding, ...] | None = None
    causal_graph: dict | None = None

    def is_acknowledged(self, pred: DDLPrediction) -> bool:
        return pred.model_name in self.acknowledge_models

    def own_waived(self, pred: DDLPrediction) -> bool:
        return (
            self.is_acknowledged(pred)
            and pred.model_name not in self.ambiguous_resources
            and pred.known_operations
        )

    def impact_waiver_reason(self, impact) -> str:
        if impact.model_name in self.ambiguous_resources:
            return "active: resource name is ambiguous; cannot acknowledge unambiguously"
        if (
            impact.risk not in RISK_SAFETY
            or impact.risk in {"data_test_unreadable", "unit_test_unreadable"}
            or not impact.waiver_allowed
        ):
            return "active: uncertainty cannot be acknowledged"
        if impact.model_name not in self.acknowledge_models:
            return "active: affected resource not acknowledged"
        return "waived: affected resource explicitly acknowledged"

    def impact_waived(self, impact) -> bool:
        return self.impact_waiver_reason(impact).startswith("waived:")

    def acknowledgement_label(self, pred: DDLPrediction) -> str:
        if not self.is_acknowledged(pred):
            return ""
        if self.own_waived(pred):
            return "[ACKNOWLEDGED: own findings only]"
        return "[ACKNOWLEDGEMENT NOT APPLIED: uncertain finding or ambiguous resource]"


_BASELINE_PROBLEMS: dict[str, str] = {
    "missing": (
        "baseline has no manifest.json -- an older or interrupted snapshot. "
        "Deleted-model detection is off. Re-run 'dbt-plan snapshot'."
    ),
    "corrupt": (
        "baseline manifest.json will not parse, so this snapshot is not the "
        "revision it claims to be. Deleted-model detection is off. Re-run "
        "'dbt-plan snapshot', or treat this report as unverifiable."
    ),
}


def _has_nothing_to_report(result: CheckResult) -> bool:
    """True only when there is genuinely nothing to say.

    Returning "no model changes detected" while holding an unreported warning is
    how a check that never looked at a model comes out green. Predictions are not
    the only finding: a model missing from the manifest, one that failed to parse,
    and one the compile never produced all have to survive to the output.

    A stale `target/` is the strongest of these, because an empty diff is exactly
    what a failed compile produces. An unreadable baseline is the same class: it
    is the difference between "nothing changed" and "I could not look".
    """
    return not (
        result.predictions
        or result.parse_failures
        or result.skipped_models
        or result.uncompiled_models
        or result.stale_sources
        or result.baseline_problem
        or result.ignored_models
        or result.unmatched_ignore_models
        or result.findings
    )


def _github_code_span(value: str) -> str:
    delimiter = "`" * (max((len(run) for run in re.findall(r"`+", value)), default=0) + 1)
    return f"{delimiter} {value} {delimiter}"


def _ignore_sections(result: CheckResult, *, github: bool = False) -> list[str]:
    lines = []
    for heading, names in (
        ("Excluded by exact ignore policy (not checked)", result.ignored_models),
        ("Unmatched ignore names (informational)", result.unmatched_ignore_models),
    ):
        if names:
            lines.append(("#### " if github else "") + heading + ":")
            lines.append("")
            lines.extend(
                f"- {_github_code_span(name) if github else name}" for name in sorted(set(names))
            )
            lines.append("")
    return lines


_REVIEW_NEXT_STEPS = {
    "read_unresolved": "Resolve the unreadable downstream SQL and recompile before rerunning check.",
    "parse_failed": (
        "Use explicit output columns or provide the missing relation evidence, then recompile."
    ),
    "missing_manifest_resource": "Use matching compiled SQL and manifest artifacts, then rerun check.",
    "missing_compiled_sql": "Complete compilation for the requested models, then rerun check.",
    "stale_source": "Recompile the current model and macro sources, then rerun check.",
    "baseline_missing": "Capture a baseline from the intended base revision, then rerun check.",
    "baseline_corrupt": "Capture a baseline from the intended base revision, then rerun check.",
}


def _review_sections(result: CheckResult, severity: str, *, github: bool = False) -> list[str]:
    """Surface the existing consumer verdict without changing counts or exit policy."""
    prefix = "> " if github else ""
    if severity == "safe":
        status = "Review: NO REPORTED RISKS (before policy; supplied artifacts only)"
    else:
        status = f"Review required: {severity.upper()} (before policy; exit policy is separate)"
    lines = [prefix + status]
    if result.ignored_models:
        lines.append(
            prefix
            + f"Excluded: {len(set(result.ignored_models))} model(s) by ignore policy; not checked"
        )
    reasons = {fact.evidence.reason_code for fact in result.findings or ()}
    for values, code in (
        (result.parse_failures, "parse_failed"),
        (result.skipped_models, "missing_manifest_resource"),
        (result.uncompiled_models, "missing_compiled_sql"),
        (result.stale_sources, "stale_source"),
    ):
        if values:
            reasons.add(code)
    if result.baseline_problem:
        reasons.add("baseline_" + result.baseline_problem)
    advice = sorted({_REVIEW_NEXT_STEPS[code] for code in reasons if code in _REVIEW_NEXT_STEPS})
    if severity != "safe" and (not advice or severity == "destructive"):
        advice.insert(
            0, "Review the finding evidence and affected source files before running dbt."
        )
    lines.extend(prefix + "Next: " + step for step in advice)
    return [*lines, ""]


def _finding_sections(result: CheckResult, *, github: bool = False) -> list[str]:
    """Render every raw fact; existing model rows continue to describe exit policy."""
    if result.causal_graph is not None:
        return _causal_sections(result, github=github)
    if not result.findings:
        return []
    lines = [("#### " if github else "") + "Canonical findings (before policy)", ""]
    for fact in result.findings:

        def resource(ref):
            if ref is None:
                return "report"
            label = ref.unique_id or ref.name
            if ref.candidates and ref.unique_id is None:
                label += " [candidates: " + ", ".join(ref.candidates) + "]"
            if ref.original_file_path:
                label += f" ({ref.original_file_path})"
            return label

        lines.append(
            f"- {fact.severity.upper()} {fact.rule_code}: "
            f"{resource(fact.source)} -> {resource(fact.affected)}; {fact.message}"
            + (f"; column: {fact.column}" if fact.column else "")
        )
        ev = fact.evidence
        lines.append(
            f"  Evidence: {ev.origin} / {ev.state} / {ev.reason_code}; "
            f"raw risk: {fact.raw_risk}; waiver eligible: {str(fact.waiver_allowed).lower()}"
        )
        if fact.columns or fact.columns_added or fact.columns_removed:
            lines.append(
                f"  Columns: {', '.join(fact.columns) or '(none)'}; "
                f"added: {', '.join(fact.columns_added) or '(none)'}; "
                f"removed: {', '.join(fact.columns_removed) or '(none)'}"
            )
        if ev.compiled_path:
            lines.append(f"  Compiled SQL: {ev.compiled_path}")
        if fact.uncertainty:
            lines.append("  Review: " + ", ".join(fact.uncertainty))
        lines.append("")
    return lines


# Local explanation limits; the existing #102 model/impact limits stay unchanged.
_MAX_EXPLANATIONS = 10
_MAX_ROUTE_STEPS = 8
_MAX_EXPLANATION_COLUMNS = 8
_MAX_EXPLANATION_LABEL = 240


def _file_link(path: str) -> str:
    """Encode a canonical relative path as UTF-8; no URL/network dependency."""
    safe = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/"
    return "./" + "".join(chr(b) if b in safe else f"%{b:02X}" for b in path.encode("utf-8"))


def _causal_sections(result: CheckResult, *, github: bool = False) -> list[str]:
    """One representative BFS route per shown association, never all simple paths."""
    graph = result.causal_graph
    if graph is None:
        return []

    def label(value):
        value = str(value)
        value = "".join(c if c.isprintable() else " " for c in value)
        if len(value) > _MAX_EXPLANATION_LABEL:
            omitted = len(value) - _MAX_EXPLANATION_LABEL
            value = value[:_MAX_EXPLANATION_LABEL] + f"… ({omitted} characters omitted)"
        if github:
            import html

            value = html.escape(value)
            for c in "\\`*_[]|":
                value = value.replace(c, "\\" + c)
        return value

    def resource(ref):
        if ref is None:
            return "report"
        name = label(ref["unique_id"] or ref["name"])
        path = ref.get("original_file_path")
        if path:
            # Only canonical original paths are accepted; never compiled offsets.
            if github and len(path) <= _MAX_EXPLANATION_LABEL:
                name += f" ([{label(path)}]({_file_link(path)}))"
            else:
                name += f" ({label(path)})"
        return name

    def key(ref):
        return json.dumps(ref, sort_keys=True)

    def columns(values):
        shown = ", ".join(label(c) for c in values[:_MAX_EXPLANATION_COLUMNS]) or "(not recorded)"
        if len(values) > _MAX_EXPLANATION_COLUMNS:
            shown += f"; {len(values) - _MAX_EXPLANATION_COLUMNS} columns omitted"
        return shown

    nodes = {key(n["resource"]): n for n in graph["nodes"]}
    adjacency = {}
    for index, edge in enumerate(graph["edges"]):
        # Empty/nonmatching checks are observations, never traversable read flow.
        if edge["kind"] == "read_check":
            continue
        adjacency.setdefault(key(edge["source"]), []).append((key(edge["target"]), index))
    for edges in adjacency.values():
        edges.sort(key=lambda pair: (pair[0], graph["edges"][pair[1]]["kind"] != "read", pair[1]))

    lines = [("#### " if github else "") + "Causal explanations (before policy)", ""]
    shown_edges = set()
    associations = graph["associations"]
    # Preserve canonical indices; sorting only chooses the human display order.
    ordered = sorted(
        associations,
        key=lambda a: (
            {"destructive": 0, "warning": 1, "safe": 2}.get(
                result.findings[a["finding_index"]].severity, 1
            ),
            a["finding_index"],
        ),
    )
    for association in ordered[:_MAX_EXPLANATIONS]:
        fact = result.findings[association["finding_index"]]
        lines.append(
            f"- {fact.severity.upper()} {label(fact.rule_code)}: "
            f"source {resource(association['source'])}; affected {resource(association['affected'])}"
        )
        lines.append(
            f"  {label(fact.message)}" + (f"; column: {label(fact.column)}" if fact.column else "")
        )
        if association["columns_added"] or association["columns_removed"]:
            lines.append(
                f"  Source change: added {columns(association['columns_added'])}; "
                f"removed {columns(association['columns_removed'])}"
            )
        else:
            lines.append("  Source change: not recorded")
        lines.append(
            f"  Affected/evidence columns: {columns(fact.columns)}; "
            f"evidence: {label(fact.evidence.origin)} / {label(fact.evidence.state)} / "
            f"{label(fact.evidence.reason_code)}; raw risk: {label(fact.raw_risk)}; "
            f"waiver eligible: {str(fact.waiver_allowed).lower()}"
        )
        if fact.evidence.compiled_path:
            lines.append(
                f"  Compiled SQL (not a source/Jinja line): {label(fact.evidence.compiled_path)}"
            )
        if fact.uncertainty:
            lines.append(f"  Review: {columns(fact.uncertainty)}")
        for role in ("source", "affected"):
            node = nodes.get(key(association[role]))
            if node:
                lines.append(
                    f"  {role.capitalize()} config: materialized={label(node['materialization'])}; "
                    f"on_schema_change={label(node['on_schema_change'])}"
                )
        source, target = key(association["source"]), key(association["affected"])
        if source != target:
            parents = {source: None}
            queue = deque([source])
            while queue and target not in parents:
                current = queue.popleft()
                for other, index in adjacency.get(current, ()):
                    if other not in parents:
                        parents[other] = (current, index)
                        queue.append(other)
            route = []
            current = target
            while current in parents and parents[current] is not None:
                current, index = parents[current]
                route.append(index)
            route.reverse()
            if not route:
                lines.append("  Route unknown/interrupted: association is not a direct read edge.")
            for index in route[:_MAX_ROUTE_STEPS]:
                edge = graph["edges"][index]
                shown_edges.add(index)
                ev = edge["evidence"]
                status = (
                    "candidate dependency; column flow unknown"
                    if edge["kind"] == "dependency"
                    else "declared consumer; column flow unknown"
                    if edge["kind"] == "declared_consumer"
                    else "exact direct compiled read; root attribution not established"
                    if ev["state"] == "exact"
                    else "fallback candidate read"
                    if ev["state"] == "conservative"
                    else "unknown read"
                )
                lines.append(
                    f"  Step: {resource(edge['source'])} -> {resource(edge['target'])}; "
                    f"{status}; removed {columns(edge['columns_removed'])}"
                )
                node = nodes.get(key(edge["target"]))
                if node:
                    lines.append(
                        f"    Config: materialized={label(node['materialization'])}; "
                        f"on_schema_change={label(node['on_schema_change'])}"
                    )
            if len(route) > _MAX_ROUTE_STEPS:
                lines.append(f"  {len(route) - _MAX_ROUTE_STEPS} route steps omitted.")
        lines.append("")
    # Surface actual observations even when no source-to-affected route exists.
    observations = [
        i
        for i, e in enumerate(graph["edges"])
        if i not in shown_edges and e["kind"] in {"read", "read_check"}
    ]
    for index in observations[:_MAX_ROUTE_STEPS]:
        edge = graph["edges"][index]
        shown_edges.add(index)
        ev = edge["evidence"]
        status = (
            "resolved read check; not a column-flow edge"
            if edge["kind"] == "read_check" and ev["state"] == "exact"
            else "unknown read check; not a column-flow edge"
            if edge["kind"] == "read_check"
            else "exact direct compiled read; root attribution not established"
            if ev["state"] == "exact"
            else "fallback candidate read"
            if ev["state"] == "conservative"
            else "unknown read"
        )
        lines.append(
            f"  Observation: {resource(edge['source'])} -> {resource(edge['target'])}; "
            f"{status}; columns {columns(ev['columns'])}; {label(ev['reason_code'])}"
        )
    omitted = max(0, len(associations) - _MAX_EXPLANATIONS)
    lines.append(
        f"Explanation detail omitted: {omitted} associations; "
        f"{len(graph['edges']) - len(shown_edges)} graph edges not displayed. "
        "Full relevant graph and findings: JSON."
    )
    if graph["has_cycles"]:
        lines.append(
            "Candidate dependency graph has cycles; representative routes use visited resources."
        )
    lines.append("External consumer coverage: unknown. Exposures are declared consumers only.")
    lines.append("")
    return lines


def _analysis_header(result: CheckResult) -> str:
    if not result.analysis:
        return ""
    info = result.analysis
    baseline = info.get("baseline") or {}
    revision = baseline.get("revision") or "unknown revision"
    created = baseline.get("created_at") or "unknown snapshot time"
    return (
        f"  dialect: {info['dialect']} ({info.get('dialect_source', 'unknown')}; "
        f"adapter: {info.get('adapter_type') or 'unknown'})\n"
        f"  baseline: {revision}, {created}\n"
    )


def format_text(result: CheckResult, *, color: bool | None = None) -> str:
    """Format result for terminal output.

    Args:
        color: Force color on/off. None = auto-detect from sys.stdout.isatty().
    """
    use_color = color if color is not None else sys.stdout.isatty()

    def _colored(text: str, safety: Safety) -> str:
        if not use_color:
            return text
        c = _SAFETY_COLOR.get(safety, "")
        return f"{c}{_BOLD}{text}{_RESET}"

    review = report_severity(_report_data(result))
    if _has_nothing_to_report(result):
        return (
            "dbt-plan -- no model changes detected"
            + ("\n" + _analysis_header(result).rstrip() if result.analysis else "")
            + "\n\n"
            + "\n".join(_review_sections(result, review)).rstrip()
            + (
                "\n" + "\n".join(_causal_sections(result))
                if result.causal_graph is not None
                else ""
            )
        )

    sorted_preds = sorted(result.predictions, key=lambda p: _SAFETY_ORDER.get(p.safety, 9))
    lines = [f"dbt-plan -- {len(result.predictions)} model(s) changed", ""]

    if result.analysis:
        lines.insert(1, _analysis_header(result))

    lines.extend(_review_sections(result, review))
    for pred in sorted_preds:
        mat_info = pred.materialization
        if pred.on_schema_change:
            mat_info += f", {pred.on_schema_change}"
        label = _colored(pred.safety.value.upper(), pred.safety)
        ack = "  " + result.acknowledgement_label(pred) if result.is_acknowledged(pred) else ""
        lines.append(f"{label}  {pred.model_name} ({mat_info}){ack}")
        for op in pred.operations:
            if op.column:
                lines.append(f"  {op.operation}  {op.column}")
            else:
                lines.append(f"  {op.operation}")
        downstream = result.downstream_map.get(pred.model_name, [])
        if downstream:
            lines.append(_format_downstream_line(downstream))
        # Cascade impacts
        shown, held_back = _impacts_to_show(pred.downstream_impacts, result.max_cascade_lines)
        for impact, display_name in zip(shown, _display_impact_names(shown), strict=True):
            risk_label = _colored(
                impact.risk.upper(), RISK_SAFETY.get(impact.risk, Safety.WARNING)
            )
            waiver = (
                f" [{result.impact_waiver_reason(impact).upper()}]"
                if result.acknowledge_models
                else ""
            )
            lines.append(f"  >> {risk_label}  {display_name}: {impact.reason}{waiver}")
        if held_back:
            lines.append(f"  >> ... and {held_back} more -- use --format json for all of them")
        for exposure in pred.downstream_exposures:
            lines.append(f"  -- EXPOSURE  {_exposure_line(exposure)}")
        lines.append("")

    if result.stale_sources:
        names = ", ".join(result.stale_sources)
        warn = _colored("WARNING", Safety.WARNING) if use_color else "WARNING"
        lines.append(
            f"{warn}: target/ may be out of date -- {names} "
            f"{'is' if len(result.stale_sources) == 1 else 'are'} not verified as current compilation input. "
            f"Recompile, or this report describes code you no longer have."
        )

    if result.baseline_problem:
        warn = _colored("WARNING", Safety.WARNING) if use_color else "WARNING"
        detail = _BASELINE_PROBLEMS.get(result.baseline_problem, result.baseline_problem)
        lines.append(f"{warn}: {detail}")

    if result.parse_failures:
        names = ", ".join(result.parse_failures)
        warn = _colored("WARNING", Safety.WARNING) if use_color else "WARNING"
        lines.append(f"{warn}: Could not extract columns for: {names} -- manual review required")

    if result.skipped_models:
        names = ", ".join(result.skipped_models)
        warn = _colored("WARNING", Safety.WARNING) if use_color else "WARNING"
        lines.append(
            f"{warn}: Skipped {len(result.skipped_models)} model(s) not found in manifest: {names}"
        )

    if result.uncompiled_models:
        names = ", ".join(result.uncompiled_models)
        warn = _colored("WARNING", Safety.WARNING) if use_color else "WARNING"
        lines.append(
            f"{warn}: The compile is incomplete -- {len(result.uncompiled_models)} model(s) in "
            f"the manifest have no compiled SQL: {names}"
        )
        lines.append("         This report covers only what compiled. Fix the compile and rerun.")

    # Summary line (grepable for CI: grep "^dbt-plan:" output)
    lines.extend(_finding_sections(result))
    lines.extend(_ignore_sections(result))
    lines.append(_summary_line(result, review))

    return "\n".join(lines)


def _summary_line(result: CheckResult, review: str) -> str:
    """One-line summary for CI pipeline grep."""
    n = len(result.predictions)
    safe = sum(1 for p in result.predictions if p.safety == Safety.SAFE)
    warn = sum(1 for p in result.predictions if p.safety == Safety.WARNING)
    dest = sum(1 for p in result.predictions if p.safety == Safety.DESTRUCTIVE)
    cascade = sum(len(p.downstream_impacts) for p in result.predictions)
    ack = sum(1 for p in result.predictions if result.is_acknowledged(p))
    line = f"dbt-plan: {n} checked, {safe} safe, {warn} warning, {dest} destructive"
    if ack:
        line += f" ({ack} acknowledged)"
    if cascade:
        line += f", {cascade} cascade risk(s)"
    label = review.upper() if review != "safe" else "NO REPORTED RISKS"
    return line + f"; overall review: {label} (before policy)"


def format_github(result: CheckResult) -> str:
    """Format result as GitHub-flavored markdown."""
    review = report_severity(_report_data(result))
    if _has_nothing_to_report(result):
        return (
            "### dbt-plan -- no model changes detected"
            + ("\n\n" + _analysis_header(result).rstrip() if result.analysis else "")
            + "\n\n"
            + "\n".join(_review_sections(result, review, github=True)).rstrip()
            + (
                "\n\n" + "\n".join(_causal_sections(result, github=True))
                if result.causal_graph is not None
                else ""
            )
        )

    sorted_preds = sorted(result.predictions, key=lambda p: _SAFETY_ORDER.get(p.safety, 9))
    lines = [f"### dbt-plan -- {len(result.predictions)} model(s) changed", ""]

    if result.analysis:
        lines.insert(1, _analysis_header(result))

    lines.extend(_review_sections(result, review, github=True))
    for pred in sorted_preds:
        icon = _SAFETY_ICON.get(pred.safety, "")
        mat_info = pred.materialization
        if pred.on_schema_change:
            mat_info += f", {pred.on_schema_change}"
        ack = (
            " **" + result.acknowledgement_label(pred) + "**"
            if result.is_acknowledged(pred)
            else ""
        )
        lines.append(
            f"{icon} **{pred.safety.value.upper()}** `{pred.model_name}` ({mat_info}){ack}"
        )
        for op in pred.operations:
            if op.column:
                lines.append(f"- `{op.operation}` {op.column}")
            else:
                lines.append(f"- {op.operation}")
        downstream = result.downstream_map.get(pred.model_name, [])
        if downstream:
            lines.append("- " + _format_downstream_line(downstream).lstrip())
        shown, held_back = _impacts_to_show(pred.downstream_impacts, result.max_cascade_lines)
        for impact, display_name in zip(shown, _display_impact_names(shown), strict=True):
            risk_icon = _SAFETY_ICON[RISK_SAFETY.get(impact.risk, Safety.WARNING)]
            waiver = (
                f" [{result.impact_waiver_reason(impact).upper()}]"
                if result.acknowledge_models
                else ""
            )
            lines.append(
                f"- {risk_icon} **{impact.risk.upper()}** `{display_name}`: {impact.reason}"
                f"{waiver}"
            )
        if held_back:
            lines.append(f"- ... and {held_back} more -- use `--format json` for all of them")
        for exposure in pred.downstream_exposures:
            lines.append(f"- **EXPOSURE** {_exposure_line(exposure)}")
        lines.append("")

    if result.stale_sources:
        names = ", ".join(result.stale_sources)
        lines.append(
            f"> **WARNING**: `target/` may be out of date -- {names} "
            f"{'is' if len(result.stale_sources) == 1 else 'are'} not verified as current compilation input. "
            f"Recompile, or this report describes code you no longer have."
        )

    if result.baseline_problem:
        detail = _BASELINE_PROBLEMS.get(result.baseline_problem, result.baseline_problem)
        lines.append(f"> **WARNING**: {detail}")

    if result.parse_failures:
        names = ", ".join(result.parse_failures)
        lines.append(
            f"> **WARNING**: Could not extract columns for: {names} -- manual review required"
        )

    if result.skipped_models:
        names = ", ".join(result.skipped_models)
        lines.append(
            f"> **WARNING**: Skipped {len(result.skipped_models)} model(s)"
            f" not found in manifest: {names}"
        )

    if result.uncompiled_models:
        names = ", ".join(result.uncompiled_models)
        lines.append(
            f"> **WARNING**: The compile is incomplete --"
            f" {len(result.uncompiled_models)} model(s) in the manifest have no compiled SQL:"
            f" {names}. This report covers only what compiled."
        )

    lines.extend(_finding_sections(result, github=True))
    lines.extend(_ignore_sections(result, github=True))
    lines.append(f"\n`{_summary_line(result, review)}`")

    return "\n".join(lines)


def _report_data(result: CheckResult) -> dict:
    """Keep human review and machine consumers on the same report facts."""
    from typing import Any

    models: list[dict[str, Any]] = []
    for pred in result.predictions:
        model: dict[str, Any] = {
            "model_name": pred.model_name,
            "materialization": pred.materialization,
            "on_schema_change": pred.on_schema_change,
            "safety": pred.safety.value,
            "operations": [
                {"operation": op.operation, "column": op.column} for op in pred.operations
            ],
            "columns_added": pred.columns_added,
            "columns_removed": pred.columns_removed,
            "acknowledged": result.is_acknowledged(pred),
            "own_safety": pred.own_verdict.value,
            "own_waived": result.own_waived(pred),
        }
        downstream = result.downstream_map.get(pred.model_name, [])
        if downstream:
            model["downstream"] = downstream
        if pred.downstream_exposures:
            model["downstream_exposures"] = [
                {
                    "name": exp.name,
                    "type": exp.type,
                    "owner": exp.owner(),
                    "url": exp.url,
                }
                for exp in pred.downstream_exposures
            ]
        if pred.downstream_impacts:
            model["downstream_impacts"] = [
                {
                    "model_name": imp.model_name,
                    "risk": imp.risk,
                    "reason": imp.reason,
                    **(
                        {
                            "waived": result.impact_waived(imp),
                            "waiver_reason": result.impact_waiver_reason(imp),
                        }
                        if result.acknowledge_models
                        else {}
                    ),
                }
                for imp in pred.downstream_impacts
            ]
        models.append(model)

    cascade_count = sum(len(p.downstream_impacts) for p in result.predictions)
    summary: dict = {
        "total": len(result.predictions),
        "safe": sum(1 for p in result.predictions if p.safety == Safety.SAFE),
        "warning": sum(1 for p in result.predictions if p.safety == Safety.WARNING),
        "destructive": sum(1 for p in result.predictions if p.safety == Safety.DESTRUCTIVE),
    }
    ack_count = sum(1 for p in result.predictions if result.is_acknowledged(p))
    if ack_count:
        summary["acknowledged"] = ack_count
    if cascade_count:
        summary["cascade_risks"] = cascade_count

    output = {
        "summary": summary,
        "models": models,
        "parse_failures": result.parse_failures,
        "stale_sources": result.stale_sources,
        "skipped_models": result.skipped_models,
        "uncompiled_models": result.uncompiled_models,
        "ignored_models": sorted(set(result.ignored_models)),
        "unmatched_ignore_models": sorted(set(result.unmatched_ignore_models)),
    }
    if result.baseline_problem:
        output["baseline_problem"] = result.baseline_problem
    if result.analysis:
        output["analysis"] = result.analysis
    if result.findings is not None:
        output["findings"] = [fact.to_dict() for fact in result.findings]
    if result.causal_graph is not None:
        output["causal_graph"] = result.causal_graph
    return output


def format_json(result: CheckResult) -> str:
    """Format result as JSON for programmatic consumption."""
    return json.dumps(_report_data(result), indent=2)
