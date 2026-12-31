"""Report writing for eval runs: strict JSON plus a readable markdown.

JSON is written with ``allow_nan=False`` — a NaN metric would raise at
write time instead of poisoning the artifact. Numeric metrics may be
``None`` ("n/a") when there is no data; the markdown renders that
honestly.
"""

import json
from pathlib import Path
from typing import Any


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def write_report(output_dir: Path, report: dict[str, Any]) -> None:
    """Write ``report.json`` (strict) and ``report.md``."""
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False),
        encoding="utf-8",
    )
    (output_dir / "report.md").write_text(_render_markdown(report), encoding="utf-8")


def _render_markdown(report: dict[str, Any]) -> str:
    lines: list[str] = []
    meta = report["meta"]
    lines.append(f"# Eval report — {meta['mode']}")
    lines.append("")
    lines.append(
        f"- fixtures: {meta['fixture_versions']}, prompts: {meta['prompt_versions']}"
    )
    lines.append(f"- seed: {meta['seed']}, git: `{meta['git_commit']}`")
    lines.append(f"- generated: {meta['generated_at']}")
    lines.append("")
    deterministic = report.get("deterministic")
    if deterministic:
        lines.append("## Deterministic checks (Stage 6.8.2)")
        lines.append("")
        lines.append(
            f"- deterministic_pass_rate: {deterministic.get('deterministic_pass_rate')}"
        )
        lines.append(
            f"- target_expression_usage: {deterministic.get('target_expression_usage')}"
        )
        lines.append(f"- pii_echo_rate: {deterministic.get('pii_echo_rate')}")
        lines.append(f"- guard_reject_rate: {deterministic.get('guard_reject_rate')}")
        for category, bucket in sorted(
            (deterministic.get("by_category") or {}).items()
        ):
            passed = bucket["passed"]
            total = bucket["scenarios"]
            lines.append(f"- category {category}: {passed}/{total} passed")
        lines.append("")

    for section in report["models"]:
        lines.append(f"## Model: {section['model']}")
        lines.append("")
        lines.append("| metric | chat | quiz |")
        lines.append("|---|---|---|")
        lines.append(
            f"| scenarios | {section['chat']['scenarios']} "
            f"| {section['quiz']['scenarios']} |"
        )
        lines.append(
            f"| valid_response_rate | {_fmt(section['chat']['valid_response_rate'])} "
            f"| {_fmt(section['quiz']['valid_response_rate'])} |"
        )
        lines.append(
            f"| answer_relevance ({section['relevance_method']}) "
            f"| {_fmt(section['chat']['answer_relevance'])} "
            f"| {_fmt(section['quiz']['error_type_match_rate'])} |"
        )
        lines.append(
            f"| p50 latency ms | {_fmt(section['chat']['p50_ms'])} "
            f"| {_fmt(section['quiz']['p50_ms'])} |"
        )
        lines.append(
            f"| p95 latency ms | {_fmt(section['chat']['p95_ms'])} "
            f"| {_fmt(section['quiz']['p95_ms'])} |"
        )
        lines.append(
            f"| cost per message USD | {_fmt(section['chat']['cost_per_message_usd'])} "
            f"| — |"
        )
        lines.append("")

    tts = report["tts"]
    lines.append("## TTS")
    lines.append("")
    lines.append(f"- scenarios: {tts['scenarios']}")
    lines.append(f"- cache key pin pass rate: {_fmt(tts['cache_key_pin_pass_rate'])}")
    lines.append(f"- second-call cache hit rate: {_fmt(tts['cache_hit_rate'])}")
    lines.append(
        f"- voice from language profile pass rate: "
        f"{_fmt(tts['voice_config_pass_rate'])}"
    )
    lines.append("")

    scheduling = report["scheduling"]
    lines.append("## Scheduling")
    lines.append("")
    lines.append(
        f"- recall of due reviews (delivered/scheduled): "
        f"{_fmt(scheduling['recall_of_due'])} "
        f"({scheduling['delivered']}/{scheduling['scheduled']}, session batch cap "
        f"{scheduling['batch_cap']})"
    )
    lines.append(
        f"- delayed recall (≥{scheduling['horizon_days']}d): "
        f"{_fmt(scheduling['delayed_recall'])} "
        f"(attempts considered: {scheduling['delayed_recall_attempts']})"
    )
    lines.append("")

    telemetry = report["telemetry"]
    lines.append("## Telemetry latency (llm_calls / tts_calls)")
    lines.append("")
    lines.append(
        f"- llm p50/p95: {_fmt(telemetry['llm_calls_p50_ms'])} / "
        f"{_fmt(telemetry['llm_calls_p95_ms'])} ms"
    )
    lines.append(
        f"- tts p50/p95: {_fmt(telemetry['tts_calls_p50_ms'])} / "
        f"{_fmt(telemetry['tts_calls_p95_ms'])} ms"
    )
    lines.append("")

    lines.append("## Honesty notes")
    lines.append("")
    for note in report["honesty_notes"]:
        lines.append(f"- {note}")
    lines.append("")
    return "\n".join(lines)
