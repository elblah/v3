# Task: slugify

Write `slugify.py` in this directory. It must be importable and runnable.

## API

`slugify(text: str) -> str`

- Output contains lowercase ASCII letters, digits and `-` only.
- Transliterate: `é→e à→a ü→u ö→o ñ→n ç→c ß→ss`.
- Every other non-alphanumeric character becomes a separator.
- Runs of separators collapse into one `-`.
- No leading or trailing `-`.
- The result is at most 60 characters long and never ends in `-`.
- Empty input, or input with nothing usable in it, gives `""`.

`unique(slugs: list[str]) -> list[str]`

- Returns the same list with duplicates suffixed `-2`, `-3`, ... in first-seen
  order.
- Matching is case-sensitive.
- The input list must not be mutated.

## CLI

`python slugify.py FILE`

- Reads `FILE`, one slug per line, prints `slugify(line)` for every line.
- Exit code 0 on success.
- Exit code 3 if the file is empty.
- Missing or unreadable file: message on stderr, exit code 2.

## Notes

- Standard library only, no third-party packages.
- Keep `slugify.py` self-contained (single file, no helper modules).
