from scripts.coverage_gate import files_below_threshold


def test_one_low_coverage_file_fails_even_when_other_files_raise_the_average():
    files = [
        ("app/well_covered.py", 0.99),
        ("app/under_covered.py", 0.40),
    ]

    assert files_below_threshold(files, 0.85) == [("app/under_covered.py", 0.40)]