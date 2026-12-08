"""Do existing Kubernetes linters detect the faults of the real fix commits (RQ2)?

For every Kubernetes commit of results/real_fixes_candidates.json, the descriptors of its deployment
unit are downloaded at the parent commit (faulty version) and at the commit (fixed version), as in
real_fixes.py, joined into one multi-document file per version, and analyzed with kubeconform,
kube-linter, kube-score, and Checkov with their default rule sets.

Two criteria are reported for every tool and commit:
  strict   a check that relates to the category of the fault (the checks that detected the category
           on the minimal applications of linters.py, listed in CHECKS) is reported on the faulty
           version and on fewer objects of the fixed version, the same criterion as for MicrOWL;
  lenient  any finding of the tool reported on the faulty version disappears in the fixed version.
           The lenient criterion over-counts: a fix commit often changes other fields as well. Every
           lenient-only detection is listed in the output for manual inspection.
None of the four tools analyzes Docker Compose files, so the Compose commits are not analyzed.

Downloaded files are only parsed; nothing from the repositories is executed.

Usage: python real_fixes_linters.py <download_dir> <checkov_executable>
"""
import json
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

import yaml

import real_fixes
from microwl_lib import ROOT

CHECKOV = sys.argv[2] if len(sys.argv) > 2 else "checkov"
# Category -> checks that detected it on the minimal applications (results/linters.json).
# Checks marked generic report the fault without relating it to its cause (circle in the paper).
CHECKS = {
    "kube-linter": {"M11": {"latest-tag"}, "M12": {"dangling-service"},
                    "M14": {"liveness-port", "readiness-port", "startup-port"},
                    "M16": {"unset-memory-requirements"}},
    "kube-score": {"M5": {"deployment-replicas"}, "M11": {"container-image-tag"},
                   "M12": {"service-targets-pod"}, "M16": {"container-resources"},
                   # checks that the backend names an existing Service, but not its port: it did not detect
                   # the wrong port of the minimal application, but it does detect the wrong names of the
                   # fix commits (found through the lenient criterion and checked manually)
                   "M13": {"ingress-targets-service"}},
    "checkov": {"M7": {"CKV_K8S_26"}, "M11": {"CKV_K8S_14"}, "M16": {"CKV_K8S_13"}},
    "kubeconform": {},
}


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def joined(paths, out):
    """Write the YAML documents of the unit into one file; unparsable files are skipped."""
    docs = []
    for p in paths:
        try:
            text = p.read_text(errors="replace")
            if any(d is not None for d in yaml.safe_load_all(text)):
                docs.append(text.strip())
        except Exception:
            continue
    out.write_text("\n---\n".join(docs) + "\n")
    return out


def kubeconform(f):
    try:
        res = json.loads(run(["kubeconform", "-strict", "-summary", "-output", "json", str(f)]).stdout).get("resources", [])
    except json.JSONDecodeError:
        return Counter()
    return Counter((r.get("kind"), (r.get("msg") or "")[:60]) for r in res
                   if r.get("status") not in ("statusValid", "valid", "statusSkipped"))


def kubelinter(f):
    try:
        reps = json.loads(run(["kube-linter", "lint", "--format", "json", str(f)]).stdout).get("Reports") or []
    except json.JSONDecodeError:
        return Counter()
    return Counter((r["Check"], r.get("Object", {}).get("K8sObject", {}).get("Name", "")) for r in reps)


def kubescore(f):
    found = Counter()
    try:
        for obj in json.loads(run(["kube-score", "score", "--output-format", "json", str(f)]).stdout):
            for chk in obj.get("checks", []):
                if chk.get("grade", 10) < 10 and not chk.get("skipped"):
                    found[(chk["check"]["id"], obj["object_name"])] += 1
    except (json.JSONDecodeError, TypeError):
        pass
    return found


def checkov(f):
    try:
        data = json.loads(run([CHECKOV, "-f", str(f), "--framework", "kubernetes", "-o", "json", "--quiet",
                               "--compact"]).stdout)
    except json.JSONDecodeError:
        return Counter()
    found = Counter()
    for d in data if isinstance(data, list) else [data]:
        for r in (d.get("results") or {}).get("failed_checks", []):
            found[(r["check_id"], r.get("resource"))] += 1
    return found


TOOLS = {"kubeconform": kubeconform, "kube-linter": kubelinter, "kube-score": kubescore, "checkov": checkov}


def main():
    cands = [c for c in json.load(open(ROOT / "results" / "real_fixes_candidates.json"))
             if c["platform"] == "kubernetes" and not c.get("excluded")]
    micro = {r["sha"]: r for r in json.load(open(ROOT / "results" / "real_fixes.json"))["commits"]}
    tmp = Path(tempfile.mkdtemp())
    rows = []
    for i, c in enumerate(cands):
        cat = c["category"].split("/")[0]
        before = joined(real_fixes.fetch_unit(c["repo"], c["parent"], c["dir"], c["files"], c["platform"],
                                              c.get("recursive", False)), tmp / f"{i}_before.yaml")
        after = joined(real_fixes.fetch_unit(c["repo"], c["sha"], c["dir"], c["files"], c["platform"],
                                             c.get("recursive", False)), tmp / f"{i}_after.yaml")
        if not before.read_text().strip():  # repository deleted or renamed since the commits were collected
            rows.append(dict(repo=c["repo"], sha=c["sha"], category=cat, source=c.get("source", "targeted search"),
                             unavailable=True))
            print(json.dumps(rows[-1]), flush=True)
            continue
        row = dict(repo=c["repo"], sha=c["sha"], category=cat, source=c.get("source", "targeted search"),
                   microwl=micro[c["sha"]]["outcome"], microwl_reported=bool(micro[c["sha"]].get("flagged_before")))
        for tool, fn in TOOLS.items():
            fb, fa = fn(before), fn(after)
            rel = CHECKS[tool].get(cat, set())
            nb = sum(n for (chk, _), n in fb.items() if chk in rel)
            na = sum(n for (chk, _), n in fa.items() if chk in rel)
            gone = sorted({chk for (chk, obj) in fb if (chk, obj) not in fa})
            row[tool] = dict(strict=nb > 0 and na < nb, reported=nb > 0, lenient=bool(gone), disappeared=gone)
        rows.append(row)
        print(json.dumps({k: (v if not isinstance(v, dict) else {x: v[x] for x in ("strict", "lenient")})
                          for k, v in row.items()}), flush=True)
    summary = {}
    for src in sorted({r["source"] for r in rows}):
        sub = [r for r in rows if r["source"] == src and not r.get("unavailable")]
        summary[src] = dict(
            n=len(sub), unavailable=sum(1 for r in rows if r["source"] == src and r.get("unavailable")),
            microwl_reported=sum(r["microwl_reported"] for r in sub),
            microwl_detected=sum(r["microwl"] == "detected" for r in sub),
            tools={t: dict(reported=sum(r[t]["reported"] for r in sub), strict=sum(r[t]["strict"] for r in sub),
                           lenient=sum(r[t]["lenient"] for r in sub),
                           strict_by_category=dict(Counter(r["category"] for r in sub if r[t]["strict"])))
                   for t in TOOLS},
            any_tool_strict=sum(any(r[t]["strict"] for t in TOOLS) for r in sub),
            microwl_only=sum(r["microwl"] == "detected" and not any(r[t]["strict"] for t in TOOLS) for r in sub),
            tools_only=sum(r["microwl"] != "detected" and any(r[t]["strict"] for t in TOOLS) for r in sub))
    with open(ROOT / "results" / "real_fixes_linters.json", "w") as f:
        json.dump(dict(summary=summary, commits=rows), f, indent=1)
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
