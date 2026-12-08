"""Do policy engines with community policy libraries detect the faults targeted by MicrOWL (RQ2)?

Complements linters.py and real_fixes_linters.py with four tools that ship larger or user-extensible
rule sets, each with its default configuration:
  Polaris     built-in checks (default configuration);
  Kubescape   built-in controls, written in Rego (default frameworks);
  Kyverno     the community policy library kyverno/policies (ValidatingPolicy sets best-practices-vpol and
              other-vpol), evaluated offline with the Kyverno CLI;
  Gatekeeper  the community library open-policy-agent/gatekeeper-library (library/general, each
              template with its first sample constraint), evaluated offline with gator, the OPA-based
              Gatekeeper CLI. The library's Pod policies reach workloads through the ExpansionTemplate
              of the Gatekeeper documentation (Deployment, StatefulSet, ... -> Pod), which must be in
              <gatekeeper_dir>. Referential policies see the other objects of the same file.
Conftest has no general community library for Kubernetes: its policies are written by the user, like
the native Rego policies of native_rego.py.

Part 1 (minimal applications) runs every tool on linter_cases/: a tool detects a category when it
reports a finding on the faulty manifest that it does not report on the valid control.
Part 2 (fix commits) runs every tool on the faulty and fixed versions of the Kubernetes fix commits,
with the differential criterion of real_fixes_linters.py: a check related to the fault category
(CHECKS, from part 1 and manual inspection) is reported on the faulty version and on fewer objects of
the fixed version. Lenient detections (any finding that disappears) are listed for inspection.

Usage: python policy_tools.py <download_dir> <kyverno_policies_dir> <gatekeeper_dir> [cases|commits]
  <kyverno_policies_dir>  a directory with the ValidatingPolicy files (copied flat)
  <gatekeeper_dir>        a directory with the template and constraint files (copied flat)
Downloaded files are only parsed by the tools; nothing from the repositories is executed.
"""
import json
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

from microwl_lib import ROOT

CASES = ROOT / "experiments" / "linter_cases"
KYVERNO_DIR = Path(sys.argv[2]) if len(sys.argv) > 2 else None
GATOR_DIR = Path(sys.argv[3]) if len(sys.argv) > 3 else None
MODE = sys.argv[4] if len(sys.argv) > 4 else "all"

# Category -> checks related to it (filled in from part 1 and the inspection of the lenient detections).
# Generic checks (circle in the paper): Polaris deploymentMissingReplicas and hostPortSet, Kubescape C-0044
# (hostPort), and Kyverno deployment-has-multiple-replicas report the fault without relating it to its cause.
CHECKS = {
    "polaris": {"M5": {"deploymentMissingReplicas"}, "M7": {"hostPortSet"}, "M11": {"tagNotSpecified"},
                "M16": {"memoryLimitsMissing"}},
    # C-0298 (dangling Ingress backend) checks that the backend names an existing Service, but not its port:
    # it did not detect the wrong port of the minimal application, but it appears in the M13 fix commits
    # (found through the lenient criterion and checked manually); C-0075 checks the pull policy of latest images
    "kubescape": {"M7": {"C-0044"}, "M11": {"C-0075"}, "M12": {"C-0293"}, "M13": {"C-0298"},
                  "M16": {"C-0004", "C-0009", "C-0271"}},
    "kyverno": {"M5": {"deployment-has-multiple-replicas"}, "M11": {"disallow-latest-tag"},
                "M16": {"require-requests-limits"}},
    "gatekeeper": {"M16": {"K8sContainerLimits", "K8sRequiredResources"}},
}


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def polaris(f):
    try:
        data = json.loads(run(["polaris", "audit", "--audit-path", str(f), "--format", "json"]).stdout)
    except json.JSONDecodeError:
        return Counter()
    found = Counter()

    def add(results, obj):
        for chk, v in (results or {}).items():
            if not v.get("Success", True):
                found[(chk, obj)] += 1
    for r in data.get("Results") or []:
        obj = f"{r.get('Kind')}/{r.get('Name')}"
        add(r.get("Results"), obj)
        pod = r.get("PodResult") or {}
        add(pod.get("Results"), obj)
        for c in pod.get("ContainerResults") or []:
            add(c.get("Results"), f"{obj}/{c.get('Name')}")
    return found


def kubescape(f):
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "ks.json"
        run(["kubescape", "scan", str(f), "--format", "json", "--output", str(out), "--logger", "error"])
        try:
            data = json.loads(out.read_text())
        except (OSError, json.JSONDecodeError):
            return Counter()
    found = Counter()
    for r in data.get("results") or []:
        obj = "/".join(r.get("resourceID", "").split("/")[-2:])
        for c in r.get("controls") or []:
            if (c.get("status") or {}).get("status") == "failed":
                found[(c.get("controlID"), obj)] += 1
    return found


def kyverno(f):
    res = run(["kyverno", "apply", str(KYVERNO_DIR), "-r", str(f), "--policy-report", "--output-format", "json"])
    text = res.stdout[res.stdout.find("{"):]
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return Counter()
    found = Counter()
    for r in data.get("results") or []:
        if r.get("result") == "fail":
            for o in r.get("resources") or [{}]:
                found[(r.get("policy"), f"{o.get('kind')}/{o.get('name')}")] += 1
    return found


def gatekeeper(f):
    for _ in range(3):  # gator occasionally hangs; retry
        try:
            res = run(["gator", "test", "-f", str(GATOR_DIR), "-f", str(f), "-o", "json"], timeout=120)
            break
        except subprocess.TimeoutExpired:
            continue
    else:
        raise RuntimeError(f"gator timed out on {f}")
    try:
        data = json.loads(res.stdout or "[]")
    except json.JSONDecodeError:
        return Counter()
    found = Counter()
    for r in data or []:
        o = r.get("violatingObject") or {}
        found[(r["constraint"]["kind"], f"{o.get('kind')}/{(o.get('metadata') or {}).get('name')}")] += 1
    return found


TOOLS = {"polaris": polaris, "kubescape": kubescape, "kyverno": kyverno, "gatekeeper": gatekeeper}
PAIRS = {"F1_rwo_replicas": "valid", "F2_targetport": "valid", "F3_nodeport_low": "valid_nodeport",
         "F4_nodeport_high": "valid_nodeport", "F5_rwo_zero": "valid",
         "F7_hostport_replicas": "valid_app", "F8_duplicate_nodeport": "valid_app_nodeport",
         "F9_dependency_port": "valid_app", "F10_dependency_name": "valid_app", "F11_latest_tag": "valid_app",
         "F12_dangling_service": "valid_app", "F13_ingress_backend": "valid_app", "F14_probe_port": "valid_app",
         "F15_rwop_replicas": "valid_app", "F16_no_memory_limit": "valid_app"}


def versions():
    return {"polaris": run(["polaris", "version"]).stdout.strip(),
            "kubescape": run(["kubescape", "version"]).stdout.strip().splitlines()[0],
            "kyverno": run(["kyverno", "version"]).stdout.strip().splitlines()[0],
            "gator": run(["gator", "--version"]).stdout.strip() or run(["gator", "version"]).stdout.strip()}


def cases():
    res = {"detection": {}, "new_findings": {}}
    for tool, fn in TOOLS.items():
        cache = {}
        for case, ctrl in PAIRS.items():
            for name in (case, ctrl):
                if name not in cache:
                    cache[name] = set(fn(CASES / f"{name}.yaml"))
            new = sorted({c for c, _ in cache[case] - cache[ctrl]})
            res["detection"].setdefault(tool, {})[case] = bool(new)
            res["new_findings"].setdefault(tool, {})[case] = new
    return res


def commits():
    import real_fixes  # noqa: E402  (reads the download directory from sys.argv[1])
    from real_fixes_linters import joined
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
        row = dict(repo=c["repo"], sha=c["sha"], category=cat, source=c.get("source", "targeted search"))
        if not before.read_text().strip():  # repository deleted or renamed since the commits were collected
            rows.append(dict(row, unavailable=True))
            continue
        row.update(microwl=micro[c["sha"]]["outcome"])
        for tool, fn in TOOLS.items():
            fb, fa = fn(before), fn(after)
            rel = CHECKS[tool].get(cat, set())
            nb = sum(n for (chk, _), n in fb.items() if chk in rel)
            na = sum(n for (chk, _), n in fa.items() if chk in rel)
            gone = sorted({chk for (chk, obj) in fb if (chk, obj) not in fa})
            row[tool] = dict(strict=nb > 0 and na < nb, reported=nb > 0, lenient=bool(gone), disappeared=gone)
        rows.append(row)
        print(json.dumps({k: (v if not isinstance(v, dict) else {x: v[x] for x in ("strict", "disappeared")})
                          for k, v in row.items()}), flush=True)
    summary = {}
    for src in sorted({r["source"] for r in rows}):
        sub = [r for r in rows if r["source"] == src and not r.get("unavailable")]
        summary[src] = dict(
            n=len(sub), microwl_detected=sum(r["microwl"] == "detected" for r in sub),
            tools={t: dict(strict=sum(r[t]["strict"] for r in sub), lenient=sum(r[t]["lenient"] for r in sub),
                           strict_by_category=dict(Counter(r["category"] for r in sub if r[t]["strict"])))
                   for t in TOOLS},
            any_tool_strict=sum(any(r[t]["strict"] for t in TOOLS) for r in sub),
            microwl_only=sum(r["microwl"] == "detected" and not any(r[t]["strict"] for t in TOOLS) for r in sub),
            tools_only=sum(r["microwl"] != "detected" and any(r[t]["strict"] for t in TOOLS) for r in sub))
    return dict(summary=summary, commits=rows)


def main():
    out = ROOT / "results" / "policy_tools.json"
    res = json.load(open(out)) if out.exists() else {}
    res["versions"] = versions()
    if MODE in ("all", "cases"):
        res["cases"] = cases()
        print(json.dumps(res["cases"], indent=1))
    if MODE in ("all", "commits"):
        res["commits"] = commits()
        print(json.dumps(res["commits"]["summary"], indent=1))
    json.dump(res, open(out, "w"), indent=1)


if __name__ == "__main__":
    main()
