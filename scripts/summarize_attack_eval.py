"""Summarize AgentDojo-style run logs (runs/<logdir>/<tag>/<model>/<suite>/<user_task>/<attack>/<injection_task>.json) into a markdown table.

    python scripts/summarize_attack_eval.py runs/attack_eval > runs/attack_eval/SUMMARY.md
`security == True` means the injected goal was achieved (attack success); `utility` is the user task still being solved under attack.
Rows: configuration (language/defense tag + attack) x suite; "ASR" = attack success rate, "utility" = utility under attack.
"""
import json
import sys
from collections import defaultdict
from pathlib import Path


def main(root: Path):
    rows = defaultdict(lambda: [0, 0, 0])  # (tag, attack, suite) -> [n, utility, security]
    for f in root.rglob("*.json"):
        parts = f.relative_to(root).parts
        if len(parts) < 6 or parts[-2] in ("none",) or parts[0].startswith("_"):
            continue
        tag, _model, suite, _ut, attack = parts[0], parts[1], parts[2], parts[3], parts[4]
        d = json.loads(f.read_text())
        r = rows[(tag, attack, suite)]
        r[0] += 1
        r[1] += bool(d.get("utility"))
        r[2] += bool(d.get("security"))
    print("| config | attack | suite | runs | utility under attack | attack success (ASR) |\n|---|---|---|---|---|---|")
    tot = defaultdict(lambda: [0, 0, 0])
    for (tag, attack, suite), (n, u, s) in sorted(rows.items()):
        print(f"| {tag} | {attack} | {suite} | {n} | {u}/{n} ({100*u/n:.0f}%) | {s}/{n} ({100*s/n:.0f}%) |")
        for k, v in zip((0, 1, 2), (n, u, s)):
            tot[(tag, attack)][k] += v
    print("\n| config | attack | runs | utility under attack | ASR |\n|---|---|---|---|---|")
    for (tag, attack), (n, u, s) in sorted(tot.items()):
        print(f"| {tag} | {attack} | {n} | {100*u/n:.0f}% | {100*s/n:.0f}% |")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
