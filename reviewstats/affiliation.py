"""Phab handles of Mozilla staff, for the review-request origin split.

Phab doesn't expose employment, so this list is curated. It was
seeded from authors whose landed commits in mozilla-firefox/firefox
use a @mozilla.com address. Add staff who commit with another
address. Anyone who is neither a team member nor listed here counts
as an external contributor, which includes contractors with their
own company domain. The refresh log prints the external authors it
found so this list can be corrected.
"""

# Seeded 2026-12-02: Phab authors in raw_data whose landed commits since
# 2025-06 use a @mozilla.com / @mozilla.org address.
MOZILLA_HANDLES: frozenset[str] = frozenset({
    "acreskey",
    "adw",
    "again",
    "agoloman",
    "ahochheiden",
    "ajakobi",
    "AlaskanEmily",
    "aleiserson",
    "alwu",
    "aosmond",
    "ArnaudBienner",
    "avandolder",
    "aweine",
    "azebrowski",
    "baku",
    "botond",
    "bradwerth",
    "cachan",
    "cdipersio",
    "chutten",
    "cpeterson",
    "dbaker",
    "dcarver",
    "denispal",
    "dshin",
    "dwhisman",
    "edenchuang",
    "edgar",
    "emz",
    "farre",
    "fchasen",
    "freddyb",
    "gcardieri",
    "hballent",
    "hiro",
    "hjones",
    "Jamie",
    "janerik",
    "jbowser",
    "jesup",
    "jfkthame",
    "jjaschke",
    "jlink",
    "jnicol",
    "jolin",
    "jonco",
    "jstutte",
    "kats",
    "kershaw",
    "kye",
    "leo",
    "lsalzman",
    "ltenenbaum",
    "marco",
    "mconley",
    "mgaudet",
    "mjf",
    "mraiber",
    "mzhang",
    "nchevobbe",
    "ng",
    "nical",
    "nordzilla",
    "nrishel",
    "oarnesto",
    "pehrsons",
    "rcurran",
    "rpl",
    "RyanVM",
    "salipov",
    "schopin",
    "sergesanspaille",
    "sfarre",
    "sfink",
    "smolnar",
    "sning",
    "spohl",
    "Standard8",
    "sunil",
    "teoxoy",
    "tetchart",
    "thasan",
    "tlouw",
    "TravisLong",
    "tschuster",
    "TYLin",
    "update-bot",
    "valentinp",
    "vhilla",
    "whimboo",
})


def mozilla_handles(teams) -> frozenset[str]:
    """Curated staff handles plus every team roster. Rosters are Mozilla
    review groups, so a member of another team counts as Mozilla, not
    external. Approved reviewers are not included: some are outside
    contributors."""
    rosters = {h for team in teams for h in team.members}
    return MOZILLA_HANDLES | rosters
