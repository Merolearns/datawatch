"""Exercise full runs in the two validation slots and report Linux peak RSS."""

import argparse
import resource
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import engine
import monitor
import store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("shape", choices=["max", "legacy", "raw-width", "retained-text"])
    args = parser.parse_args()
    names = [f"c{index}" for index in range(100)]
    columns = [{"name": name, "allowed": ["ok"]} for name in names]
    header = ",".join(names)
    rows = 2_000 if args.shape == "legacy" else 5_000
    expected_errors = rows * 100
    expected_checks = expected_errors * 3
    barrier = Barrier(2)

    def run(index):
        path = str(Path(directory) / f"{index}.db")
        store.init_db(path)
        user_id = store.create_user(path, "memory-proof", "unused")
        dataset_id = store.create_dataset(path, user_id, "memory-proof", {"columns": columns})
        dataset = store.get_dataset(path, dataset_id)
        if args.shape == "raw-width":
            text = "c0\n" + "," * (engine.MAX_TEXT - 3)
        elif args.shape == "retained-text":
            # Different long values reach the retained-value bound while
            # staying inside the actual UTF-8 body budget.
            text = header + "\n" + "\n".join(
                ",".join(f"{row:06d}" + "x" * 990 for _ in names) for row in range(50)
            )
        else:
            text = header + "\n" + "\n".join(
                ",".join(f"{offset + col:08d}" for col in range(100))
                for offset in range(0, expected_errors, 100)
            )
        barrier.wait(timeout=30)
        try:
            run_id, result = monitor.execute_run(path, dataset, text, "measurement.csv")
        except ValueError as exc:
            assert args.shape == "raw-width" and "raw CSV row" in str(exc)
            assert not store.list_runs(path, dataset_id)
            return "rejected before materializing data row dicts"
        assert args.shape != "raw-width"
        expected = 5_000 if args.shape == "retained-text" else expected_errors
        checks = 15_000 if args.shape == "retained-text" else expected_checks
        assert result["violations_total"] == expected
        assert result["checks_run"] == checks
        assert result["score"] == 66.7 and not result["passed"]
        assert len(result["violations"]) == 5_000
        assert result["violations_truncated"] == (expected > 5_000)
        assert sum(group["count"] for group in result["violations_summary"]) == expected
        assert len(result["bad_rows"]) == expected // len(names)
        saved = store.get_run(path, run_id)
        assert saved["violations_total"] == expected
        assert len(saved["violations"]) == 5_000
        return f"errors={expected:,}, retained=5,000, checks={checks:,}, score=66.7"

    with tempfile.TemporaryDirectory(prefix="datawatch-memory-", dir=".") as directory:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(run, range(2)))
    peak_kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print(f"{args.shape}: two concurrent runs, each {results[0]}. Peak RSS {peak_kib:,} KiB ({peak_kib / 1024:.2f} MiB).")
    assert peak_kib < 256 * 1024


if __name__ == "__main__":
    main()
