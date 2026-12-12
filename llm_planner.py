"""LLM campaign planner: turns what Mem0 remembers into the next campaign.

Input is the recall() output (brand facts, past A/B learnings with their
metrics, current playbook). The model reads which values won and lost on each
dimension, keeps the winners, drops the losers, picks ONE new idea to test,
and writes the actual copy for both variants.

Output is a plan dict shaped exactly like agent.plan() returns, plus the
model's reasoning, per-dimension decisions and the copy it wrote. Anything
the model returns is validated against the channel's allowed values; on any
failure the caller falls back to the rule-based planner.

Providers (first one with a key wins):
  GEMINI_API_KEY     -> Google Gemini, model GEMINI_MODEL (default gemini-3.8-flash)
  ANTHROPIC_API_KEY  -> Anthropic Claude, model ANTHROPIC_MODEL (default claude-sonnet-4-5)
"""
import json
import os
import re

DEFAULTS = {"gemini": "gemini-3.8-flash", "anthropic": "claude-sonnet-4-5"}
KEY_VARS = {"gemini": "GEMINI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}
MODEL_VARS = {"gemini": "GEMINI_MODEL", "anthropic": "ANTHROPIC_MODEL"}

SYSTEM = (
    "You are the planning brain of an A/B-testing marketing agent for small businesses. "
    "You decide the next campaign strictly from the evidence in memory: keep what won, "
    "drop what lost, and test exactly one new idea at a time. You write on-brand copy. "
    "You answer with a single JSON object and nothing else."
)


class PlannerError(Exception):
    """The LLM step could not produce a valid plan; caller should fall back."""


def provider() -> str | None:
    """Which LLM provider has a key configured, or None."""
    for name in ("gemini", "anthropic"):
        if os.getenv(KEY_VARS[name], "").strip():
            return name
    return None


def available() -> bool:
    return provider() is not None


def model_name() -> str:
    p = provider() or "gemini"
    return os.getenv(MODEL_VARS[p], "").strip() or DEFAULTS[p]


# ---------------- prompt ----------------
def memory_digest(context: dict, primary_metric: str) -> str:
    """The Mem0 recall output as text the model can reason over."""
    lines = ["Brand facts (from Mem0):"]
    brand = context.get("brand") or []
    lines += [f"- {m['memory']}" for m in brand] or ["- (none yet)"]

    lines += ["", f"Past A/B results on this channel (from Mem0, most relevant first; "
                  f"primary metric = {primary_metric}):"]
    learnings = context.get("learnings") or []
    for m in learnings:
        md = m.get("metadata") or {}
        if md.get("dimension"):
            lift = md.get("lift")
            lift_txt = f", lift +{lift:.0%}" if isinstance(lift, (int, float)) else ""
            lines.append(f"- {md['dimension']}: '{md.get('winner')}' WON, '{md.get('loser')}' LOST"
                         f"{lift_txt} in '{md.get('campaign', '')}'. Recorded: {m['memory']}")
        else:
            lines.append(f"- {m['memory']}")
    if not learnings:
        lines.append("- (none yet: this is the first test on this channel)")

    playbook = context.get("playbook")
    if playbook:
        cfg = (playbook.get("metadata") or {}).get("config")
        lines += ["", "Current playbook (best-known config after the last test): "
                      + (json.dumps(cfg) if cfg else playbook["memory"])]
    return "\n".join(lines)


def build_prompt(context: dict, channel: str, brief: str, brand: dict | None,
                 round_no: int, dimensions: dict[str, list[str]], primary_metric: str) -> str:
    brand = brand or {}
    tested = {}
    for m in context.get("learnings") or []:
        md = m.get("metadata") or {}
        if md.get("dimension"):
            tested.setdefault(md["dimension"], set()).update(
                v for v in (md.get("winner"), md.get("loser")) if v)
    untested = {d: [v for v in vals if v not in tested.get(d, set())] for d, vals in dimensions.items()}

    brand_lines = [f"- {k.replace('_', ' ')}: {v}" for k, v in brand.items()
                   if isinstance(v, str) and v.strip()
                   and k in ("brand_name", "voice", "constraints", "biz_type", "audience", "goals")]

    schema = {
        "A": {d: "<value>" for d in dimensions},
        "B": {d: "<value>" for d in dimensions},
        "tested_dimension": "<the one dimension where A and B differ>",
        "reason": "<2-4 sentences: what you kept because it won, what you dropped because it lost, "
                  "what you are testing now and why>",
        "decisions": [{"dimension": "<dimension>", "choice": "<value used in A>",
                       "basis": "<'kept: ...' citing the memory and its metric | 'default: untested' | "
                                "'changed: ...'>"}],
        "copy": {"A": "<full campaign copy for Variant A, markdown>",
                 "B": "<full campaign copy for Variant B, markdown>"},
    }

    copy_rules = {
        "email": "Email copy = a **Subject:** line, then 2-3 short body lines, then the CTA. "
                 "Reflect the config: subject_hook style, offer, {first_name} token only if "
                 "personalization=first_name, emoji only if emoji=yes, and mention the send_time.",
        "instagram": "Instagram copy = a [format] tag, a caption (2-4 lines) using the hook style, "
                     "the CTA, then hashtags: 1-2 if hashtags=few, 6-8 if hashtags=many, "
                     "and the post_time.",
    }.get(channel, "Write complete, on-brand copy that reflects every value in the config.")

    return "\n".join([
        f"Channel: {channel}",
        f"Campaign round on this channel: {round_no}",
        f"Campaign brief: {brief or '(none given)'}",
        "",
        "Business profile:",
        *(brand_lines or ["- (none on file)"]),
        "",
        memory_digest(context, primary_metric),
        "",
        "Dimensions and allowed values (use ONLY these exact strings):",
        *(f"- {d}: {', '.join(vals)}" for d, vals in dimensions.items()),
        "",
        "Values not yet tested on each dimension:",
        *(f"- {d}: {', '.join(vals) if vals else '(all tested)'}" for d, vals in untested.items()),
        "",
        "Rules:",
        "1. Variant A (champion): for every dimension with a recorded WON value, use that winner. "
        "If results conflict, trust the most recent campaign. Dimensions with no result keep a "
        "sensible default. Never reuse a value that LOST on its dimension.",
        "2. Variant B (challenger): identical to A except exactly ONE dimension, changed to a value "
        "that has not been tested yet on that dimension (if everything is tested, pick the "
        "alternative you think is most likely to beat the winner). Do not re-test a loser.",
        "3. Explain every decision in `decisions` with the specific memory and metric it rests on.",
        f"4. {copy_rules}",
        "5. Respect the brand voice and constraints in the business profile and brand facts.",
        "",
        "Return ONLY this JSON object (no prose, no code fences):",
        json.dumps(schema, indent=2),
    ])


# ---------------- model call ----------------
def _complete(prompt: str) -> str:
    """One model call via the configured provider. Kept separate so tests can stub it."""
    if provider() == "gemini":
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=os.environ["GEMINI_API_KEY"].strip())
        resp = client.models.generate_content(
            model=model_name(), contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM, temperature=0.4, max_output_tokens=4000,
                response_mime_type="application/json"),
        )
        return resp.text or ""

    from anthropic import Anthropic

    client = Anthropic()  # reads ANTHROPIC_API_KEY
    msg = client.messages.create(
        model=model_name(), max_tokens=1800, temperature=0.4, system=SYSTEM,
        messages=[{"role": "user", "content": prompt}],
    )
    return "".join(getattr(block, "text", "") for block in msg.content)


def _parse_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise PlannerError("model response contained no JSON object")
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError as e:
        raise PlannerError(f"model returned invalid JSON: {e}") from e


def validate_plan(raw: dict, dimensions: dict[str, list[str]]) -> dict:
    """Check the model's plan against the channel config. Returns a clean plan dict."""
    if not isinstance(raw, dict):
        raise PlannerError("plan is not an object")
    variants = {}
    for key in ("A", "B"):
        cfg = raw.get(key)
        if not isinstance(cfg, dict):
            raise PlannerError(f"variant {key} missing")
        clean = {}
        for d, vals in dimensions.items():
            v = str(cfg.get(d, "")).strip()
            if v not in vals:
                raise PlannerError(f"variant {key}: {d}={v!r} not in {vals}")
            clean[d] = v
        variants[key] = clean
    diff = [d for d in dimensions if variants["A"][d] != variants["B"][d]]
    if len(diff) != 1:
        raise PlannerError(f"A and B must differ in exactly one dimension, differ in {diff}")
    tested_dimension = str(raw.get("tested_dimension", diff[0])).strip()
    if tested_dimension != diff[0]:
        tested_dimension = diff[0]

    copy = raw.get("copy") or {}
    copy_a, copy_b = str(copy.get("A", "")).strip(), str(copy.get("B", "")).strip()
    if not copy_a or not copy_b:
        raise PlannerError("copy for both variants is required")

    decisions = []
    for d in raw.get("decisions") or []:
        if isinstance(d, dict) and d.get("dimension") in dimensions:
            decisions.append({"dimension": str(d["dimension"]), "choice": str(d.get("choice", "")),
                              "basis": str(d.get("basis", ""))})

    return {
        "A": variants["A"], "B": variants["B"], "tested_dimension": tested_dimension,
        "reason": str(raw.get("reason", "")).strip() or "(no reasoning returned)",
        "decisions": decisions, "copy": {"A": copy_a, "B": copy_b},
    }


def propose(context: dict, channel: str, brief: str, brand: dict | None, round_no: int,
            dimensions: dict[str, list[str]], primary_metric: str) -> dict:
    """Ask the model for the next plan. Raises PlannerError on any problem."""
    if not available():
        raise PlannerError("no LLM key set (GEMINI_API_KEY or ANTHROPIC_API_KEY)")
    prompt = build_prompt(context, channel, brief, brand, round_no, dimensions, primary_metric)
    try:
        text = _complete(prompt)
    except Exception as e:  # network, auth, model name, etc.
        raise PlannerError(f"LLM call failed: {e}") from e
    plan_ = validate_plan(_parse_json(text), dimensions)
    plan_["planner"] = "llm"
    plan_["model"] = model_name()
    return plan_
