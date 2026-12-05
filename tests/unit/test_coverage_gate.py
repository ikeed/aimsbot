from scripts.coverage_gate import classify_coverage, files_below_threshold


def test_one_low_coverage_file_fails_even_when_other_files_raise_the_average():
    files = [
        ("app/well_covered.py", 0.99),
        ("app/under_covered.py", 0.40),
    ]

    assert files_below_threshold(files, 0.85) == [("app/under_covered.py", 0.40)]


def test_classify_coverage_separates_new_modified_and_missing_files():
    changed_files = [
        ("app/new_service.py", "A"),
        ("app/existing_service.py", "M"),
        ("app/removed_service.py", "D"),
    ]
    coverage = {"new_service.py": 0.9, "existing_service.py": 0.87}

    modified, new, missing = classify_coverage(changed_files, coverage)

    assert modified == [("app/existing_service.py", 0.87)]
    assert new == [("app/new_service.py", 0.9)]
    assert missing == ["app/removed_service.py"]


def test_files_at_threshold_pass_and_lower_coverage_fails():
    files = [("app/at_threshold.py", 0.85), ("app/below_threshold.py", 0.849)]

    assert files_below_threshold(files, 0.85) == [("app/below_threshold.py", 0.849)]