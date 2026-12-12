# Mem0 A/B Marketing Agent

Buildathon project (The Gen Academy × Mem0 × SVAI, SF Tech Week, Oct 5 2026). Theme: **Agents for small businesses**.

A marketing agent that runs A/B tests on campaigns and **remembers what worked** using Mem0, so every new campaign starts from past learnings.

## Planned flow
1. **Onboarding:** brand info + business info → stored in Mem0
2. **Campaign:** agent generates Variant A / Variant B → run test
3. **Simulation:** simulated audience scores variants → metrics + learnings stored in Mem0
4. **Dashboard:** campaigns 1..N with performance
5. **New campaign:** agent uses remembered learnings to do better next time

## Team
- [@GirikratnaSharma](https://github.com/GirikratnaSharma)
- [@deepupai](https://github.com/deepupai)
- [@sakshamrai101](https://github.com/sakshamrai101)
- [@Ruta-U](https://github.com/Ruta-U)

## Run it
```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env   # add MEM0_API_KEY
.venv/bin/streamlit run app.py
```

## Code map
- `app.py`: Streamlit UI (Dashboard, New campaign, Onboarding, Memory)
- `agent.py`: agent loop `recall -> plan_with_llm -> simulate -> learn`. `plan_with_llm()` hands the recalled Mem0 output to the LLM; the rule-based `plan()`/`render_copy()` are the fallback (and what the offline benchmark/tests use).
- `llm_planner.py`: the LLM step. Builds a prompt from the Mem0 recall (brand facts, each past A/B result with its winner/loser/lift, current playbook), asks Claude for Variant A (keep winners, drop losers), Variant B (one new idea), per-dimension reasoning and the copy. Output is validated against the channel's allowed values; any failure falls back to `plan()`. Needs `GEMINI_API_KEY` (model via `GEMINI_MODEL`, default `gemini-3.8-flash`) or `ANTHROPIC_API_KEY` (`ANTHROPIC_MODEL`).
- `memory_store.py`: dashboard memory adapter (Mem0 + local JSON mirror/fallback). **TODO:** route its Mem0 calls through `memory.py` `remember()`/`recall()` so the dashboard also uses the shared agent shelf.

## How Mem0 is used
- **Onboarding** writes brand info and business info to Mem0 (`kind=brand`).
- **Before each campaign** the agent searches Mem0 for brand facts + past A/B learnings for that channel.
- **The LLM plans from that memory:** it keeps every value that won, drops the ones that lost, changes exactly one dimension to an untested idea, explains each decision with the memory it rests on, and writes the copy for both variants. Metrics from the campaign history drive the tweaks; the model does not invent what worked.
- **After each test** the learning (`'question' hook beat 'urgency', +23% CTR`) and the updated playbook are written back to Mem0, so the next campaign starts from what worked.
- **Memory ON vs OFF benchmark** on the dashboard shows the compounding effect.

## Memory (Mem0)
`memory.py` is the only file that talks to Mem0. Use `remember(business_id, exchange)` to store and `recall(business_id, query)` to read.

- `user_id` = one business (brand profile, what worked for them). Private to that business.
- `agent_id` = the marketing agent (general lessons). Shared across every business.

Setup:
```bash
pip install -r requirements.txt
cp .env.example .env          # add your MEM0_API_KEY
python setup_mem0.py          # once per Mem0 project: sets the extraction rules
python demo_memory.py         # business #2 recalls what business #1 learned
```
Keep raw metrics for the dashboard in the app's own store. Mem0 holds facts and lessons, not numbers.

Tests: `pytest` runs the Mem0 + simulated-data tests (`tests/test_mem0_simulated.py`). Live Mem0 tests run only when `MEM0_API_KEY` is set; `pytest -m "not live"` runs offline only.
