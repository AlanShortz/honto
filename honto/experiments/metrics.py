"""Run metrics from a Claude Code `-p --output-format stream-json --verbose` transcript: calls, context, tokens,
turns, duration and the cost the CLI reports. Another provider brings its own summariser (see providers.py)."""
import json


def summarize(lines):
    usage = {"input_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, "output_tokens": 0}
    first_ctx, peak_ctx, calls, compactions, tool_calls, seen = None, 0, 0, 0, 0, set()
    result = {}
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict):
            continue
        if e.get("type") == "system" and e.get("subtype") == "compact_boundary":
            compactions += 1
        if e.get("type") == "result":
            result = e
        m = e.get("message") or {}
        if e.get("type") == "assistant" and isinstance(m, dict) and m.get("usage") and m.get("id") not in seen:
            seen.add(m.get("id"))
            u = m["usage"]
            calls += 1
            for k in usage:
                usage[k] += u.get(k, 0) or 0
            ctx = sum((u.get(k, 0) or 0) for k in ("input_tokens", "cache_read_input_tokens",
                                                     "cache_creation_input_tokens"))
            first_ctx = ctx if first_ctx is None else first_ctx
            peak_ctx = max(peak_ctx, ctx)
            tool_calls += sum(1 for b in m.get("content", []) if isinstance(b, dict) and b.get("type") == "tool_use")
    if result.get("usage"):   # the result event carries authoritative totals; streamed deltas undercount output
        usage = {k: result["usage"].get(k, 0) for k in usage}
    return {
        "calls": calls, "tool_calls": tool_calls, "compactions": compactions,
        "first_ctx": first_ctx, "peak_ctx": peak_ctx, "usage": usage,
        "duration_ms": result.get("duration_ms"), "num_turns": result.get("num_turns"),
        "reported_cost_usd": result.get("total_cost_usd"), "is_error": result.get("is_error"),
        "final_text": (result.get("result") or "")[-2000:],
    }


def summarize_file(path):
    with open(path, errors="replace") as fh:
        return summarize(fh)
