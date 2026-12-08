"""What each detector tells the user about the same fault (RQ4, explanations).

For four faulty minimal applications of linter_cases/ (S1, S2c, S10, and S12), this script records the
output that the user receives from
  MicrOWL         the Pellet justification of the violation class (SWRL constraints) or the message of
                  the SHACL validation report (closed-world shapes), as the hybrid validator produces them;
  Rego            the closed-world Rego policy over the same abstract model (rego/microwl_closed.rego);
  kube-score, KubeLinter, Polaris   their default output,
keeping only the findings that are not reported on the valid control, as in linters.py.

Usage: python explanation_compare.py
Writes results/explanation_compare.json.
"""
import json
import re
import subprocess
import tempfile
from pathlib import Path

import pyshacl
import rdflib

from microwl_lib import (ROOT, MW, PREFIX, PelletValidator, SHAPES_HYBRID, explain, opa_rules, reasoned_graph, safe)
from translate import k8s_group_to_configs, load_k8s_docs

CASES = ROOT / "experiments" / "linter_cases"
PAIRS = {"S1": ("F1_rwo_replicas", "valid"), "S2c": ("F2_targetport", "valid"),
         "S10": ("F10_dependency_name", "valid_app"), "S12": ("F12_dangling_service", "valid_app")}
TBOX = ROOT / "ontology" / "microwl-tbox-noS2.owl"
CLASS = {"workload": "InconsistentDeployment", "endpoint": "InconsistentEndpoint", "ingress": "InconsistentIngress"}
SH = rdflib.Namespace("http://www.w3.org/ns/shacl#")


def microwl(f, tmp):
    cfgs = k8s_group_to_configs(load_k8s_docs(f), "app")
    v = PelletValidator(TBOX)
    abox = tmp / f"{f.stem}.owl"
    flagged, _, err = v.validate(cfgs, keep_file=abox)
    assert err is None, err
    out = []
    for c in cfgs:
        if c.id not in flagged:
            continue
        for base in (MW, MW.rstrip("/") + "#"):
            try:
                text = explain(abox, base + PREFIX[c.kind] + safe(c.id), MW + CLASS[c.kind])
            except subprocess.CalledProcessError:
                continue
            body = text.split("Explanation(s):", 1)[-1]
            out.append(dict(element=c.id, constraints=sorted(v.rules.get(c.id, [])), engine="Pellet justification",
                            text=[l.strip() for l in body.splitlines() if l.strip()]))
            break
    g = reasoned_graph(v)
    shapes = rdflib.Graph().parse(str(SHAPES_HYBRID), format="turtle")
    _, report, _ = pyshacl.validate(g, shacl_graph=shapes, inference="none", advanced=True, allow_warnings=True)
    for r in report.subjects(SH.focusNode, None):
        focus = re.split(r"[/#]", str(report.value(r, SH.focusNode)))[-1]
        out.append(dict(element=focus, engine="SHACL report", text=[str(report.value(r, SH.resultMessage))]))
    return out, cfgs


def lines(cmd):
    res = subprocess.run(cmd, capture_output=True, text=True)
    return [l.rstrip() for l in (res.stdout + res.stderr).splitlines() if l.strip()]


def kubescore(f):
    return [l for l in lines(["kube-score", "score", str(f), "--output-format", "ci"]) if not l.startswith("[OK]")]


def kubelinter(f):
    return [re.sub(r"^\S+: ", "", l) for l in lines(["kube-linter", "lint", str(f), "--format", "plain"])
            if "(check:" in l]


def polaris(f):
    data = json.loads(subprocess.run(["polaris", "audit", "--audit-path", str(f), "--format", "json"],
                                     capture_output=True, text=True).stdout or "{}")
    out = []

    def add(results, obj):
        for chk, v in (results or {}).items():
            if not v.get("Success", True):
                out.append(f"{obj}: {chk}: {v.get('Message')}")
    for r in data.get("Results") or []:
        obj = f"{r.get('Kind')}/{r.get('Name')}"
        add(r.get("Results"), obj)
        pod = r.get("PodResult") or {}
        add(pod.get("Results"), obj)
        for c in pod.get("ContainerResults") or []:
            add(c.get("Results"), f"{obj}/{c.get('Name')}")
    return out


def main():
    tmp = Path(tempfile.mkdtemp())
    res = {}
    for constraint, (case, control) in PAIRS.items():
        f, g = CASES / f"{case}.yaml", CASES / f"{control}.yaml"
        mic, cfgs = microwl(f, tmp)
        mic_ctrl, _ = microwl(g, tmp)
        seen = {json.dumps(x, sort_keys=True) for x in mic_ctrl}
        row = dict(fault=case, microwl=[x for x in mic if json.dumps(x, sort_keys=True) not in seen],
                   rego=sorted(f"{cid}: {rule}" for cid, rules in opa_rules(cfgs).items() for rule in rules
                               if rule == constraint))
        for tool, fn in (("kube-score", kubescore), ("kube-linter", kubelinter), ("polaris", polaris)):
            ctrl = set(fn(g))
            row[tool] = [l for l in fn(f) if l not in ctrl]
        res[constraint] = row
        print(json.dumps(row, indent=1), flush=True)
    json.dump(res, open(ROOT / "results" / "explanation_compare.json", "w"), indent=1)


if __name__ == "__main__":
    main()
