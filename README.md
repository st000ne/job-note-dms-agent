# Job Note → DMS Mapping Agent

Hi, I wanted to show, concretely, how I'd approach the fact that: technicians losing **30–40% of their day to admin work**,
a lot of which isn't really "admin," it's *translation* — turning what a
tech actually did into whatever field naming convention the dealership's
legacy DMS happens to use. Pinewood, Keyloop, and Reynolds & Reynolds all
describe the exact same job differently:

| Same job | Pinewood | Keyloop | Reynolds & Reynolds |
|---|---|---|---|
| Front pad replacement | `Brake Pad Set - Front` | `FR BRK PAD KIT` | `BRAKE PAD FRT RPLC` |
| Front rotor inspected, OK | `Brake Disc - Front - Inspect Only` | `FR BRK DISC INSP` | `BRAKE ROTOR FRT INSP` |

A tech shouldn't have to memorize three legacy naming schemes to log one
job. So I built a small agent that takes an informal job note and maps it
onto a target DMS's structured fields — and, just as importantly, tells you
when it *can't* map something confidently, instead of guessing.

That second part was the thing I most wanted to demonstrate. An agent that
silently guesses is worse than no agent at all in this domain — a wrong line
item in a DMS causes billing errors, warranty claim issues, and comeback
liability. So the design goal wasn't "map everything," it was **map
confidently, and say so clearly when you can't.**

## What I built

1. **Three mock DMS schemas** (`dms_schemas.py`) — Pinewood, Keyloop, and
   Reynolds & Reynolds — with different naming conventions for the same
   underlying parts/labor operations (front brake pads, front rotor
   inspection vs. replacement, oil service, alignment, cabin filter, etc).
2. **A mock technician job note** (`job_notes.py`) — informal, comma-spliced,
   written the way someone actually types between jobs, not a cleaned-up
   work order. I included two: a clean one and a deliberately ambiguous one.
3. **An extraction + mapping agent** (`agent.py`) that:
   - Parses the note into concrete claims — what was done, what wasn't.
   - Maps each claim to the exact field in the target DMS schema, with a
     one-line rationale.
   - **Never invents a field.** Every mapped entry is checked against the
     target schema's real field list after the model responds — if the
     field doesn't exist there verbatim, I reject it and route it to
     review instead of showing it as mapped. I didn't want to just trust
     that the model would behave; I wanted a guarantee.
   - Flags anything vague, slang, or unmappable for human review, with a
     reason a service advisor could actually act on.
4. **A deliberately ambiguous note**, so the flagging behavior isn't just
   theoretical. It contains:
   - *"Rotor felt a little off under braking, might wanna keep an eye on
     it"* — I can't tell if this means "inspected, fine" or "needs
     follow-up," so I wanted the agent to flag it rather than force it into
     either the inspect-only or the replace field.
   - *"Also poked at the diff service while it was up on the lift"* — there's
     no differential-service field in any of these mock catalogs at all
     (which differential? what kind of service?), so I wanted to see the
     agent flag it as unmappable rather than shoehorn it into the
     nearest-sounding field.

## How the extraction actually works

Claude reads the note and the target schema's field catalog directly and
does the semantic mapping and ambiguity judgment itself — I didn't write a
keyword matcher underneath it. What I think actually makes this trustworthy
isn't the model's judgment alone, though — it's the check I run on every
response: the model's proposed `(code, field_name)` pair gets verified
against the real schema after the call, and if it doesn't match exactly, I
demote that claim to "flagged for review" regardless of what the model
intended. I didn't want the model to just be fluent — I wanted it to be
right, or overruled.

I'm using `claude-haiku-4-5-20251001` by default. This is a structured
extraction/classification task against a small fixed schema, not something
that needs a large model's reasoning depth — so I picked the cheaper model
on purpose rather than defaulting to the biggest one available.

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env
# then edit .env and paste in your ANTHROPIC_API_KEY
```

`agent.py` loads `.env` automatically via `python-dotenv`. You'll need a
real Anthropic API key to run this — I didn't build an offline mode, since
the point of the demo is showing the actual model doing the extraction, not
a stand-in for it.

## Running it

```bash
# Ambiguous note against all 3 DMS systems side-by-side:
python agent.py --note ambiguous

# The clean note, single DMS target:
python agent.py --note clean --dms keyloop

python agent.py --note ambiguous --dms reynolds

# The same note against all three DMS systems at once — this is the
# clearest way to see the actual value prop in one run:
python agent.py --note clean --dms all

# Everything — both notes, all three systems, one run:
python agent.py --note all --dms all
```

Flags:
- `--note {clean,ambiguous,all}` — which mock job note(s) to run
- `--dms {pinewood,keyloop,reynolds,all}` — target system(s)
- `--model` — override the default model (`claude-haiku-4-5-20251001`)
- `--json` — also dump the raw structured report as JSON

Heads up: `--note` and `--dms` both default such that a bare `python
agent.py` only shows the **clean** note against **all three** DMS systems —
it won't touch the ambiguous note unless you ask for it (`--note ambiguous`
or `--note all`). I'd recommend `--note all --dms all` if you just want to
see everything in one go.

## What an actual run looks like

This is real output from the ambiguous note against Pinewood, unedited:

```
NOTE: Ambiguous note (deliberately contains unmappable/slang claims)
  "Swapped the front pads, they were toast. Rotor felt a little off under
  braking, might wanna keep an eye on it. Also poked at the diff service
  while it was up on the lift."
TARGET DMS: Pinewood DMS   |   model: claude-haiku-4-5-20251001

✅ MAPPED TO DMS (1)
   • "Swapped the front pads, they were toast."
       → Brake Pad Set - Front  [BRK-PAD-F-REP]
       why: Technician explicitly states front brake pads were replaced
       ('swapped the front pads').

🚩 FLAGGED FOR HUMAN REVIEW (2)
   • "Rotor felt a little off under braking, might wanna keep an eye on it."
       reason: Clarify whether this was a formal rotor inspection or just
       casual observation during pad work; if formal, map to
       BRK-DISC-F-INSP with status performed.
   • "Also poked at the diff service while it was up on the lift."
       reason: Differential service is not in the DMS catalog; clarify
       what 'poked at the diff service' means and whether it requires a
       custom or unmapped field.
```

That's exactly the behavior I was aiming for: one confident, correctly
grounded mapping, and two items where the note genuinely doesn't say enough
— flagged with a reason a service advisor could act on, instead of a
plausible-sounding guess.

## Decisions I made on purpose, worth calling out

- **Grounding over fluency.** The agent is only allowed to report a
  `(code, field_name)` pair that exists verbatim in the target schema,
  checked after every model call — not trusted from the model's output
  directly. If Claude proposes something not in the catalog, it gets
  demoted to a review item automatically, no exceptions.
- **Three buckets, not two.** I split output into *mapped*, *explicitly not
  done* (kept as context — e.g. "rotor fine, left it" still matters for the
  record even though it's not a billable line), and *flagged for review*.
  Collapsing these into a single "here's my best guess" list felt like
  exactly the failure mode that would erode a technician's trust in a tool
  like this.
- **Same note, three DMS outputs.** Running `--dms all` on one note is the
  clearest way I could think of to show the actual value: the technician
  writes one thing, once, and the agent produces the correct field names
  for whichever DMS the dealership runs — instead of the tech having to
  know it.
- **Cheapest model that does the job.** I defaulted to Haiku rather than a
  larger model, since this is a bounded classification task, not open-ended
  reasoning. If I were shipping this for real, I'd want that kind of
  cost-awareness baked in from the start, not bolted on later.

## What I left out of scope (and how I'd extend it)

This was a from-scratch, single-sitting build, so a few things are
intentionally simplified:
- The field catalogs here are small, hand-written samples, not real DMS
  exports — a production version would need to ingest each dealership's
  actual schema (via API or config) rather than hardcoding it.
- No persistence or write-back to an actual DMS — this only produces a
  structured report, not a submitted work order.
- Multi-vehicle/multi-job notes, part numbers/quantities, and labor time
  estimates aren't modeled — I'd extend the claim schema to capture those
  next.

Happy to walk through any of this live, or extend it further if useful.
