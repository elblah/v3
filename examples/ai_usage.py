#!/usr/bin/env python3
"""AI Usage Statistics Reporter.

Finds all .aicoder/stats.log files and aggregates usage statistics.
Uses a persistent cache (no expiration). Run `update` to refresh cache.

Usage:
    python ai_usage.py [today|yesterday|24h|week|month|year] # Preset periods
    python ai_usage.py hours <N> | days <N> | minutes <N>    # Custom durations
    python ai_usage.py YYYY-MM-DD YYYY-MM-DD                 # Date range
    python ai_usage.py since YYYY-MM-DD                      # Since date (or just YYYY-MM-DD)
    python ai_usage.py update                                # Scan & update cache
    python ai_usage.py clear-cache                           # Delete cache
    python ai_usage.py help                                  # Show this usage
    LOCAL=1 ALL=1 python ai_usage.py ...                     # All cached dirs (ignore cwd)
    LOCAL=1 python ai_usage.py ...                           # Per-project stats.log mode
    STATS_FILE=.aicoder/stats.log python ai_usage.py ...     # Use exactly this log

Notes:
    - Cache persists indefinitely. Run 'update' to scan all dirs below PWD.
    - Default period is 24h (rolling).
    - Stats are loaded from central log (~/.aicoder/central_stats.log) by default.
    - LOCAL=1 uses per-project .aicoder/stats.log instead.
    - STATS_FILE=<path> reads only that file (or <dir>/.aicoder/stats.log);
      no cache, no cwd filter, no central log.
    - SESSION_DELTA=1 adds per-session avg context growth per request section.
    - TZ=+8 sets timezone offset (useful for matching provider dashboards).

Cache behavior:
    - Cache persists indefinitely (no automatic expiration)
    - --update scans all dirs below, adds new entries, removes invalid ones
    - Normal runs filter cached dirs to current $PWD (must have stats.log).
    - ALL=1 shows stats from ALL cached dirs regardless of cwd.
"""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from itertools import chain
import json
try:
    import orjson
    json_loads = orjson.loads
except ImportError:
    json_loads = json.loads
import os
from pathlib import Path
from typing import List, Dict, Any

CACHE_FILE = Path.home() / ".cache" / "ai_usage_dirs_cache.txt"
FILTER_TAG = os.environ.get("FILTER_TAG")
FILTER_URL = os.environ.get("FILTER_URL")
FILTER_MODEL = os.environ.get("FILTER_MODEL")


def parse_usage(usage: Dict[str, Any], provider: str) -> Dict[str, int]:
    """Extract prompt, completion, cache_read, cache_miss, cost from raw usage object.

    Returns dict with: prompt, completion, cache_read, cache_miss, cache_write, cost

    IMPORTANT: Providers define "input_tokens" differently:
    - Anthropic: input_tokens = NON-CACHED only (cache miss). Total = input_tokens + cache_read_input_tokens
    - OpenAI:    prompt_tokens = TOTAL input (cached + non-cached). Miss = prompt_tokens - cached_tokens

    This is NOT a bug. Each provider has different semantics for what counts as "input".
    """
    if provider == "anthropic":
        # Anthropic raw usage fields:
        #   input_tokens               = tokens NOT in cache (cache miss, paid at full price)
        #   cache_read_input_tokens    = tokens read from cache (cache hit, discounted)
        #   cache_creation_input_tokens = tokens written to cache (one-time write cost)
        #   output_tokens              = generated tokens
        #
        # Total input = input_tokens + cache_read_input_tokens
        # We store input_tokens as cache_miss since it represents non-cached tokens.
        input_tokens = usage.get("input_tokens") or 0
        output_tokens = usage.get("output_tokens") or 0
        cache_read = usage.get("cache_read_input_tokens") or 0
        prompt = input_tokens + cache_read
        return {
            "prompt": prompt,      # Total input (cached + non-cached, EXCLUDES cache write)
            "completion": output_tokens,
            "cache_read": cache_read,
            "cache_miss": input_tokens,  # Same as input_tokens for Anthropic
            "cache_write": usage.get("cache_creation_input_tokens") or 0,
            "cost": 0,
        }
    else:
        # Two conventions for prompt_tokens vs cached_tokens:
        #
        # OpenAI-style: prompt_tokens = TOTAL input (cached + non-cached)
        #   prompt_tokens >= cached_tokens
        #   miss = prompt_tokens - cached_tokens
        #
        # Anthropic-style: prompt_tokens = non-cached only (miss)
        #   prompt_tokens < cached_tokens  (part < whole is impossible otherwise)
        #   total input = prompt_tokens + cached_tokens
        #
        # The comparison (prompt_tokens < cached_tokens) distinguishes them.
        prompt = usage.get("prompt_tokens") or usage.get("input_tokens") or 0
        completion = usage.get("completion_tokens") or usage.get("output_tokens") or 0
        prompt_details = usage.get("prompt_tokens_details") or {}
        # Try OpenAI field first, then OpenAI-compatible providers using Anthropic-style names
        cache_read = (prompt_details.get("cached_tokens")
                     or usage.get("cache_read_input_tokens")
                     or usage.get("prompt_cache_hit_tokens") or 0)
        if cache_read > 0 and prompt < cache_read:
            # Anthropic-style: prompt_tokens is miss only
            cache_miss = prompt
            prompt = prompt + cache_read  # total input = miss + hit
        else:
            # OpenAI-style: prompt_tokens includes cached; also handles no-cache case
            cache_miss = max(0, prompt - cache_read) if cache_read > 0 else prompt
        cost = (usage.get("cost_details", {}).get("upstream_inference_cost")
               or usage.get("cost") or 0)
        return {
            "prompt": prompt,      # Total input (cached + non-cached)
            "completion": completion,
            "cache_read": cache_read,
            "cache_miss": cache_miss,
            "cache_write": usage.get("cache_creation_input_tokens") or 0,
            "cost": cost,
        }


def get_cache_file() -> Path:
    """Ensure cache directory exists, return cache file path."""
    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    return CACHE_FILE


def read_cache() -> List[Path]:
    """Read all cached project directories (no expiration)."""
    if not CACHE_FILE.exists():
        return []
    try:
        paths = []
        for line in CACHE_FILE.read_text().splitlines():
            if line.strip():
                paths.append(Path(line.strip()))
        return paths
    except (OSError, IOError):
        return []


def write_cache(paths: List[Path]) -> None:
    """Write project directories to cache."""
    try:
        cache = get_cache_file()
        cache.write_text("\n".join(str(p) for p in paths) + "\n")
    except (OSError, IOError):
        pass


def clear_cache() -> None:
    """Delete cache file if exists."""
    if CACHE_FILE.exists():
        try:
            CACHE_FILE.unlink()
        except (OSError, IOError):
            pass


def update_cache() -> List[Path]:
    """Scan filesystem, add new project dirs, remove invalid ones, return all valid dirs."""
    print("Scanning for .aicoder/stats.log files...", flush=True)

    # Find all stats.log files and get their GRANDPARENT directories (project dirs)
    files = list(Path(".").rglob(".aicoder/stats.log"))
    # stats.log is in .aicoder which is in project dir, so go up 2 levels
    found_dirs = set(f.parent.parent.resolve() for f in files)  # e.g., /home/blah/poc

    # Read existing cache
    existing_cache = read_cache()

    # Convert to project dirs (handle old cache formats)
    existing_proj_dirs = set()
    for p in existing_cache:
        if p.name == "stats.log":
            # /proj/.aicoder/stats.log -> /proj
            existing_proj_dirs.add(p.parent.parent.resolve())
        elif p.name == ".aicoder":
            # /proj/.aicoder -> /proj
            existing_proj_dirs.add(p.parent.resolve())
        else:
            # /proj (already project dir)
            existing_proj_dirs.add(p.resolve())

    # Validate: keep only dirs that still exist and have stats.log
    valid_existing = [d for d in existing_proj_dirs if d.exists() and (d / ".aicoder" / "stats.log").exists()]

    # Merge: keep valid existing + newly found
    all_dirs = list(set(valid_existing) | found_dirs)
    all_dirs.sort(key=str)

    # Write back
    if all_dirs:
        write_cache(all_dirs)

    print(f"Cache updated: {len(found_dirs)} found, {len(valid_existing)} valid from cache, {len(all_dirs)} total.", flush=True)
    return all_dirs


def find_stats_files() -> List[Path]:
    """Read cache (project dirs), filter by current PWD, return stats.log paths."""
    cached_dirs = read_cache()
    if not cached_dirs:
        print("Cache is empty. Run with --update to scan.", flush=True)
        return []

    cwd = Path.cwd().resolve()

    # Convert cached paths to project directories (handle all old formats)
    project_dirs = set()
    for p in cached_dirs:
        if p.name == "stats.log":
            # /proj/.aicoder/stats.log -> /proj
            proj = p.parent.parent
        elif p.name == ".aicoder":
            # /proj/.aicoder -> /proj
            proj = p.parent
        else:
            # /proj (already project dir)
            proj = p
        project_dirs.add(proj.resolve())

    # Filter: only project dirs in/below current PWD, unless ALL=1
    show_all = bool(os.environ.get("ALL"))
    files = []
    for d in project_dirs:
        if not show_all:
            try:
                d.relative_to(cwd)
            except ValueError:
                continue
        stats_file = d / ".aicoder" / "stats.log"
        if stats_file.exists():
            files.append(stats_file)

    return files


def _get_tz_offset() -> timedelta:
    """Parse TZ env var (e.g. '+8', '-5', '+5:30') into timedelta offset from UTC."""
    tz = os.environ.get("TZ", "")
    if not tz:
        return timedelta(0)
    # Handle format like "+8", "-5", "+5:30", "+08:00"
    sign = 1 if tz.startswith("+") else -1 if tz.startswith("-") else 0
    if sign == 0:
        return timedelta(0)
    tz = tz[1:]  # strip sign
    parts = tz.split(":")
    hours = int(parts[0])
    minutes = int(parts[1]) if len(parts) > 1 else 0
    return timedelta(hours=hours, minutes=minutes) * sign


def get_time_range(period: str) -> tuple[datetime, datetime]:
    """Return (start, end) datetime for a period in local timezone (set via TZ env var)."""
    tz_offset = _get_tz_offset()
    now = (datetime.now(timezone.utc) + tz_offset).replace(tzinfo=None)
    today_midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)

    if period == "today":
        return (today_midnight, now)
    elif period == "yesterday":
        yesterday_midnight = today_midnight - timedelta(days=1)
        return (yesterday_midnight, today_midnight)
    else:
        delta = {
            "24h": timedelta(days=1),
            "week": timedelta(weeks=1),
            "month": timedelta(days=30),
            "year": timedelta(days=365),
        }.get(period)
        return (now - delta, now) if delta else (None, None)


def _parse_line(line: str, start: datetime | None, end: datetime | None):
    """Parse a single JSONL stats.log line.

    Returns (dt, entry) where entry is None when the line is filtered out or
    falls outside the range; returns None when the line is not a parsable
    stats entry at all. dt (tz-shifted timestamp) is returned so the reverse
    reader can stop at the first entry older than the range.
    """
    if not line or not line.startswith("{"):
        return None

    try:
        entry = json_loads(line)
        ts = entry["ts"].replace("_", "T")
        dt = datetime.fromisoformat(ts)
        # Log timestamps are UTC; convert to local time for comparison
        dt = dt + _get_tz_offset()
        # Filter by tag if FILTER_TAG env var is set
        if FILTER_TAG is not None:
            entry_tag = entry.get("tag")
            if FILTER_TAG == "":
                # Match entries with no tag or empty tag
                if entry_tag:
                    return (dt, None)
            elif entry_tag != FILTER_TAG:
                return (dt, None)
        # Filter by URL substring if FILTER_URL env var is set
        if FILTER_URL is not None and FILTER_URL not in entry.get("url", ""):
            return (dt, None)
        # Filter by model name substring if FILTER_MODEL env var is set
        if FILTER_MODEL is not None and FILTER_MODEL not in entry.get("model", ""):
            return (dt, None)
        if start and (dt < start or dt > end):
            return (dt, None)
        provider = entry.get("api_provider", "openai")
        usage = entry.get("usage", {})
        parsed = parse_usage(usage, provider)
        # Entry-level enrichment (ai_cost plugin): cost_estimate always present
        # when active; cost seeded only when provider reports one. Null-tolerant:
        # some legacy entries carry "cost": null.
        entry_cost = entry.get("cost") or 0.0
        # Provider cost may be a dict (hyper.charm.land reports
        # {"usd": …, "hypercredits": …}) — split it into currency + credits.
        raw_cost = parsed["cost"] or entry_cost
        hc = 0.0
        if isinstance(raw_cost, dict):
            hc = float(raw_cost.get("hypercredits") or 0.0)
            raw_cost = raw_cost.get("usd") or 0.0
        return (dt, {
            "ts": entry["ts"],
            "url": entry.get("url", ""),
            "model": entry.get("model", ""),
            "session": entry.get("session", ""),
            "prompt": parsed["prompt"],
            "completion": parsed["completion"],
            "elapsed": entry.get("elapsed", 0),
            "cache_read": parsed["cache_read"],
            "cache_miss": parsed["cache_miss"],
            "cache_write": parsed["cache_write"],
            "cost": float(raw_cost),
            "hc": hc,
            "est": float(entry.get("cost_estimate") or 0.0),
        })
    except (json.JSONDecodeError, KeyError, ValueError):
        return None


def _iter_lines_reverse(filepath: Path, chunk_size: int = 1 << 20):
    """Yield a file's lines bottom-up, reading only one chunk at a time.

    Avoids read_text().splitlines(), which holds the whole log (plus a copy of
    every line) in memory — the reason this script used to peak at hundreds of
    MB on a multi-tens-of-MB stats log.
    """
    with open(filepath, "rb") as f:
        f.seek(0, os.SEEK_END)
        pos = f.tell()
        tail = b""
        while pos > 0:
            step = min(chunk_size, pos)
            pos -= step
            f.seek(pos)
            block = f.read(step) + tail
            parts = block.split(b"\n")
            tail = parts.pop(0)  # partial line, completed by the next chunk
            for raw in reversed(parts):
                yield raw.decode("utf-8", "replace")
        if tail:
            yield tail.decode("utf-8", "replace")


def iter_stats(filepath: Path, start: datetime | None, end: datetime | None):
    """Yield stats entries from a stats.log within the time range.

    Streams the file instead of loading it whole, so peak memory stays
    independent of the log size. In reverse mode it reads bottom-up and stops
    at the first entry before start (the log is time-sorted ascending, so
    newer entries are at the tail), yielding newest first — callers that need
    ascending order reverse the (small) list they collect. Set FULL=1 to read
    the entire file ascending (all entries, no early exit).
    """
    reverse = start is not None and not os.environ.get("FULL")

    if reverse:
        for line in _iter_lines_reverse(filepath):
            parsed = _parse_line(line, start, end)
            if parsed is None:
                continue
            dt, entry = parsed
            if dt < start:
                break
            if entry:
                yield entry
        return

    with open(filepath, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            parsed = _parse_line(line.rstrip("\n"), start, end)
            if not parsed:
                continue
            entry = parsed[1]
            if entry:
                yield entry


def parse_stats(filepath: Path, start: datetime | None, end: datetime | None) -> List[Dict]:
    """Parse a stats.log file, return entries within time range (buffered)."""
    return list(iter_stats(filepath, start, end))


def parse_central_stats(filepath: Path, start: datetime | None, end: datetime | None) -> List[Dict]:
    """Parse central_stats.log, return entries within time range."""
    if not filepath.exists():
        return []
    return parse_stats(filepath, start, end)


def env_flag(name: str) -> bool:
    """Truthy env check: unset/empty/0/false/no/off = off."""
    return os.environ.get(name, "").strip().lower() not in ("", "0", "false", "no", "off")


def print_session_growth(entries: List[Dict]) -> None:
    """Opt-in (SESSION_DELTA=1): avg context growth per request within sessions.

    Context size of one request = miss + read + write (Anthropic "prompt" in the
    summary excludes cache-write tokens). Growth = delta between consecutive
    requests in a session, decomposed per field:
      read  ~= cached prefix billed at cheap read price (grows ~ by prev total)
      write ~= new content written to cache this request
      miss  ~= new content billed at full input price (spikes on cache expiry
               and after compaction, when the whole prefix is a miss)
      output: request N's output becomes part of request N+1's context
    Net avg includes drops (compaction, negative deltas); gross counts positives.
    """
    by_session: Dict[str, List[Dict]] = defaultdict(list)
    skipped = 0
    for e in entries:
        if e["model"] == "test-model":
            continue
        sid = e.get("session")
        if not sid:
            skipped += 1
            continue
        by_session[sid].append(e)

    pairs = 0
    net_sum = 0
    gross_sum = 0
    gross_n = 0
    drop_n = 0
    drop_sum = 0
    fdelta = {"miss": 0, "read": 0, "write": 0}
    n_req = 0
    level = {"miss": 0, "read": 0, "write": 0, "out": 0}
    rows = []
    for sid, ents in by_session.items():
        ents.sort(key=lambda e: e.get("ts", ""))  # stable: ties keep log order
        miss = [e.get("cache_miss", 0) for e in ents]
        read = [e.get("cache_read", 0) for e in ents]
        write = [e.get("cache_write", 0) for e in ents]
        ctx = [m + r + w for m, r, w in zip(miss, read, write)]
        n_req += len(ents)
        level["miss"] += sum(miss)
        level["read"] += sum(read)
        level["write"] += sum(write)
        level["out"] += sum(e["completion"] for e in ents)
        deltas = [b - a for a, b in zip(ctx, ctx[1:])]
        if not deltas:
            continue
        pos = [d for d in deltas if d > 0]
        rows.append({
            "sid": sid[:8],
            "req": len(ents),
            "net": sum(deltas) / len(deltas),
            "gross": sum(pos) / len(pos) if pos else 0.0,
            "first": ctx[0],
            "last": ctx[-1],
        })
        for i, d in enumerate(deltas, start=1):
            pairs += 1
            net_sum += d
            if d > 0:
                gross_sum += d
                gross_n += 1
            else:
                drop_n += 1
                drop_sum += d
            fdelta["miss"] += miss[i] - miss[i - 1]
            fdelta["read"] += read[i] - read[i - 1]
            fdelta["write"] += write[i] - write[i - 1]

    print("\nSESSION CONTEXT GROWTH (opt-in: SESSION_DELTA=1)")
    if skipped:
        print(f"    Skipped: {skipped} entries without session field")
    if not pairs:
        print("    No multi-request sessions found in range.")
        return
    drop_info = f", {drop_n} drops avg {-drop_sum / drop_n:,.0f} tok" if drop_n else ""
    print(f"    Sessions: {len(rows)} ({pairs:,} pairs{drop_info})")
    print(f"    Avg/Req: miss={level['miss'] / n_req:,.0f} read={level['read'] / n_req:,.0f}"
          f" write={level['write'] / n_req:,.0f} output={level['out'] / n_req:,.0f} tok")
    gross = f"{gross_sum / gross_n:+,.0f}" if gross_n else "n/a"
    print(f"    Avg Delta/Req: {net_sum / pairs:+,.0f} net | {gross} gross (drops excluded)")
    print(f"      by field: miss={fdelta['miss'] / pairs:+,.0f}"
          f" read={fdelta['read'] / pairs:+,.0f} write={fdelta['write'] / pairs:+,.0f} tok")
    rows.sort(key=lambda r: r["req"], reverse=True)
    shown = rows[:10]
    print(f"    Per-session (top {len(shown)} by requests):")
    for r in shown:
        print(f"      {r['sid']} req={r['req']:<4} net={r['net']:+,.0f} gross={r['gross']:+,.0f}"
              f" ctx {r['first']:,}->{r['last']:,}")
    if len(rows) > len(shown):
        print(f"      ... {len(rows) - len(shown)} more sessions")


def _new_billed():
    """Empty per-model aggregate for billed-entry subsets (BUDGET projection)."""
    return {"n": 0, "p": 0, "c": 0, "cr": 0, "cm": 0, "cost": 0.0}


def main():
    import sys
    args = sys.argv[1:]

    # Handle manual cache commands
    if "clear-cache" in args or "--clear-cache" in args:
        clear_cache()
        print("Cache cleared.")
        sys.exit(0)
    elif "--help" in args or "-h" in args or "help" in args:
        print("Usage:")
        print("  ai_usage.py [today|yesterday|24h|week|month|year]         # Time period")
        print("  ai_usage.py hours <N> | days <N> | minutes <N>           # Custom periods")
        print("  ai_usage.py YYYY-MM-DD YYYY-MM-DD                        # Date range")
        print("  ai_usage.py since YYYY-MM-DD | YYYY-MM-DD               # Since date (to now)")
        print("  ai_usage.py update         # Scan all dirs below, update cache")
        print("  ai_usage.py clear-cache    # Delete cache")
        print("  LOCAL=1 ALL=1 ai_usage.py ...  # All cached dirs (ignore cwd filter)")
        print("  STATS_FILE=<path> ai_usage.py ...  # Read exactly that stats.log")
        print("  SESSION_DELTA=1 ai_usage.py ...  # Add per-session avg context growth/req")
        print("  BUDGET=100 ai_usage.py ...       # Project per-model usage a $100 budget buys")
        sys.exit(0)
    elif "update" in args or "--update" in args:
        # Update cache: scan filesystem, add new dirs, remove invalid
        update_cache()
        sys.exit(0)

    # Parse time range
    if len(args) >= 2 and args[0] in ("hours", "days", "minutes"):
        try:
            if args[0] == "hours":
                # Support hours:minutes format (e.g., "4:20" = 4h 20m)
                if ':' in args[1]:
                    parts = args[1].split(':')
                    delta = timedelta(hours=int(parts[0]), minutes=int(parts[1]))
                    label = f"last {parts[0]}h {parts[1]}m"
                else:
                    delta = timedelta(hours=int(args[1]))
                    label = f"last {args[1]} hours"
            elif args[0] == "days":
                delta = timedelta(days=int(args[1]))
                label = f"last {args[1]} days"
            else:
                delta = timedelta(minutes=int(args[1]))
                label = f"last {args[1]} minutes"
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            start = now - delta
            end = now
        except ValueError:
            print(f"Error: Invalid number '{args[1]}'")
            sys.exit(1)
    elif len(args) >= 1 and ((args[0] == "since" and len(args) >= 2) or (len(args) == 1 and "-" in args[0])):
        # "since YYYY-MM-DD" or bare "YYYY-MM-DD" = from that date to now
        date_arg = args[1] if args[0] == "since" else args[0]
        try:
            start = datetime.strptime(date_arg, "%Y-%m-%d")
            end = (datetime.now(timezone.utc) + _get_tz_offset()).replace(tzinfo=None)
            label = f"since {date_arg}"
        except ValueError:
            print("Error: Invalid date format. Use YYYY-MM-DD")
            sys.exit(1)
    elif len(args) >= 2 and "-" in args[0]:
        try:
            start = datetime.strptime(args[0], "%Y-%m-%d")
            end = datetime.strptime(args[1], "%Y-%m-%d").replace(hour=23, minute=59, second=59)
            label = f"{args[0]} to {args[1]}"
        except ValueError:
            print("Error: Invalid date format. Use YYYY-MM-DD")
            sys.exit(1)
    else:
        period = args[0] if args else "24h"
        start, end = get_time_range(period)
        if not start:
            print(f"Error: Unknown period '{period}'")
            print("Usage: ai_usage.py [today|yesterday|24h|week|month|year|minutes <N>|hours <N>|days <N>|<start_date> <end_date>]")
            sys.exit(1)
        label = period

    # Find and parse stats files
    # STATS_FILE=<path> uses exactly that file (or <dir>/.aicoder/stats.log),
    # bypassing the cache, the cwd filter and the central log.
    stats_file_env = (os.environ.get("STATS_FILE") or "").strip()
    # Entries are streamed, not buffered: only the aggregation state stays in
    # memory (the stats log itself can be tens of MB).
    if stats_file_env:
        target = Path(stats_file_env).expanduser()
        if target.is_dir():
            target = target / ".aicoder" / "stats.log"
        if not target.exists():
            print(f"STATS_FILE not found: {target}")
            sys.exit(0)
        entries = iter_stats(target, start, end)
        _empty_msg = f"No requests found for: {label}"
    elif os.environ.get("LOCAL"):
        files = find_stats_files()
        if not files:
            print("No .aicoder/stats.log files found.")
            sys.exit(0)
        entries = chain.from_iterable(iter_stats(f, start, end) for f in files)
        _empty_msg = f"No requests found for: {label}"
    else:
        central_path = Path.home() / ".aicoder" / "central_stats.log"
        print(f"Using central log: {central_path}")
        if not central_path.exists():
            entries = iter(())
        else:
            entries = iter_stats(central_path, start, end)
        _empty_msg = f"No requests found in central log for: {label}"

    # Peek so an empty range still exits cleanly without buffering everything
    first = next(entries, None)
    if first is None:
        print(_empty_msg)
        sys.exit(0)
    entries = chain((first,), entries)
    if env_flag("SESSION_DELTA"):
        entries = list(entries)  # per-session growth needs a second pass
        if start is not None and not os.environ.get("FULL"):
            entries.reverse()  # reverse mode yields newest first

    # Aggregate: url -> model -> stats ("rc" = real-cost subset, "ec" = est-only
    # subset; used by the BUDGET projection so priceless entries can't dilute it)
    agg: dict[str, dict[str, dict]] = defaultdict(lambda: defaultdict(lambda: {
        "n": 0, "p": 0, "c": 0, "t": 0.0, "cr": 0, "cm": 0, "cost": 0.0, "est": 0.0,
        "hc": 0.0,
        "rc": _new_billed(), "ec": _new_billed(),
    }))
    for e in entries:
        if e["model"] == "test-model":
            continue
        d = agg[e["url"]][e["model"]]
        d["n"] += 1
        d["p"] += e["prompt"]
        d["c"] += e["completion"]
        d["t"] += e["elapsed"]
        d["cr"] += e.get("cache_read", 0)
        d["cm"] += e.get("cache_miss", 0)
        cost = e.get("cost", 0.0)
        if isinstance(cost, dict):
            cost = cost.get("usd", 0.0)
        d["cost"] += cost
        d["est"] += e["est"]
        d["hc"] += e["hc"]
        sub, price = None, 0.0
        if cost > 0:
            sub, price = d["rc"], cost
        elif e["est"] > 0:
            sub, price = d["ec"], e["est"]
        if sub is not None:
            sub["n"] += 1
            sub["p"] += e["prompt"]
            sub["c"] += e["completion"]
            sub["cr"] += e.get("cache_read", 0)
            sub["cm"] += e.get("cache_miss", 0)
            sub["cost"] += price

    # Optional BUDGET=<usd> projection (per model)
    budget = 0.0
    budget_raw = os.environ.get("BUDGET", "").strip()
    if budget_raw:
        try:
            budget = float(budget_raw)
            if budget <= 0:
                raise ValueError
        except ValueError:
            print(f"Warning: invalid BUDGET '{budget_raw}', ignoring", file=sys.stderr)
            budget = 0.0

    # Report
    print(f"\n{'='*60}")
    print(f"  AI Usage Report: {label}")
    print(f"{'='*60}")
    if start and end:
        tz_name = os.environ.get("TZ", "UTC")
        now = (datetime.now(timezone.utc) + _get_tz_offset()).replace(tzinfo=None)
        print(f"  Now:      {now.strftime('%Y-%m-%d %H:%M:%S')} (TZ={tz_name})")
        print(f"  Range:    {start.strftime('%Y-%m-%d %H:%M:%S')} → {end.strftime('%Y-%m-%d %H:%M:%S')}")
        print(f"{'='*60}\n")
    total = {"n": 0, "p": 0, "c": 0, "t": 0.0, "cr": 0, "cm": 0, "cost": 0.0, "est": 0.0,
             "hc": 0.0}

    for url in sorted(agg):
        print(url)
        for model in sorted(agg[url]):
            d = agg[url][model]
            avg = d["t"] / d["n"]
            toks = d["c"]  # output tokens only for generation speed
            tps = toks / d["t"] if d["t"] > 0 else 0
            # Cache percentages per model
            total_input = d['cr'] + d['cm']
            pct_hit = d['cr'] / total_input * 100 if total_input else 0
            pct_miss = d['cm'] / total_input * 100 if total_input else 0
            print(f"    Model: {model}")
            print(f"        Requests:       {d['n']:,}")
            print(f"        Input Tokens:   {d['p']:,}")
            print(f"        Output Tokens:  {d['c']:,}")
            print(f"        Cache Hit:      {d['cr']:,} ({pct_hit:.1f}%)")
            print(f"        Cache Miss:     {d['cm']:,} ({pct_miss:.1f}%)")
            print(f"        Total Time:     {d['t']:.2f}s ({d['t'] / 60:.0f}m)")
            if d["cost"] > 0:
                print(f"        Cost:           ${d['cost']:.6f}")
            if d["est"] > 0:
                diff = ""
                if d["cost"] > 0:
                    diff = f" ({(d['cost'] - d['est']) / d['est'] * 100:+.3f}%)"
                print(f"        Est Cost:       ${d['est']:.6f}{diff}")
            if d["hc"] > 0:
                print(f"        Hyper Credits:  {d['hc']:.4f}")
            print(f"        Avg Req Time:   {avg:.2f}s")
            print(f"        Output tok/s:   {tps:.1f}")
            if budget > 0:
                # Projection from billed entries only: real cost preferred,
                # est-only fallback. Priceless entries would dilute avg
                # cost/request and inflate the projection.
                sub, tag = (d["rc"], "") if d["rc"]["n"] else (d["ec"], " (ESTIMATED COST)")
                if sub["n"] and sub["cost"] > 0:
                    factor = budget / sub["cost"]
                    billed_input = sub["cr"] + sub["cm"]
                    b_hit = sub["cr"] / billed_input * 100 if billed_input else 0
                    b_miss = sub["cm"] / billed_input * 100 if billed_input else 0
                    print(f"\n        Estimates for BUDGET={budget:g}{tag}:")
                    print(f"            Requests:       {sub['n'] * factor:,.0f}")
                    print(f"            Input Tokens:   {sub['p'] * factor:,.0f}")
                    print(f"            Output Tokens:  {sub['c'] * factor:,.0f}")
                    print(f"            Cache Hit:      {sub['cr'] * factor:,.0f} ({b_hit:.1f}%)")
                    print(f"            Cache Miss:     {sub['cm'] * factor:,.0f} ({b_miss:.1f}%)")
            print()
            total["n"] += d["n"]
            total["p"] += d["p"]
            total["c"] += d["c"]
            total["t"] += d["t"]
            total["cr"] += d["cr"]
            total["cm"] += d["cm"]
            total["cost"] += d["cost"]
            total["est"] += d["est"]
            total["hc"] += d["hc"]

    n = total["n"]
    total_input_cache = total['cr'] + total['cm']
    day_secs = (end - start).total_seconds() / 86400 if start and end and end > start else 1
    print("-" * 50)
    print("TOTAL SUMMARY")
    print(f"    Total Requests:      {total['n']:,}")
    print(f"    Total Input Tokens:  {total['p']:,}")
    print(f"    Total Output Tokens: {total['c']:,}")
    pct_hit = total['cr'] / total_input_cache * 100 if total_input_cache else 0
    pct_miss = total['cm'] / total_input_cache * 100 if total_input_cache else 0
    print(f"    Cache Hit:           {total['cr']:,} ({pct_hit:.1f}%)")
    print(f"    Cache Miss:          {total['cm']:,} ({pct_miss:.1f}%)")
    print(f"    Avg Input/Request:   {total['p'] / n:,.0f}")
    print(f"    Avg Output/Request:  {total['c'] / n:,.0f}")
    print(f"    Avg Cache Hit/Req:   {total['cr'] / n:,.0f}")
    print(f"    Avg Cache Miss/Req:  {total['cm'] / n:,.0f}")
    print(f"    Avg Input/Day:       {total['p'] / day_secs:,.0f}")
    print(f"    Avg Output/Day:      {total['c'] / day_secs:,.0f}")
    print(f"    Avg Cache Hit/Day:   {total['cr'] / day_secs:,.0f}")
    print(f"    Avg Cache Miss/Day:  {total['cm'] / day_secs:,.0f}")
    print(f"    Total Time:          {total['t']:.2f}s ({total['t'] / 60:.0f}m)")
    print(f"    Avg Time/Request:    {total['t'] / n:.2f}s")
    print(f"    Total Output tok/s:  {total['c'] / total['t']:.1f}")
    if total["cost"] > 0:
        print(f"    Total Cost:          ${total['cost']:.6f}")
    if total["est"] > 0:
        print(f"    Total Est Cost:      ${total['est']:.6f}")
    if total["hc"] > 0:
        print(f"    Total Hyper Credits: {total['hc']:.4f}")
    if total["cost"] > 0 or total["est"] > 0:
        print()
    if env_flag("SESSION_DELTA"):
        print_session_growth(entries)


if __name__ == "__main__":
    main()
