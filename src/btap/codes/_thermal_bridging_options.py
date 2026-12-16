"""TBD PSI options shared with the CLI, which can run without OpenStudio."""

DEFAULT_PSI_SET = "regular (BETBG)"
BUILT_IN_PSI_SETS = (
    "poor (BETBG)", DEFAULT_PSI_SET, "efficient (BETBG)", "spandrel (BETBG)",
    "spandrel HP (BETBG)", "code (Quebec)", "uncompliant (Quebec)",
    "(non thermal bridging)",
)
