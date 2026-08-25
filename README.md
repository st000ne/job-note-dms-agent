# Job Note → DMS Mapping Agent

A small demo agent that takes a technician's quick, informal job note and maps it
onto the structured fields of a target Dealer Management System (DMS) — flagging
anything it can't confidently map instead of guessing.

Built as a demo for a Revion application.

## The problem this targets

Technicians lose an estimated **30–40% of their day to admin work**, and a big
chunk of that is translation, not typing: turning "did the front brakes, pads
were shot, rotor looked fine so left it" into whatever field naming convention
*this specific dealership's* DMS happens to use. Pinewood, Keyloop, and
Reynolds & Reynolds all describe the exact same job differently:

| Same job | Pinewood | Keyloop | Reynolds & Reynolds |
|---|---|---|---|
| Front pad replacement | `Brake Pad Set - Front` | `FR BRK PAD KIT` | `BRAKE PAD FRT RPLC` |
| Front rotor inspected, OK | `Brake Disc - Front - Inspect Only` | `FR BRK DISC INSP` | `BRAKE ROTOR FRT INSP` |

A tech shouldn't have to memorize three legacy naming schemes to log one job.
But an agent that *silently guesses* is worse than no agent at all — a wrong
line item in a DMS causes billing errors, warranty claim issues, and comeback
liability. So the design goal here isn't "map everything," it's **map
confidently, and say so clearly when you can't.**

## What it does

1. **Mocks 2–3 DMS schemas** (`dms_schemas.py`) — Pinewood, Keyloop, and
   Reynolds & Reynolds — with different naming conventions for the same
   underlying parts/labor operations (front brake pads, front rotor
   inspection vs. replacement, oil service, alignment, cabin filter, etc).
2. **Mocks a technician's job note** (`job_notes.py`) — informal, comma-spliced,
   the way someone actually types between jobs, not a cleaned-up work order.
3. **Runs an extraction + mapping agent** (`agent.py`) that:
   - Parses the note into concrete claims (what was done, what wasn't).
   - Maps each claim to the exact field in the target DMS schema, with a
     one-line rationale.
   - **Never invents a field.** Every mapped entry is checked against the
     target schema's real field list — if the field doesn't exist there
     verbatim, the claim is rejected and routed to review instead of shown
     as mapped.
   - Flags anything vague, slang, or unmappable for human review, with a
     reason a service advisor could act on.
4. **Includes a deliberately ambiguous note** where:
   - *"Rotor felt a little off under braking, might wanna keep an eye on it"*
     — can't tell if this means "inspected, fine" or "needs follow-up," so
     it's flagged rather than forced into either the inspect-only or the
     replace field.
   - *"Also poked at the diff service while it was up on the lift"* — there's
     no differential-service field in any of these mock catalogs at all
     (which differential? what kind of service?), so it's flagged as
     unmappable rather than shoehorned into the nearest-sounding field.

## Two extraction modes

- **LLM mode** (`--mode llm` or `--mode auto` with `ANTHROPIC_API_KEY` set) —
  Claude reads the note and the target schema's field catalog and does the
  actual semantic mapping/ambiguity judgment. This is the "real" version of
  the agent and is what you'd build on for production: better at genuinely
  novel phrasing, slang, and multi-claim sentences than any hand-written
  rule set could be.
- **Rule-based fallback** (`--mode rules`, or automatic if no API key is
  found) — a small deterministic keyword/heuristic matcher, so the script is
  runnable out of the box with **zero setup and no API key**, for anyone
  reviewing this who doesn't want to configure credentials. It's clearly
  labeled as a fallback in its own output — it is not a substitute for the
  LLM path, just a way to demo the pipeline end-to-end without one.

In both modes, the output shape and the "ground everything against the real
schema" guarantee are identical. Swapping modes only changes *how* claims get
extracted, not what's trusted downstream.

## Running it

```bash
# No setup needed — runs the ambiguous note against all 3 DMS systems
# side-by-side, using the offline fallback matcher:
python agent.py --note ambiguous

# The clean note, single DMS target:
python agent.py --note clean --dms keyloop

# With a real Claude key, for actual LLM-based extraction:
export ANTHROPIC_API_KEY=sk-ant-...
pip install -r requirements.txt
python agent.py --note ambiguous --dms reynolds --mode llm

# Compare how the SAME note maps across all three DMS systems at once —
# this is the core value prop, shown directly:
python agent.py --note clean --dms all
```

Flags:
- `--note {clean,ambiguous}` — which mock job note to run
- `--dms {pinewood,keyloop,reynolds,all}` — target system(s)
- `--mode {auto,llm,rules}` — extraction mode (default: `auto`)
- `--json` — also dump the raw structured report as JSON

## Example output (abridged, ambiguous note, rule-based fallback)

```
✅ MAPPED TO DMS (1)
   • "swapped the front pads"
       → FR BRK PAD KIT  [K-2201]
       why: Note states pads were replaced; maps to 'FR BRK PAD KIT'.

🚩 FLAGGED FOR HUMAN REVIEW (2)
   • "rotor felt a little off under braking"
       reason: Cannot tell if this is 'inspect only - OK' or 'needs
       follow-up/replace' — flag for tech confirmation before choosing
       between inspect vs. replace fields.
   • "also poked at the diff service while it was up on the lift"
       reason: No corresponding field exists in this DMS catalog for this
       item (e.g., which differential, which service type) — needs human
       classification before entry.
```

## Design decisions worth calling out

- **Grounding over fluency.** The agent is only allowed to report a
  `(code, field_name)` pair that exists verbatim in the target schema. In LLM
  mode this is enforced by a post-hoc check against the real field catalog,
  not by trusting the model's output — if Claude proposes something not in
  the catalog, it gets demoted to a review item automatically.
- **Three buckets, not two.** Output separates *mapped*, *explicitly not
  done* (kept as context — e.g. "rotor fine, left it" still matters for the
  record even though it's not a billable line), and *flagged for review*.
  Collapsing these into a single "here's my best guess" list is exactly the
  failure mode that erodes technician trust in the tool.
- **Same note, three DMS outputs.** Running `--dms all` on one note is the
  clearest demonstration of the actual value: the technician writes one
  thing, once, and the agent produces the correct field names for whichever
  DMS the dealership runs — instead of the tech having to know it.

## What's out of scope for this demo (and how it'd extend)

This is a from-scratch, single-sitting demo, so a few things are
intentionally simplified and would need real work for production:
- Field catalogs here are small, hand-written samples, not real DMS exports —
  a production version would ingest each dealership's actual schema (via API
  or config) rather than hardcoding it.
- No persistence/write-back to an actual DMS — this only produces a
  structured report, not a submitted work order.
- The rule-based fallback is a convenience for zero-setup demoing, not a
  serious extraction engine — it's intentionally simple and clearly labeled.
- Multi-vehicle/multi-job notes, part numbers/quantities, and labor time
  estimates aren't modeled — a real version would extend the claim schema to
  capture those too.
