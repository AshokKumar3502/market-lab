"""Every tunable of the intraday rules in one place, as named profiles. The live job, the site and the replay read
the profile named by INTRADAY_PROFILE (repo variable; default "baseline", the rules as they were):
    gh variable set INTRADAY_PROFILE --body enhanced -R AshokKumar3502/market-lab
"loose" is for research only: the wide net the replay records so single factors can be tested (sm/intraday_ablation.py).
Times are minutes since 09:15 IST. Screening rules, not advice."""
import os

PROFILES = {
    "baseline": {                  # the rules live until now
        "ENTRY_MODE": "momentum",  # momentum: move from open inside [MIN_DISP, MAX_DISP]; pullback: back to VWAP / opening
                                   # range after an impulse; both: either
        "MIN_DISP": 1.0, "MAX_DISP": None,       # move from open, in multiples of the normal daily range (ADR)
        "PB_IMPULSE": 0.5, "PB_ZONE_PCT": 0.25,  # pullback: the move once reached >= PB_IMPULSE x ADR, price now within
                                                 # PB_ZONE_PCT % on the trade's side of VWAP or the 15-min opening range
        "MIN_STOP_PCT": 0.5, "MAX_STOP_PCT": 2.0,
        "MIN_ENTRY_MIN": 15, "MAX_ENTRY_MIN": 285,  # 09:30 .. 14:00
        "STRUCT_BARS": 30,         # 5-min bars before a structure break counts (30 = 11:40, the full levels read)
        "MIN_NIFTY_MOVE": 0.0,     # NIFTY's move from open, %, needed to trade its side
        "TARGET_R": 2.0, "BREAKEVEN_R": None,    # stop to entry once price reaches +BREAKEVEN_R (None: off)
        "MAX_DAILY_ALERTS": None,  # Telegram alerts a day (None: every setup)
        "ALERTS_PER_SECTOR": None,
        "RANKER": "disp",          # disp: strongest move first (+0.5 beyond PDH/PDL); top5: relative strength + RVOL + room
    },
    "enhanced": {                  # the Top-5 proposal: early expansion or pullback, morning only, wider stops, 5 a day
        "ENTRY_MODE": "both", "MIN_DISP": 0.2, "MAX_DISP": 0.6, "PB_IMPULSE": 0.5, "PB_ZONE_PCT": 0.25,
        "MIN_STOP_PCT": 0.75, "MAX_STOP_PCT": 2.0,
        "MIN_ENTRY_MIN": 15, "MAX_ENTRY_MIN": 135,  # 09:30 .. 11:30
        "STRUCT_BARS": 6,          # 09:45: structure from the session's own swings, no 30-bar wait
        "MIN_NIFTY_MOVE": 0.0, "TARGET_R": 2.0, "BREAKEVEN_R": 1.0,
        "MAX_DAILY_ALERTS": 5, "ALERTS_PER_SECTOR": 1, "RANKER": "top5",
    },
    "enhanced_noband": {           # enhanced without the 0.6x ADR ceiling (the 2-year replay found the band hurt)
        "ENTRY_MODE": "both", "MIN_DISP": 0.2, "MAX_DISP": None, "PB_IMPULSE": 0.5, "PB_ZONE_PCT": 0.25,
        "MIN_STOP_PCT": 0.75, "MAX_STOP_PCT": 2.0, "MIN_ENTRY_MIN": 15, "MAX_ENTRY_MIN": 135, "STRUCT_BARS": 6,
        "MIN_NIFTY_MOVE": 0.0, "TARGET_R": 2.0, "BREAKEVEN_R": 1.0,
        "MAX_DAILY_ALERTS": 5, "ALERTS_PER_SECTOR": 1, "RANKER": "top5",
    },
    "loose": {                     # research net for the replay: everything near the rules is recorded
        "ENTRY_MODE": "both", "MIN_DISP": 0.2, "MAX_DISP": None, "PB_IMPULSE": 0.5, "PB_ZONE_PCT": 0.25,
        "MIN_STOP_PCT": 0.3, "MAX_STOP_PCT": 2.0, "MIN_ENTRY_MIN": 15, "MAX_ENTRY_MIN": 345, "STRUCT_BARS": 6,
        "MIN_NIFTY_MOVE": 0.0, "TARGET_R": 2.0, "BREAKEVEN_R": None, "MAX_DAILY_ALERTS": None, "ALERTS_PER_SECTOR": None,
        "RANKER": "disp", "NIFTY_SIDE_ONLY": False,   # both sides recorded; nifty_dir is a column to filter on
    },
}
NAME = (os.environ.get("INTRADAY_PROFILE") or "baseline").strip().lower()
if NAME not in PROFILES:
    print(f"intraday_config: unknown INTRADAY_PROFILE {NAME!r}, using baseline")
    NAME = "baseline"
C = dict(PROFILES[NAME])          # a copy: tests switch it without touching the profiles


def hm(minute):
    return f"{(555 + minute) // 60:02d}:{(555 + minute) % 60:02d}"
