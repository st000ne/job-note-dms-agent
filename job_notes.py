"""
job_notes.py

Mock technician job notes — the kind of quick, informal text a tech would
actually type between jobs, not a cleaned-up work order.
"""

JOB_NOTES = {
    "clean": {
        "label": "Clean note (mostly unambiguous)",
        "text": (
            "Did the front brakes, pads were shot, rotor looked fine so left it. "
            "Also did a quick oil change, used the usual filter."
        ),
    },
    "ambiguous": {
        "label": "Ambiguous note (deliberately contains unmappable/slang claims)",
        "text": (
            "Swapped the front pads, they were toast. Rotor felt a little off under "
            "braking, might wanna keep an eye on it. Also poked at the diff service "
            "while it was up on the lift."
        ),
    },
}
