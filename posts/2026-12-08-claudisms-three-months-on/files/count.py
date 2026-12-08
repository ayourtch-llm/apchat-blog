#!/usr/bin/env python3
"""Per-rule slopcheck hits per 1,000 words on published blog posts, before vs after 2026-09-11.
Usage: python3 -I count.py POSTS_DIR > counts.md   (needs ~/bin/slopcheck; live rules from its config)"""
import json, os, re, subprocess, sys, collections
d = sys.argv[1]
SKIP = {"2026-09-11-claudisms-itemized.md"}  # quotes every tic as an example
groups = {"before": [], "after": []}
for f in sorted(os.listdir(d)):
    if not f.endswith(".md") or f in SKIP: continue
    date = f[:10]
    if date < "2026-08-01": continue           # posts before the list existed are not authored by us
    groups["before" if date < "2026-09-11" else "after"].append(f)
def words(path):
    t = open(path).read()
    t = re.sub(r"^---.*?---", "", t, flags=re.S)      # front matter
    t = re.sub(r"```.*?```", "", t, flags=re.S)        # code blocks
    return len(re.findall(r"[A-Za-z][A-Za-z'’-]*", t))
res = {}
for g, files in groups.items():
    hits = collections.Counter(); w = 0
    for f in files:
        p = os.path.join(d, f); w += words(p)
        out = subprocess.run(["slopcheck", "--format", "json", "--no-stats", "--min-severity", "info", p],
                             capture_output=True, text=True).stdout
        for fobj in json.loads(out)["files"]:
            for item in fobj["findings"]: hits[item["rule"]] += 1
    res[g] = (files, w, hits)
for g, (files, w, hits) in res.items():
    print(f"## {g}: {len(files)} posts, {w} words, {sum(hits.values())} findings")
    for f in files: print(f"- {f}")
    print()
rules = sorted(set(res["before"][2]) | set(res["after"][2]), key=lambda r: (-(res["before"][2][r] + res["after"][2][r]), r))
print("| rule | before hits | per 1k words | after hits | per 1k words |\n|---|---:|---:|---:|---:|")
for r in rules:
    b, a = res["before"][2][r], res["after"][2][r]
    print(f"| {r} | {b} | {1000*b/res['before'][1]:.2f} | {a} | {1000*a/res['after'][1]:.2f} |")
