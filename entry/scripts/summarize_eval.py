"""Summarize evaluation metric JSON files into a Markdown table.

Reads one or more JSON metric files (each having cost_weighted_error,
macro_f1, parse_rate) via --files and prints a Markdown summary table
with mean, min, and max across files (seeds).

Usage:
    python summarize_eval.py --files file1.json [file2.json ...] [--self-test]
"""

import argparse
import json
import os
import statistics
import tempfile


def parse_args():
    parser = argparse.ArgumentParser(
        description="Summarize evaluation metric JSON files into a Markdown table"
    )
    parser.add_argument(
        "--files",
        nargs="+",
        default=[],
        help="One or more JSON metric files to summarize",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run self-test: write dummy seed JSON files, verify output",
    )
    return parser.parse_args()


def load_metrics(filepath):
    """Load a single JSON metric file and return its values."""
    with open(filepath, "r") as f:
        data = json.load(f)
    return {
        "cost_weighted_error": data["cost_weighted_error"],
        "macro_f1": data["macro_f1"],
        "parse_rate": data["parse_rate"],
    }


def compute_summary(metrics_list):
    """Compute mean, min, max for each metric across the seed files."""
    metrics = ["cost_weighted_error", "macro_f1", "parse_rate"]
    rows = []
    for metric in metrics:
        values = [m[metric] for m in metrics_list]
        mean_val = statistics.mean(values)
        min_val = min(values)
        max_val = max(values)
        rows.append((metric, mean_val, min_val, max_val))
    return rows


def format_markdown_table(rows):
    """Format the summary rows as a Markdown table."""
    lines = ["| Metric | Mean | Min | Max |", "|--------|------|-----|-----|"]
    for metric, mean_val, min_val, max_val in rows:
        lines.append(f"| {metric} | {mean_val:.3f} | {min_val:.3f} | {max_val:.3f} |")
    return "\n".join(lines)


def run_self_test():
    """Create dummy seed JSON files, run summarizer, verify output."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Create 3 dummy seed JSON files
        for i in range(3):
            data = {
                "cost_weighted_error": 1.0 / (i + 1),
                "macro_f1": 0.8 + i * 0.05,
                "parse_rate": 0.9 - i * 0.02,
            }
            filepath = os.path.join(tmpdir, f"seed_{i:02d}.json")
            with open(filepath, "w") as f:
                json.dump(data, f)

        # Pass the temp dir files to the summarizer
        files = [os.path.join(tmpdir, f"seed_{i:02d}.json") for i in range(3)]

        # Compute expected values
        metrics_list = []
        for fp in files:
            metrics_list.append(load_metrics(fp))

        rows = compute_summary(metrics_list)
        md_table = format_markdown_table(rows)

        # Verify mean/min/max are correct
        for metric_name, mean_val, min_val, max_val in rows:
            values = [m[metric_name] for m in metrics_list]
            expected_mean = statistics.mean(values)
            expected_min = min(values)
            expected_max = max(values)
            assert abs(mean_val - expected_mean) < 1e-10, (
                f"Mean mismatch for {metric_name}: {mean_val} vs {expected_mean}"
            )
            assert abs(min_val - expected_min) < 1e-10, (
                f"Min mismatch for {metric_name}: {min_val} vs {expected_min}"
            )
            assert abs(max_val - expected_max) < 1e-10, (
                f"Max mismatch for {metric_name}: {max_val} vs {expected_max}"
            )

        # Verify Markdown table contains expected values
        for metric_name, _, _, _ in rows:
            assert metric_name in md_table, f"Missing metric {metric_name} in table"
            assert f"{metric_name} |" in md_table, f"Malformed table row for {metric_name}"

        # Print SELF-TEST PASS
        print("SELF-TEST PASS")


def main():
    args = parse_args()

    if args.self_test:
        run_self_test()
        return

    # Normal mode: read files and print Markdown table
    if not args.files:
        print("Error: --files is required when --self-test is not used")
        return
    metrics_list = [load_metrics(fp) for fp in args.files]
    rows = compute_summary(metrics_list)
    md_table = format_markdown_table(rows)
    print(md_table)


if __name__ == "__main__":
    main()