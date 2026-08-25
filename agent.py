#!/usr/bin/env python3
"""
agent.py — Job-note-to-DMS mapping agent

Takes a technician's informal job note and maps its concrete claims onto the
structured fields of a target Dealer Management System (DMS) schema, using
Claude to do the extraction and mapping.

Every mapping is *grounded*: the agent only ever reports a field that
literally exists in the target DMS schema. The model's proposed (code,
field_name) pair is checked against the real schema after every call — if it
doesn't match exactly, the claim is rejected and routed to human review
instead of being shown as mapped. Anything the model isn't confident about
(vague phrasing, slang, no corresponding field) is also routed to review
rather than force-mapped.

Requires an Anthropic API key. Set it either as a real environment variable
or in a local .env file (see .env.example) — this script loads .env
automatically via python-dotenv.

Usage:
    python agent.py                          # clean note -> all 3 DMS systems
    python agent.py --note ambiguous         # note with an unmappable claim
    python agent.py --note all               # both notes -> all 3 DMS systems
    python agent.py --dms keyloop            # map to a single DMS system
    python agent.py --note ambiguous --dms reynolds
    python agent.py --json                   # also dump raw JSON report(s)

Uses claude-haiku-4-5-20251001 by default (override with --model or the
CLAUDE_MODEL env var) — this is a structured extraction/classification task,
not one that needs a larger model's reasoning depth.
"""

import argparse
import json
import os
import re
import sys
import textwrap
from dataclasses import dataclass, asdict
from typing import Optional

from dotenv import load_dotenv

from dms_schemas import DMS_SCHEMAS, get_schema
from job_notes import JOB_NOTES

load_dotenv()  # pulls ANTHROPIC_API_KEY from a local .env file, if present


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #

@dataclass
class Claim:
    raw_text: str                        # the part of the note this came from
    status: str                          # "performed" | "not_performed" | "ambiguous"
    dms_code: Optional[str] = None
    dms_field_name: Optional[str] = None
    rationale: str = ""
    review_reason: Optional[str] = None  # set only when status == "ambiguous"
                                          # or when a claim can't be grounded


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
# Reporting
# --------------------------------------------------------------------------- #

def build_report(note_label: str, note_text: str, schema_key: str, claims: list[Claim], model: str) -> dict:
    schema = get_schema(schema_key)
    mapped = [c for c in claims if c.status == "performed" and c.dms_code]
    not_performed = [c for c in claims if c.status == "not_performed"]
    review = [c for c in claims if c.status == "ambiguous" or (c.status == "performed" and not c.dms_code)]

    return {
        "note_label": note_label,
        "note_text": note_text,
        "target_dms": schema["display_name"],
        "model": model,
        "mapped_entries": [asdict(c) for c in mapped],
        "explicitly_not_performed": [asdict(c) for c in not_performed],
        "flagged_for_human_review": [asdict(c) for c in review],
    }


def print_report(report: dict) -> None:
    bar = "=" * 78
    print(bar)
    print(f"NOTE: {report['note_label']}")
    print(f'  "{report["note_text"]}"')
    print(f"TARGET DMS: {report['target_dms']}   |   model: {report['model']}")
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

def run(note_key: str, dms_key: str, model: str) -> list[dict]:
    note_keys = list(JOB_NOTES.keys()) if note_key == "all" else [note_key]
    targets = list(DMS_SCHEMAS.keys()) if dms_key == "all" else [dms_key]

    reports = []
    for nkey in note_keys:
        note = JOB_NOTES[nkey]
        for tkey in targets:
            schema = get_schema(tkey)
            claims = call_llm(note["text"], schema, model)
            report = build_report(note["label"], note["text"], tkey, claims, model)
            reports.append(report)
            print_report(report)

    return reports


def main():
    parser = argparse.ArgumentParser(description="Map a technician job note onto a DMS schema.")
    parser.add_argument("--note", choices=list(JOB_NOTES.keys()) + ["all"], default="clean",
                         help="Which mock job note to run, or 'all' to run every note (default: clean)")
    parser.add_argument("--dms", choices=list(DMS_SCHEMAS.keys()) + ["all"], default="all",
                         help="Target DMS system, or 'all' to compare across systems (default: all)")
    parser.add_argument("--model", default=os.environ.get("CLAUDE_MODEL", "claude-haiku-4-5-20251001"),
                         help="Anthropic model to use (default: claude-haiku-4-5-20251001 — cheap and "
                              "plenty for structured extraction; bump to a larger model if you see "
                              "mapping quality issues)")
    parser.add_argument("--json", action="store_true", help="Also print raw JSON report(s)")
    args = parser.parse_args()

    if not os.environ.get("ANTHROPIC_API_KEY"):
        print(
            "ERROR: ANTHROPIC_API_KEY is not set.\n"
            "Set it as an environment variable, or create a .env file in this\n"
            "directory (see .env.example) with:\n\n"
            "    ANTHROPIC_API_KEY=sk-ant-...\n",
            file=sys.stderr,
        )
        sys.exit(1)

    try:
        reports = run(args.note, args.dms, args.model)
    except Exception as e:
        print(f"ERROR: extraction failed — {e}", file=sys.stderr)
        sys.exit(1)

    if args.json:
        print("\nRAW JSON:")
        print(json.dumps(reports, indent=2))


if __name__ == "__main__":
    main()
