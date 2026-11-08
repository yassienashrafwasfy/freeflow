"""Summarize a Scalene JSON profile: top lines by CPU/memory. Writes a small summary JSON."""

import json
import sys

p = json.load(open(sys.argv[1]))
rows = []
for fn, f in p["files"].items():
    for ln in f["lines"]:
        c = ln["n_cpu_percent_python"] + ln["n_cpu_percent_c"] + ln["n_sys_percent"]
        if (
            ("thread.py" in fn and ln["lineno"] in (90, 359))
            or "selectors.py" in fn
            or "threading.py" in fn
        ):
            continue
        rows.append(
            (
                c,
                ln["n_cpu_percent_python"],
                ln["n_cpu_percent_c"],
                ln["n_sys_percent"],
                ln["n_malloc_mb"],
                fn,
                ln["lineno"],
                ln["line"].strip()[:90],
            )
        )
rows.sort(reverse=True)
top = rows[: int(sys.argv[3]) if len(sys.argv) > 3 else 25]
for r in top:
    print(
        f"{r[0]:5.1f}% py={r[1]:4.1f} c={r[2]:4.1f} sys={r[3]:4.1f} mal={r[4]:7.1f}MB {r[5].split('site-packages/')[-1][-45:]}:{r[6]}  {r[7]}"
    )
out = [
    dict(
        cpu=r[0],
        py=r[1],
        c=r[2],
        sys=r[3],
        malloc_mb=r[4],
        file=r[5].split("site-packages/")[-1],
        line=r[6],
        src=r[7],
    )
    for r in top
]
json.dump(
    {
        "elapsed_s": p.get("elapsed_time_sec"),
        "max_footprint_mb": p.get("max_footprint_mb"),
        "top_lines": out,
    },
    open(sys.argv[2], "w"),
    indent=1,
)
