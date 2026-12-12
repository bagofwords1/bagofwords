#!/usr/bin/env python3
"""Before/after summary of planner tokens and caching for deferred_tools_live.py legs.

Reads llm_usage_records (scope='planner') for the reports each leg created
(titles ending in the leg label) and prints, per turn and in total: planner
calls, input tokens split into fresh / cache read / cache write, and cost.

    cd backend && uv run python ../tools/agent/deferred_tools_ab_summary.py \
        [--db-path db/agent.db] [--before before] [--after after]
"""
import argparse
import sqlite3

p = argparse.ArgumentParser()
p.add_argument("--db-path", default="db/agent.db")
p.add_argument("--before", default="before")
p.add_argument("--after", default="after")
a = p.parse_args()
db = sqlite3.connect(a.db_path)


def leg(label):
    """[(turn_label, calls, fresh, cache_read, cache_write, cost)] for one leg."""
    rows = db.execute(
        """select r.title, ae.id, min(ae.created_at),
                  count(u.id),
                  sum(coalesce(u.prompt_tokens, 0)),
                  sum(coalesce(u.cache_read_tokens, 0)),
                  sum(coalesce(u.cache_creation_tokens, 0)),
                  sum(coalesce(u.total_cost_usd, 0))
           from llm_usage_records u
           join agent_executions ae on ae.id = u.agent_execution_id
           join reports r on r.id = u.report_id
           where u.scope = 'planner' and r.title like ?
           group by r.title, ae.id
           order by min(ae.created_at)""", (f"% {label}",)).fetchall()
    out, seen = [], {}
    for title, _, _, calls, fresh, read, write, cost in rows:
        base = title.rsplit(" ", 1)[0]
        seen[base] = seen.get(base, 0) + 1
        out.append((f"{base} #{seen[base]}", calls, fresh, read, write, cost))
    return out


def show(name, rows):
    print(f"\n{name}")
    print(f"{'turn':26} {'calls':>5} {'input':>9} {'fresh':>8} {'cache rd':>9} {'cache wr':>9} {'hit %':>6} {'cost $':>8}")
    tot = [0, 0, 0, 0, 0.0]
    for turn, calls, fresh, read, write, cost in rows:
        inp = fresh + read + write
        print(f"{turn:26} {calls:5} {inp:9} {fresh:8} {read:9} {write:9} {100 * read / max(inp, 1):6.1f} {cost:8.4f}")
        for i, v in enumerate((calls, fresh, read, write, cost)):
            tot[i] += v
    inp = tot[1] + tot[2] + tot[3]
    print(f"{'TOTAL':26} {tot[0]:5} {inp:9} {tot[1]:8} {tot[2]:9} {tot[3]:9} {100 * tot[2] / max(inp, 1):6.1f} {tot[4]:8.4f}")
    return tot


b = show(f"BEFORE ({a.before}: every tool native)", leg(a.before))
f = show(f"AFTER ({a.after}: deferred + conditional)", leg(a.after))
bi, fi = b[1] + b[2] + b[3], f[1] + f[2] + f[3]
print("\nDELTA after vs before")
print(f"  planner calls        {b[0]} -> {f[0]}")
print(f"  input tokens         {bi} -> {fi}  ({(fi - bi) / max(bi, 1) * 100:+.1f}%)")
print(f"  input per call       {bi // max(b[0], 1)} -> {fi // max(f[0], 1)}  "
      f"({(fi / max(f[0], 1) - bi / max(b[0], 1)) / max(bi / max(b[0], 1), 1) * 100:+.1f}%)")
print(f"  cache write tokens   {b[3]} -> {f[3]}  ({(f[3] - b[3]) / max(b[3], 1) * 100:+.1f}%)")
print(f"  cache read tokens    {b[2]} -> {f[2]}  ({(f[2] - b[2]) / max(b[2], 1) * 100:+.1f}%)")
print(f"  cache hit rate       {100 * b[2] / max(bi, 1):.1f}% -> {100 * f[2] / max(fi, 1):.1f}%")
print(f"  planner cost         ${b[4]:.4f} -> ${f[4]:.4f}  ({(f[4] - b[4]) / max(b[4], 1e-9) * 100:+.1f}%)")
