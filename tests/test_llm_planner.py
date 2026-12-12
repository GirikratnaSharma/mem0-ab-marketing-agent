"""LLM planner: the Mem0 recall output drives the next plan, and bad model output
never reaches the simulation. The model call is stubbed; no network needed."""
import json

import pytest

import agent
import llm_planner
import memory_store
from memory_store import MemoryStore

DIMS = agent.CHANNELS["email"]["dimensions"]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(memory_store, "MIRROR_PATH", tmp_path / "memories.json")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")


@pytest.fixture
def memory_with_history():
    """Two finished email tests: 'question' beat 'urgency', 'exclusive_access' beat 'discount'."""
    m = MemoryStore("llm_test")
    m.client = None
    base = dict(agent.NAIVE_DEFAULTS["email"])
    for dim, winner, loser in (("subject_hook", "question", "urgency"),
                               ("offer", "exclusive_access", "discount")):
        a, b = dict(base), dict(base)
        a[dim], b[dim] = loser, winner
        p = {"A": a, "B": b, "tested_dimension": dim, "reason": "", "planner": "rules"}
        results = {"A": {"open_rate": 0.2, "ctr": 0.02, "conversion_rate": 0.005},
                   "B": {"open_rate": 0.25, "ctr": 0.03, "conversion_rate": 0.008}}
        agent.learn(m, "email", p, results, f"Email test {dim}")
        base[dim] = winner
    return m


def good_plan(a_override=None):
    a = {"subject_hook": "question", "offer": "exclusive_access", "personalization": "none",
         "emoji": "yes", "send_time": "evening"}
    a.update(a_override or {})
    b = dict(a)
    b["personalization"] = "first_name"
    return {"A": a, "B": b, "tested_dimension": "personalization",
            "reason": "Kept question + exclusive_access (both won). Testing first_name.",
            "decisions": [{"dimension": "subject_hook", "choice": "question",
                           "basis": "kept: beat urgency, ctr 3.00% vs 2.00%"}],
            "copy": {"A": "**Subject:** Ready for fall?\n\nMembers get early access.",
                     "B": "**Subject:** {first_name}, ready for fall?\n\nMembers get early access."}}


# ---------------- prompt carries the Mem0 output ----------------
def test_prompt_contains_memory_winners_losers_and_metrics(memory_with_history):
    context = agent.recall(memory_with_history, "email", "fall launch")
    prompt = agent.build_llm_prompt(context, "fall launch", "email", {"brand_name": "Sunrise Cafe"}, 3)
    assert "'question' WON, 'urgency' LOST" in prompt
    assert "'exclusive_access' WON, 'discount' LOST" in prompt
    assert "ctr 3.00% vs 2.00%" in prompt            # raw metric line from the learning
    assert "Current playbook" in prompt and '"subject_hook": "question"' in prompt
    assert "Sunrise Cafe" in prompt
    # untested values are offered as challengers; tested ones are not
    assert "- subject_hook: number, curiosity" in prompt
    assert "- offer: free_shipping, none" in prompt


# ---------------- validation ----------------
def test_validate_accepts_good_plan():
    p = llm_planner.validate_plan(good_plan(), DIMS)
    assert p["tested_dimension"] == "personalization"
    assert p["A"]["offer"] == "exclusive_access" and p["B"]["personalization"] == "first_name"
    assert p["copy"]["A"].startswith("**Subject:**")


@pytest.mark.parametrize("mutate, msg", [
    (lambda r: r["A"].update(offer="buy_one_get_one"), "not in"),
    (lambda r: r["B"].update(emoji="no"), "exactly one dimension"),
    (lambda r: r["B"].update(personalization="none"), "exactly one dimension"),
    (lambda r: r.update(copy={"A": "x", "B": ""}), "copy"),
    (lambda r: r.pop("B"), "variant B missing"),
])
def test_validate_rejects_bad_plans(mutate, msg):
    raw = good_plan()
    mutate(raw)
    with pytest.raises(llm_planner.PlannerError, match=msg):
        llm_planner.validate_plan(raw, DIMS)


def test_tested_dimension_is_corrected_to_actual_diff():
    raw = good_plan()
    raw["tested_dimension"] = "emoji"
    assert llm_planner.validate_plan(raw, DIMS)["tested_dimension"] == "personalization"


# ---------------- plan_with_llm end to end (stubbed model) ----------------
def test_plan_with_llm_uses_model_output(memory_with_history, monkeypatch):
    seen = {}

    def fake_complete(prompt):
        seen["prompt"] = prompt
        return "```json\n" + json.dumps(good_plan()) + "\n```"

    monkeypatch.setattr(llm_planner, "_complete", fake_complete)
    p = agent.plan_with_llm(memory_with_history, "email", True, 3, brief="fall launch",
                            brand={"brand_name": "Sunrise Cafe", "voice": "warm"})
    assert p["planner"] == "llm" and p["model"] == llm_planner.model_name()
    assert p["A"]["subject_hook"] == "question"           # winner from Mem0 kept
    assert p["B"]["personalization"] == "first_name"      # one new idea
    assert p["decisions"] and p["copy"]["B"]
    assert "'question' WON" in seen["prompt"]
    assert agent.copy_for("email", p, "A", "fall launch", "Sunrise Cafe") == p["copy"]["A"]
    # a plan from the LLM feeds the rest of the loop unchanged
    results = {k: agent.simulate("email", p[k], f"s-{k}") for k in "AB"}
    out = agent.learn(memory_with_history, "email", p, results, "Email #3")
    assert out["winner"] in ("A", "B")


def test_plan_with_llm_falls_back_on_bad_output(memory_with_history, monkeypatch):
    monkeypatch.setattr(llm_planner, "_complete", lambda prompt: "sorry, no json here")
    p = agent.plan_with_llm(memory_with_history, "email", True, 3, brief="fall launch")
    assert p["planner"] == "rules" and "no JSON" in p["fallback_reason"]
    assert p["A"]["subject_hook"] == "question"           # rules still rebuild the champion


def test_plan_with_llm_falls_back_on_api_error(memory_with_history, monkeypatch):
    def boom(prompt):
        raise RuntimeError("401 invalid api key")
    monkeypatch.setattr(llm_planner, "_complete", boom)
    p = agent.plan_with_llm(memory_with_history, "email", True, 3)
    assert p["planner"] == "rules" and "401" in p["fallback_reason"]


def test_plan_with_llm_without_key_is_rule_based(memory_with_history, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(llm_planner, "_complete", lambda prompt: pytest.fail("must not call model"))
    p = agent.plan_with_llm(memory_with_history, "email", True, 3)
    assert p["planner"] == "rules" and "no LLM key" in p["fallback_reason"]


def test_provider_prefers_gemini_when_both_keys_set(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    assert llm_planner.provider() == "gemini" and llm_planner.model_name() == "gemini-3.8-flash"
    monkeypatch.setenv("GEMINI_MODEL", "gemini-custom")
    assert llm_planner.model_name() == "gemini-custom"
    monkeypatch.delenv("GEMINI_API_KEY")
    assert llm_planner.provider() == "anthropic" and llm_planner.model_name() == "claude-sonnet-4-5"


def test_memory_off_never_calls_model(memory_with_history, monkeypatch):
    monkeypatch.setattr(llm_planner, "_complete", lambda prompt: pytest.fail("must not call model"))
    p = agent.plan_with_llm(memory_with_history, "email", False, 3)
    assert p["planner"] == "rules" and p["A"] == agent.NAIVE_DEFAULTS["email"]


def test_copy_for_falls_back_to_template():
    m = MemoryStore("x")
    m.client = None
    p = agent.plan(m, "instagram", False, 1)
    text = agent.copy_for("instagram", p, "A", "new drop", "Shop")
    assert text == agent.render_copy("instagram", p["A"], "new drop", "Shop")
