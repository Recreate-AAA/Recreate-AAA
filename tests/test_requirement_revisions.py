from copy import deepcopy

import pytest

from bench_builder.requirement_revisions import apply_amendments, row_digest


def amendment(row, **changes):
    return {"id": row["id"], "before_sha256": row_digest(row),
            "reason": "Owner-requested evidence correction", "changes": changes}


def test_amendment_is_hash_bound_and_transactional():
    rows = [{"id": "a", "acceptance": "Not observed"}, {"id": "b", "acceptance": "Visible door"}]
    original = deepcopy(rows)
    good = amendment(rows[0], informational=True)
    bad = amendment(rows[1], category="visual")
    bad["before_sha256"] = "stale"
    with pytest.raises(ValueError):
        apply_amendments(rows, [good, bad])
    assert rows == original
    assert apply_amendments(rows, [good]) == ["a"]
    assert rows[0]["informational"] is True
    with pytest.raises(ValueError):
        apply_amendments(rows, [good])


@pytest.mark.parametrize("changes", [{"weight": 0}, {"id": "replacement"},
                                     {"informational": "true"}, {"acceptance": ""},
                                     {"evidence_refs": [42]}])
def test_amendment_cannot_reassign_ids_or_silently_zero_weights(changes):
    rows = [{"id": "a", "acceptance": "Visible door"}]
    with pytest.raises(ValueError):
        apply_amendments(rows, [amendment(rows[0], **changes)])
