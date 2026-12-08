"""Reverse experiment for RQ2: the tools and MicrOWL on fixes outside MicrOWL's fault categories.

Input: results/real_fixes_coverage.json, the 100 fix commits returned by generic searches and labeled by
fault type. For every Kubernetes commit whose label is not one of MicrOWL's categories (M1-M16), the YAML
files changed by the commit are downloaded at the parent (faulty version) and at the commit (fixed
version) with the GitHub API. kubeconform, KubeLinter, kube-score, Checkov, Polaris, Kubescape, and the
Kyverno and Gatekeeper libraries (as configured in real_fixes_linters.py and policy_tools.py) and the
MicrOWL hybrid validator are run on both versions.

The fault types of this sample are not tied to particular checks, so the lenient differential criterion
is used for every detector: a fix counts as detected when some finding (check or constraint, object)
reported on the faulty version is no longer reported on the fixed version. This criterion also counts
findings that disappear because an object was renamed or removed, so the counts are upper bounds. Every
disappeared finding is recorded for inspection. Compose commits are listed but only MicrOWL analyzes them.

Usage: python reverse_fixes.py <download_dir> <checkov> <kyverno_policies_dir> <gatekeeper_dir> [--reuse]
With --reuse, commits already in results/reverse_fixes.json (same commit and platform) are not run again;
this is used after the labels of the sample change (results/rating/resolution.csv).
Writes results/reverse_fixes.json. Downloaded files are only parsed; nothing is executed.
"""
import json
import sys
import tempfile
from collections import Counter
from pathlib import Path

DL_DIR, CHECKOV, KYV, GK = sys.argv[1:5]
sys.argv = [sys.argv[0], DL_DIR, CHECKOV, KYV, GK]  # positions read by the imported modules

import microwl_lib  # noqa: E402
import policy_tools  # noqa: E402
import real_fixes  # noqa: E402
import real_fixes_linters as rfl  # noqa: E402
from microwl_lib import ROOT, hybrid_validate  # noqa: E402

policy_tools.KYVERNO_DIR, policy_tools.GATOR_DIR = Path(KYV), Path(GK)
rfl.CHECKOV = CHECKOV
TOOLS = {**rfl.TOOLS, **policy_tools.TOOLS}
YAML = (".yaml", ".yml")


def changed_files(repo, sha):
    c = real_fixes.gh(f"repos/{repo}/commits/{sha}")
    if not c:
        return None, []
    return c["parents"][0]["sha"], [f["filename"] for f in c.get("files", []) if f["filename"].endswith(YAML)]


def fetch(repo, ref, files):
    base = real_fixes.DL / repo.replace("/", "__") / ref
    out = []
    for p in files:
        local = base / p
        if not local.exists():
            data = real_fixes.gh(f"repos/{repo}/contents/{p}?ref={ref}", raw=True)
            if data is None:  # added or removed by the commit
                continue
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_bytes(data)
        out.append(local)
    return out


def microwl(paths, platform, source, tmp):
    try:
        cfgs = real_fixes.translate(paths, platform, source)
    except Exception as e:  # unparsable descriptors
        return None, str(e)[:120]
    if not cfgs:
        return set(), None
    try:
        hybrid_validate(cfgs, tmp)
    except Exception as e:
        return None, str(e)[:120]
    return {(r, k.split("::")[-1]) for k, rs in microwl_lib.HYBRID_RULES.items() for r in rs}, None


def main():
    sample = json.load(open(ROOT / "results" / "real_fixes_coverage.json"))
    out = [c for c in sample if not c["label"].startswith("M")]
    tmp = Path(tempfile.mkdtemp())
    rows = []
    old = {}
    if "--reuse" in sys.argv and (ROOT / "results" / "reverse_fixes.json").exists():
        old = {(r["sha"], r["platform"]): r for r in json.load(open(ROOT / "results" / "reverse_fixes.json"))["commits"]}
    for i, c in enumerate(out):
        row = dict(repo=c["repo"], sha=c["sha"], platform=c["platform"], label=c["label"])
        if (c["sha"], c["platform"]) in old:
            rows.append({**old[(c["sha"], c["platform"])], "label": c["label"]})
            continue
        parent, files = changed_files(c["repo"], c["sha"])
        if parent is None or not files:
            rows.append(dict(row, unavailable=True))
            continue
        before, after = fetch(c["repo"], parent, files), fetch(c["repo"], c["sha"], files)
        mb, eb = microwl(before, c["platform"], f"{c['repo']}@parent", tmp)
        ma, ea = microwl(after, c["platform"], f"{c['repo']}@fix", tmp)
        gone = sorted("|".join(x) for x in (mb or set()) - (ma or set()))
        row["microwl"] = dict(lenient=bool(gone), disappeared=gone, error=eb or ea)
        if c["platform"] == "kubernetes":
            fb = rfl.joined(before, tmp / f"{i}_before.yaml")
            fa = rfl.joined(after, tmp / f"{i}_after.yaml")
            for tool, fn in TOOLS.items():
                b, a = fn(fb), fn(fa)
                gone = sorted({f"{chk}|{obj}" for (chk, obj) in b if (chk, obj) not in a})
                row[tool] = dict(lenient=bool(gone), reported=bool(b), disappeared=gone)
        rows.append(row)
        print(json.dumps({k: (v["lenient"] if isinstance(v, dict) else v) for k, v in row.items()}), flush=True)
    summary = {}
    for platform in ("kubernetes", "compose"):
        sub = [r for r in rows if r["platform"] == platform and not r.get("unavailable")]
        tools = [t for t in ["microwl", *TOOLS] if platform == "kubernetes" or t == "microwl"]
        summary[platform] = dict(
            n=len(sub), unavailable=sum(1 for r in rows if r["platform"] == platform and r.get("unavailable")),
            lenient={t: sum(r[t]["lenient"] for r in sub) for t in tools},
            any_tool=sum(any(r[t]["lenient"] for t in tools if t != "microwl") for r in sub) if len(tools) > 1 else None,
            by_label={t: dict(Counter(r["label"] for r in sub if r[t]["lenient"])) for t in tools})
    json.dump(dict(summary=summary, commits=rows), open(ROOT / "results" / "reverse_fixes.json", "w"), indent=1)
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
