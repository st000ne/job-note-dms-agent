"""
dms_schemas.py

Mock structured field catalogs for three legacy Dealer Management Systems.
Each system names the SAME underlying parts/labor operations differently.
This is the core problem Revion solves: a technician shouldn't have to know
three different naming conventions for "front brake pads."

IMPORTANT: the `fields` list is index-aligned across all three systems on
purpose (fields[0] is "front brake pad replace" in every schema, fields[1]
is "front rotor inspect only", etc). This is only so the offline rule-based
fallback matcher (agent.py) can cheaply cross-reference concepts across
systems without an LLM. The Claude-powered path does NOT rely on this
alignment — it is given each schema's fields as an unordered flat list and
has to do the semantic mapping itself, same as it would against a real,
non-aligned DMS export.
"""

DMS_SCHEMAS = {
    "pinewood": {
        "display_name": "Pinewood DMS",
        "naming_style": "Descriptive, hyphenated",
        "fields": [
            {"code": "BRK-PAD-F-REP", "field_name": "Brake Pad Set - Front",
             "category": "part_labor", "description": "Replace front brake pad set"},
            {"code": "BRK-DISC-F-INSP", "field_name": "Brake Disc - Front - Inspect Only",
             "category": "labor", "description": "Inspect front brake disc/rotor, no replacement performed"},
            {"code": "BRK-DISC-F-REP", "field_name": "Brake Disc Set - Front",
             "category": "part_labor", "description": "Replace front brake disc/rotor"},
            {"code": "BRK-PAD-R-REP", "field_name": "Brake Pad Set - Rear",
             "category": "part_labor", "description": "Replace rear brake pad set"},
            {"code": "BRK-FLUID-FLUSH", "field_name": "Brake Fluid - Flush & Bleed",
             "category": "labor", "description": "Flush and bleed brake fluid system"},
            {"code": "ENG-OIL-SVC", "field_name": "Engine Oil & Filter Service",
             "category": "part_labor", "description": "Engine oil and filter change"},
            {"code": "ALIGN-4WHL", "field_name": "Wheel Alignment - 4 Wheel",
             "category": "labor", "description": "Four wheel alignment"},
            {"code": "CABIN-FILT-REP", "field_name": "Cabin Air Filter - Replace",
             "category": "part", "description": "Replace cabin air filter"},
        ],
    },
    "keyloop": {
        "display_name": "Keyloop DMS",
        "naming_style": "Abbreviated, all-caps shorthand",
        "fields": [
            {"code": "K-2201", "field_name": "FR BRK PAD KIT",
             "category": "part_labor", "description": "Front brake pad kit replacement"},
            {"code": "K-2205", "field_name": "FR BRK DISC INSP",
             "category": "labor", "description": "Front brake disc inspection, no repl."},
            {"code": "K-2202", "field_name": "FR BRK DISC KIT",
             "category": "part_labor", "description": "Front brake disc/rotor replacement"},
            {"code": "K-2211", "field_name": "RR BRK PAD KIT",
             "category": "part_labor", "description": "Rear brake pad kit replacement"},
            {"code": "K-2250", "field_name": "BRK FLUID SVC",
             "category": "labor", "description": "Brake fluid flush/bleed"},
            {"code": "K-1001", "field_name": "OIL/FILT SVC",
             "category": "part_labor", "description": "Engine oil and filter service"},
            {"code": "K-3300", "field_name": "4WHL ALIGN",
             "category": "labor", "description": "Four wheel alignment"},
            {"code": "K-1100", "field_name": "CABIN FILT",
             "category": "part", "description": "Cabin air filter replacement"},
        ],
    },
    "reynolds": {
        "display_name": "Reynolds & Reynolds ERA",
        "naming_style": "Legacy numeric op-codes, terse labels",
        "fields": [
            {"code": "OPCODE 4410", "field_name": "BRAKE PAD FRT RPLC",
             "category": "part_labor", "description": "Front brake pad replacement"},
            {"code": "OPCODE 4415", "field_name": "BRAKE ROTOR FRT INSP",
             "category": "labor", "description": "Front brake rotor inspection only"},
            {"code": "OPCODE 4411", "field_name": "BRAKE ROTOR FRT RPLC",
             "category": "part_labor", "description": "Front brake rotor replacement"},
            {"code": "OPCODE 4420", "field_name": "BRAKE PAD RR RPLC",
             "category": "part_labor", "description": "Rear brake pad replacement"},
            {"code": "OPCODE 4460", "field_name": "BRAKE FLUID FLUSH",
             "category": "labor", "description": "Brake fluid flush and bleed"},
            {"code": "OPCODE 1010", "field_name": "OIL FILTER CHG",
             "category": "part_labor", "description": "Engine oil and filter change"},
            {"code": "OPCODE 5500", "field_name": "ALIGNMENT 4W",
             "category": "labor", "description": "Four wheel alignment service"},
            {"code": "OPCODE 1150", "field_name": "CABIN FILTER RPLC",
             "category": "part", "description": "Cabin air filter replacement"},
        ],
    },
}


def get_schema(system_key: str) -> dict:
    if system_key not in DMS_SCHEMAS:
        raise KeyError(
            f"Unknown DMS system '{system_key}'. Options: {list(DMS_SCHEMAS.keys())}"
        )
    return DMS_SCHEMAS[system_key]
