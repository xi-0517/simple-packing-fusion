"""The condition library refuses to guess.

Every test here is about a failure the operator must see rather than a success
they can admire.  A condition that is silently dropped, a parameter that is
misspelt into a default, a mode that was supposed to be a hard wall becoming a
preference -- each of those produces a plan that loads, ships, and is not what
was asked for.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.services.loading import condition_library as lib


def _one(condition_id: str, **parameters) -> list[dict]:
    return [{"condition_id": condition_id, "parameters": dict(parameters)}]


# ------------------------------------------------------------------ catalogue
def test_catalogue_carries_a_version_and_a_type_for_every_entry():
    items = lib.catalogue()
    assert items, "the library must not be empty"
    for item in items:
        assert item["version"], f"{item['condition_id']} has no version"
        assert item["condition_type"] in lib.CONDITION_TYPES
        assert item["category"] in lib.CATEGORIES
        # An unimplemented condition is listed, because the panel shows it
        # greyed out with a reason instead of hiding it.
        if not item["implemented"]:
            assert item["notes"], f"{item['condition_id']} is unimplemented but says nothing"


def test_unimplemented_entries_sort_after_the_usable_ones():
    ids = [item["condition_id"] for item in lib.catalogue()]
    flags = [item["implemented"] for item in lib.catalogue()]
    assert flags == sorted(flags, reverse=True), ids
    assert "group_same_item" in ids


def test_implemented_only_drops_the_placeholders():
    ids = [item["condition_id"] for item in lib.catalogue(implemented_only=True)]
    assert set(ids) == {"same_size_stacking", "dense_arrangement"}
    # Stacking conditions come before arrangement ones, so the panel can render
    # the library in the order an operator thinks about it.
    assert ids.index("same_size_stacking") < ids.index("dense_arrangement")


# ------------------------------------------------------------------- typing
def test_prefer_is_a_preference_and_only_is_a_hard_wall():
    prefer = lib.normalise(_one("same_size_stacking", mode="prefer"))
    only = lib.normalise(_one("same_size_stacking", mode="only"))
    assert prefer.get("same_size_stacking").condition_type == lib.PREFERENCE
    assert only.get("same_size_stacking").condition_type == lib.HARD
    # The default is the soft one: an operator who does not choose a mode must
    # not accidentally get a constraint that can refuse the cargo.
    default = lib.normalise(_one("same_size_stacking"))
    assert default.get("same_size_stacking").condition_type == lib.PREFERENCE


def test_defaults_are_filled_so_no_caller_has_to_repeat_them():
    applied = lib.normalise(_one("same_size_stacking")).get("same_size_stacking")
    assert applied.parameters == {
        "mode": "prefer", "tolerance_mm": 0, "compare_orientation": True,
    }


# --------------------------------------------------------------- rejections
def test_unknown_condition_is_a_refusal_not_an_ignored_entry():
    with pytest.raises(lib.ConditionSetError) as caught:
        lib.normalise([{"condition_id": "loads_itself"}])
    assert caught.value.errors[0].code == lib.E_UNKNOWN_CONDITION


def test_unimplemented_condition_says_why_it_cannot_be_chosen():
    with pytest.raises(lib.ConditionSetError) as caught:
        lib.normalise([{"condition_id": "group_same_item"}])
    error = caught.value.errors[0]
    assert error.code == lib.E_NOT_IMPLEMENTED
    assert "不会改变装柜结果" in error.message


def test_the_same_condition_twice_is_an_error_not_a_last_one_wins():
    with pytest.raises(lib.ConditionSetError) as caught:
        lib.normalise(_one("same_size_stacking") + _one("dense_arrangement")
                      + _one("same_size_stacking", mode="only"))
    assert caught.value.errors[0].code == lib.E_DUPLICATE


def test_a_misspelt_parameter_is_rejected_rather_than_defaulted():
    """``tolerence_mm`` must not become 0 and silently mean "exact match"."""
    with pytest.raises(lib.ConditionSetError) as caught:
        lib.normalise(_one("same_size_stacking", tolerence_mm=20))
    error = caught.value.errors[0]
    assert error.code == lib.E_UNKNOWN_PARAMETER
    assert "tolerance_mm" in error.message


def test_out_of_range_values_and_unknown_modes_are_both_rejected():
    with pytest.raises(lib.ConditionSetError) as range_error:
        lib.normalise(_one("same_size_stacking", tolerance_mm=10000))
    assert range_error.value.errors[0].code == lib.E_INVALID_PARAMETER

    with pytest.raises(lib.ConditionSetError) as enum_error:
        lib.normalise(_one("same_size_stacking", mode="strict"))
    assert enum_error.value.errors[0].code == lib.E_INVALID_PARAMETER
    assert "only" in enum_error.value.errors[0].message


def test_a_fractional_millimetre_is_rejected_for_an_integer_parameter():
    with pytest.raises(lib.ConditionSetError) as caught:
        lib.normalise(_one("same_size_stacking", tolerance_mm=2.5))
    assert caught.value.errors[0].code == lib.E_INVALID_PARAMETER


def test_all_mistakes_come_back_in_one_response():
    with pytest.raises(lib.ConditionSetError) as caught:
        lib.normalise([
            {"condition_id": "no_such_condition"},
            {"condition_id": "same_size_stacking", "parameters": {"mode": "nope"}},
            {"condition_id": "group_same_item"},
        ])
    codes = [error.code for error in caught.value.errors]
    assert codes == [lib.E_UNKNOWN_CONDITION, lib.E_INVALID_PARAMETER, lib.E_NOT_IMPLEMENTED]
    payload = caught.value.to_dict()
    assert payload["code"] == "INVALID_CONDITIONS"
    assert len(payload["errors"]) == 3


def test_scope_must_name_a_container_that_is_in_the_run():
    with pytest.raises(lib.ConditionSetError) as caught:
        lib.normalise(
            [{"condition_id": "dense_arrangement", "applies_to": ["C1", "C9"]}],
            slot_labels=["C1", "C2"],
        )
    assert caught.value.errors[0].code == lib.E_UNKNOWN_SCOPE
    assert "C9" in caught.value.errors[0].message


def test_a_disabled_condition_cannot_be_selected(monkeypatch):
    definition = lib.DEFINITIONS["dense_arrangement"]
    monkeypatch.setitem(lib.DEFINITIONS, "dense_arrangement", replace(definition, enabled=False))
    with pytest.raises(lib.ConditionSetError) as caught:
        lib.normalise(_one("dense_arrangement"))
    assert caught.value.errors[0].code == lib.E_DISABLED


# ------------------------------------------------------------------ compile
def test_compile_writes_the_keys_the_solver_reads():
    conditions = lib.normalise(_one("same_size_stacking", mode="only", tolerance_mm=2)
                               + _one("dense_arrangement"))
    options = conditions.to_strategy_options()
    assert options["same_size"] == {
        "mode": "only", "tolerance_mm": 2, "compare_orientation": True}
    # The legacy string stays in sync so an older solver entry point still
    # understands the request.
    assert options["same_size_stacking"] == "only"
    assert options["dense_arrangement"] is True
    assert [item["condition_id"] for item in options["conditions"]] == [
        "same_size_stacking", "dense_arrangement"]


def test_prefer_compiles_to_preferred_and_never_to_only():
    """The block speaks the solver's vocabulary, not the panel's.

    The library's enum offers ``prefer``; the solver accepts ``preferred``.  The
    compile step is the only place that translation may happen.  An earlier
    version copied ``prefer`` straight into the block, and every end-to-end run
    that asked for the *default* preference died with
    ``UNKNOWN_SAME_SIZE_MODE: 同尺寸叠放模式「prefer」未定义`` -- the option the
    panel pre-selects was the one option that never worked.
    """
    options = lib.normalise(_one("same_size_stacking")).to_strategy_options()
    assert options["same_size_stacking"] == "preferred"
    assert options["same_size"]["mode"] == "preferred"
    assert options["same_size_stacking"] == options["same_size"]["mode"]


def test_no_selection_compiles_to_no_keys():
    options = lib.normalise(None).to_strategy_options()
    assert "same_size" not in options
    assert "dense_arrangement" not in options
    assert options["conditions"] == []


def test_per_slot_subset_does_not_leak_between_containers():
    conditions = lib.normalise([
        {"condition_id": "same_size_stacking", "applies_to": ["C1"]},
        {"condition_id": "dense_arrangement", "applies_to": ["C2"]},
    ], slot_labels=["C1", "C2"])

    first = conditions.to_strategy_options("C1")
    second = conditions.to_strategy_options("C2")
    assert "same_size" in first and "dense_arrangement" not in first
    assert "dense_arrangement" in second and "same_size" not in second

    # Unscoped entries apply everywhere.
    everywhere = lib.normalise(_one("dense_arrangement"))
    assert "dense_arrangement" in everywhere.to_strategy_options("C7")


def test_disabled_entries_are_skipped_without_failing_the_rest():
    conditions = lib.normalise([
        {"condition_id": "dense_arrangement", "enabled": False},
        {"condition_id": "same_size_stacking"},
    ])
    assert conditions.has("dense_arrangement") is False
    assert conditions.has("same_size_stacking") is True


def test_summary_names_what_was_enabled():
    conditions = lib.normalise(_one("same_size_stacking", mode="only")
                               + _one("dense_arrangement"))
    text = conditions.summary_text()
    assert "2 项" in text and "同尺寸叠放" in text and "密集排列" in text
    assert lib.normalise(None).summary_text() == "未启用附加条件"


def test_conflict_list_is_empty_but_says_nothing_it_cannot_support():
    """No cargo-independent conflicts exist yet; the field must still be honest."""
    conditions = lib.normalise(_one("same_size_stacking", mode="only")
                               + _one("dense_arrangement"))
    assert conditions.conflicts == []
    # The two are compatible: one narrows which pairs may stack, the other ranks
    # the floor.  If somebody later adds a rule that makes them fight, this test
    # is the one that will notice the list stayed empty by accident.
    assert set(conditions.hard_ids) == {"same_size_stacking"}
