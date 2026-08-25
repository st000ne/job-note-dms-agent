#!/usr/bin/env python3
"""
agent.py — Job-note-to-DMS mapping agent

Takes a technician's informal job note and maps its concrete claims onto the
structured fields of a target Dealer Management System (DMS) schema.

Two extraction modes:
  * LLM mode    — uses the Anthropic API (Claude) to read the note and
                   reason about which target-schema field each claim maps
                   to. Used automatically if ANTHROPIC_API_KEY is set.
  * Fallback     — a small deterministic keyword/heuristic matcher that
                   runs with no API key and no internet access, so this
                   script is runnable out of the box. Clearly labeled as
                   a simplified stand-in for the real thing in output.

In both modes, every mapping is *grounded*: the agent only ever reports a
field that literally exists in the target DMS schema (checked by exact
code+name match after the LLM responds, or by construction in fallback
mode). Anything the extractor isn't confident about is routed to a
"needs human review" bucket instead of being force-mapped.

Usage:
    python agent.py                          # clean note -> all 3 DMS systems
    python agent.py --note ambiguous         # note with an unmappable claim
    python agent.py --dms keyloop            # map to a single DMS system
    python agent.py --note ambiguous --dms reynolds
    python agent.py --mode rules             # force the offline fallback
"""

import argparse
import json
import os
import re
import sys
import textwrap
from dataclasses import dataclass, field, asdict
from typing import Optional

from dms_schemas import DMS_SCHEMAS, get_schema
from job_notes import JOB_NOTES


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #

@dataclass
class Claim:
    raw_text: str                      # the part of the note this came from
    status: str                        # "performed" | "not_performed" | "ambiguous"
    dms_code: Optional[str] = None
    dms_field_name: Optional[str] = None
    rationale: str = ""
    review_reason: Optional[str] = None  # set only when status == "ambiguous"
                                          # or when a claim can't be grounded


# --------------------------------------------------------------------------- #
# Mode selection
# --------------------------------------------------------------------------- #

def anthropic_available() -> bool:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return False
    try:
        import anthropic  # noqa: F401
        return True
    except ImportError:
        return False


# --------------------------------------------------------------------------- #
# LLM-backed extraction
# --------------------------------------------------------------------------- #

LLM_SYSTEM_PROMPT = """You are a grounding-strict extraction agent for an automotive \
Dealer Management System (DMS). You will be given (1) a technician's informal, \
unstructured job note and (2) the exact field catalog of a target DMS.

Your job:
1. Break the note into concrete claims: things the technician states were done, \
things explicitly stated as NOT done / not needed, and anything vague, slang, or \
otherwise not clearly one or the other.
2. For each claim that describes work performed or explicitly not performed, try to \
map it to exactly ONE field from the provided DMS field catalog, using the field's \
"code" and "field_name" EXACTLY as given. Never invent a field, never paraphrase a \
field name, never guess a code that isn't in the catalog.
3. If a claim doesn't clearly correspond to any field in the catalog, or the note's \
wording is too vague/ambiguous to confidently pick one field over another, do NOT \
guess. Instead mark it for human review and explain why in one sentence.
4. Be conservative. A wrong structured entry in a DMS is worse than a flagged review \
item — silently guessing wrong causes billing and record-keeping errors.
5. "not_performed" means the technician explicitly states an operation was NOT carried \
out at all (e.g. "didn't do the alignment"). It is different from an inspection that WAS \
carried out and simply found nothing wrong — e.g. "rotor looked fine so left it" means the \
inspection labor DID happen (map it to the catalog's inspect-only field with status \
"performed"); only the replacement was skipped, and there is usually no separate field for \
a skipped replacement, so don't create one.

Respond with ONLY valid JSON (no markdown fences, no commentary) matching this shape:
{
  "claims": [
    {
      "raw_text": "<the substring/paraphrase of the note this claim comes from>",
      "status": "performed" | "not_performed" | "ambiguous",
      "dms_code": "<exact code from catalog, or null if ambiguous/unmatched>",
      "dms_field_name": "<exact field_name from catalog, or null if ambiguous/unmatched>",
      "rationale": "<one sentence: why this maps to that field, or why it doesn't map>",
      "review_reason": "<null unless status is ambiguous or no field matched — then a short reason a human should look at this>"
    }
  ]
}
"""


def build_user_prompt(note_text: str, schema: dict) -> str:
    fields_json = json.dumps(schema["fields"], indent=2)
    return textwrap.dedent(f"""
        TARGET DMS: {schema['display_name']} (naming style: {schema['naming_style']})

        DMS FIELD CATALOG (the ONLY fields you may map to):
        {fields_json}

        TECHNICIAN JOB NOTE:
        \"\"\"{note_text}\"\"\"

        Extract the claims and map them per your instructions. JSON only.
    """).strip()


def call_llm(note_text: str, schema: dict, model: str) -> list[Claim]:
    import anthropic

    client = anthropic.Anthropic()
    response = client.messages.create(
        model=model,
        max_tokens=1500,
        system=LLM_SYSTEM_PROMPT,
        messages=[{"role": "user", "content": build_user_prompt(note_text, schema)}],
    )

    text = "".join(block.text for block in response.content if block.type == "text").strip()
    # Defensive cleanup in case the model wraps in a code fence anyway.
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"Model did not return valid JSON: {e}\nRaw output:\n{text}")

    valid_fields = {(f["code"], f["field_name"]) for f in schema["fields"]}
    claims = []
    for raw in parsed.get("claims", []):
        code = raw.get("dms_code")
        name = raw.get("dms_field_name")
        status = raw.get("status", "ambiguous")
        review_reason = raw.get("review_reason")

        # --- Grounding check: the model does NOT get to invent fields. ---
        if status in ("performed", "not_performed"):
            if (code, name) not in valid_fields:
                status = "ambiguous"
                review_reason = (
                    f"Model proposed field ({code!r}, {name!r}) which is not in the "
                    f"{schema['display_name']} catalog — rejected and routed to human review."
                )
                code, name = None, None

        claims.append(Claim(
            raw_text=raw.get("raw_text", ""),
            status=status,
            dms_code=code,
            dms_field_name=name,
            rationale=raw.get("rationale", ""),
            review_reason=review_reason,
        ))
    return claims


# --------------------------------------------------------------------------- #
# Offline rule-based fallback (no API key / no network required)
# --------------------------------------------------------------------------- #

# Index-aligned with DMS_SCHEMAS[*]["fields"]:
#   0 front pad replace | 1 front rotor inspect-only | 2 front rotor replace
#   3 rear pad replace  | 4 brake fluid flush         | 5 oil/filter service
#   6 4-wheel alignment | 7 cabin air filter replace

UNCERTAIN_WORDS = ["might", "keep an eye", "not sure", "unsure", "maybe",
                    "possibly", "unclear", "felt a little off", "felt off", "seemed off"]
NEGATIVE_WORDS = ["fine", "left it", "left alone", "no need", "not needed",
                   "didn't", "did not", "wasn't needed", "was fine", "ok so", "okay"]
POSITIVE_WORDS = ["shot", "toast", "did ", "swapped", "replaced", "changed",
                   "new ", "installed", "topped off", "did the"]


def _clause_status(clause: str) -> tuple[str, str]:
    """Return (status, matched_word) for a clause of text."""
    for w in UNCERTAIN_WORDS:
        if w in clause:
            return "ambiguous", w
    for w in NEGATIVE_WORDS:
        if w in clause:
            return "not_performed", w
    for w in POSITIVE_WORDS:
        if w in clause:
            return "performed", w
    return "ambiguous", ""


def rule_based_extract(note_text: str, schema: dict) -> list[Claim]:
    fields = schema["fields"]
    text = note_text.lower()
    sentences = [s.strip() for s in re.split(r"[.\n]", text) if s.strip()]
    claims: list[Claim] = []
    handled_spans = set()

    for sentence in sentences:
        clauses = [c.strip() for c in sentence.split(",") if c.strip()]
        sentence_has_rear = "rear" in sentence or re.search(r"\brr\b", sentence)

        # --- brake pads ---
        if "pad" in sentence:
            for clause in clauses:
                if "pad" in clause:
                    status, _ = _clause_status(clause)
                    idx = 3 if sentence_has_rear else 0
                    f = fields[idx]
                    if status == "performed":
                        claims.append(Claim(clause, "performed", f["code"], f["field_name"],
                                             rationale=f"Note states pads were replaced; maps to '{f['field_name']}'."))
                    elif status == "not_performed":
                        claims.append(Claim(clause, "not_performed", None, None,
                                             rationale="Note indicates pad work was not performed.",
                                             review_reason=None))
                    else:
                        claims.append(Claim(clause, "ambiguous", None, None,
                                             rationale="Pad-related clause but wording is not clearly done/not-done.",
                                             review_reason="Ambiguous phrasing around brake pads — confirm with technician before logging."))
                    handled_spans.add(clause)

        # --- rotor / disc ---
        if "rotor" in sentence or "disc" in sentence:
            for clause in clauses:
                if "rotor" in clause or "disc" in clause:
                    status, matched = _clause_status(clause)
                    if status == "ambiguous":
                        claims.append(Claim(clause, "ambiguous", None, None,
                                             rationale="Rotor condition described in uncertain/slang terms, not a clear pass/fail.",
                                             review_reason="Cannot tell if this is 'inspect only - OK' or 'needs follow-up/replace' — flag for tech confirmation before choosing between inspect vs. replace fields."))
                    elif status == "not_performed":
                        # The inspection itself WAS performed (finding: OK, no replacement
                        # needed) — that labor still belongs in the DMS, so this is a
                        # "performed" entry against the inspect-only field, not a skipped item.
                        f = fields[1]  # inspect-only field (this demo catalog only models "front")
                        claims.append(Claim(clause, "performed", f["code"], f["field_name"],
                                             rationale=f"Rotor was inspected and found acceptable (no replacement needed); maps to '{f['field_name']}'."))
                    elif status == "performed":
                        f = fields[2]
                        claims.append(Claim(clause, "performed", f["code"], f["field_name"],
                                             rationale=f"Rotor replacement stated; maps to '{f['field_name']}'."))
                    handled_spans.add(clause)

        # --- oil ---
        if "oil" in sentence:
            for clause in clauses:
                if "oil" in clause:
                    f = fields[5]
                    claims.append(Claim(clause, "performed", f["code"], f["field_name"],
                                         rationale=f"Oil/filter work stated as done; maps to '{f['field_name']}'."))
                    handled_spans.add(clause)

        # --- alignment ---
        if "alignment" in sentence or "align" in sentence:
            for clause in clauses:
                if "align" in clause:
                    f = fields[6]
                    claims.append(Claim(clause, "performed", f["code"], f["field_name"],
                                         rationale=f"Alignment work stated; maps to '{f['field_name']}'."))
                    handled_spans.add(clause)

        # --- cabin filter ---
        if "cabin" in sentence:
            for clause in clauses:
                if "cabin" in clause:
                    f = fields[7]
                    claims.append(Claim(clause, "performed", f["code"], f["field_name"],
                                         rationale=f"Cabin filter work stated; maps to '{f['field_name']}'."))
                    handled_spans.add(clause)

        # --- anything else that sounds like a service mention but wasn't handled ---
        # crude heuristic: clause mentions "service", "diff", "fluid" etc. with no field hit
        for clause in clauses:
            if clause in handled_spans:
                continue
            if re.search(r"\b(diff|differential|service|fluid|noise|belt|hose)\b", clause) and \
               not any(k in clause for k in ["pad", "rotor", "disc", "oil", "align", "cabin"]):
                claims.append(Claim(clause, "ambiguous", None, None,
                                     rationale="Clause references a service action with no unambiguous match in the target field catalog.",
                                     review_reason="No corresponding field exists in this DMS catalog for this item (e.g., which differential, which service type) — needs human classification before entry."))
                handled_spans.add(clause)

    return claims


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #

def build_report(note_label: str, note_text: str, schema_key: str, claims: list[Claim], mode: str) -> dict:
    schema = get_schema(schema_key)
    mapped = [c for c in claims if c.status == "performed" and c.dms_code]
    not_performed = [c for c in claims if c.status == "not_performed"]
    review = [c for c in claims if c.status == "ambiguous" or (c.status == "performed" and not c.dms_code)]

    return {
        "note_label": note_label,
        "note_text": note_text,
        "target_dms": schema["display_name"],
        "extraction_mode": mode,
        "mapped_entries": [asdict(c) for c in mapped],
        "explicitly_not_performed": [asdict(c) for c in not_performed],
        "flagged_for_human_review": [asdict(c) for c in review],
    }


def print_report(report: dict) -> None:
    bar = "=" * 78
    print(bar)
    print(f"NOTE: {report['note_label']}")
    print(f'  "{report["note_text"]}"')
    print(f"TARGET DMS: {report['target_dms']}   |   extraction mode: {report['extraction_mode']}")
    print(bar)

    print(f"\n✅ MAPPED TO DMS ({len(report['mapped_entries'])})")
    if not report["mapped_entries"]:
        print("   (none)")
    for c in report["mapped_entries"]:
        print(f"   • \"{c['raw_text']}\"")
        print(f"       → {c['dms_field_name']}  [{c['dms_code']}]")
        print(f"       why: {c['rationale']}")

    print(f"\n➖ EXPLICITLY NOTED AS NOT DONE ({len(report['explicitly_not_performed'])})")
    print("   (kept as context, not entered as a billable DMS line)")
    if not report["explicitly_not_performed"]:
        print("   (none)")
    for c in report["explicitly_not_performed"]:
        print(f"   • \"{c['raw_text']}\" — {c['rationale']}")

    print(f"\n🚩 FLAGGED FOR HUMAN REVIEW ({len(report['flagged_for_human_review'])})")
    if not report["flagged_for_human_review"]:
        print("   (none)")
    for c in report["flagged_for_human_review"]:
        print(f"   • \"{c['raw_text']}\"")
        print(f"       reason: {c['review_reason']}")
    print()


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def run(note_key: str, dms_key: str, mode: str, model: str) -> list[dict]:
    note = JOB_NOTES[note_key]
    use_llm = (mode == "llm") or (mode == "auto" and anthropic_available())

    targets = list(DMS_SCHEMAS.keys()) if dms_key == "all" else [dms_key]
    reports = []
    for tkey in targets:
        schema = get_schema(tkey)
        if use_llm:
            try:
                claims = call_llm(note["text"], schema, model)
                effective_mode = f"Claude ({model})"
            except Exception as e:
                print(f"[warn] LLM extraction failed ({e}); falling back to rule-based mode.\n",
                      file=sys.stderr)
                claims = rule_based_extract(note["text"], schema)
                effective_mode = "rule-based fallback (LLM call failed)"
        else:
            claims = rule_based_extract(note["text"], schema)
            effective_mode = "rule-based fallback (no ANTHROPIC_API_KEY set)"

        report = build_report(note["label"], note["text"], tkey, claims, effective_mode)
        reports.append(report)
        print_report(report)

    return reports


def main():
    parser = argparse.ArgumentParser(description="Map a technician job note onto a DMS schema.")
    parser.add_argument("--note", choices=list(JOB_NOTES.keys()), default="clean",
                         help="Which mock job note to run (default: clean)")
    parser.add_argument("--dms", choices=list(DMS_SCHEMAS.keys()) + ["all"], default="all",
                         help="Target DMS system, or 'all' to compare across systems (default: all)")
    parser.add_argument("--mode", choices=["auto", "llm", "rules"], default="auto",
                         help="Extraction mode: auto (use Claude if key present, else rules), "
                              "llm (require Claude), rules (force offline fallback)")
    parser.add_argument("--model", default=os.environ.get("CLAUDE_MODEL", "claude-sonnet-5"),
                         help="Anthropic model to use in llm/auto mode")
    parser.add_argument("--json", action="store_true", help="Also print raw JSON report(s)")
    args = parser.parse_args()

    if args.mode == "llm" and not anthropic_available():
        print("ERROR: --mode llm requires ANTHROPIC_API_KEY to be set and the "
              "`anthropic` package installed (pip install anthropic).", file=sys.stderr)
        sys.exit(1)

    reports = run(args.note, args.dms, args.mode, args.model)

    if args.json:
        print("\nRAW JSON:")
        print(json.dumps(reports, indent=2))


if __name__ == "__main__":
    main()
