"""Inspect user-selected EML files without writing to the database or network."""
import argparse
import json
from pathlib import Path
from mail_adapter import extract_jobs


def inspect(raw):
    jobs = extract_jobs(raw)
    unknown = sum(j["title"].startswith("HH #") for j in jobs)
    return {
        "unique_direct_hh_links": len(jobs),
        "recognized_vacancies": len(jobs),
        "missing_title": unknown,
        "with_title": len(jobs) - unknown,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", type=Path)
    args = parser.parse_args()
    for i, path in enumerate(args.paths, 1):
        try:
            print(json.dumps({"file_index": i, **inspect(path.read_bytes())}, ensure_ascii=False))
        except (OSError, ValueError, LookupError) as exc:
            parser.exit(1, f"File {i}: {type(exc).__name__}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
