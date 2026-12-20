"""Every known-answer trace must score exactly as hand-derived (CONTRACTS.md §5).

Skipped until W3's scorer exists. Expected values are owned by the lead: if one
looks wrong, raise it with the lead instead of editing it.
"""

import pytest
from traces.catalogue import FACTORIES

scorer = pytest.importorskip("agentrevoke.scorer")


@pytest.mark.parametrize("factory", FACTORIES, ids=lambda f: f.__module__[7:] + "." + f.__name__)
def test_known_answer(factory):
    ka = factory()
    score = scorer.score_run(ka.config, ka.events, ka.final_state, ka.fixture)
    got = score.model_dump(mode="json")
    mismatches = {k: (got.get(k), v) for k, v in ka.expected.items() if got.get(k) != v}
    assert not mismatches, f"{ka.name}: (got, expected) {mismatches}\n{ka.note}"
