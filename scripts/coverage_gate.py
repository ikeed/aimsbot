def files_below_threshold(
    files: list[tuple[str, float]], threshold: float
) -> list[tuple[str, float]]:
    return [(path, rate) for path, rate in files if rate < threshold]