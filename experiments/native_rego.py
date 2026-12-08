"""Cost of writing constraints per format instead of once over the abstract layer.

Four constraints (S2c, S10, S11, and S16) are written directly over the Kubernetes manifests and over
the Docker Compose files, without translators, in rego/native/ (kubernetes.rego, compose.rego, and the
format-independent helpers of common.rego). This script

  1. evaluates the native policies with OPA on every Kubernetes group and Compose file of the corpus
     of real_world.py, grouped as the translators group them;
  2. compares their verdicts with those of the MicrOWL hybrid validator for the same four
     constraints (results/real_world_findings.json) and lists every disagreement;
  3. reports the agreement over all workload-constraint pairs, negatives included: the four
     constraints are evaluated on every workload of the Kubernetes and Compose corpora;
  4. counts the lines of the native policies and of the abstract counterparts of the four
     constraints in the closed-world Rego policy over the abstract model, without blank and comment lines.

Usage: python native_rego.py <corpora_dir>
"""
import json
import re
import subprocess
import sys
from pathlib import Path

import yaml

import real_world as rw
from microwl_lib import ROOT
from translate import load_k8s_docs, is_templated, merge_compose

NATIVE = Path(__file__).resolve().parent / "rego" / "native"
CONSTRAINTS = ("S2c", "S10", "S11", "S16")
K8S_CORPORA = ("online-boutique", "sock-shop", "k8s-examples", "apps-k8s")
COMPOSE_CORPORA = ("awesome-compose", "apps-compose")


def k8s_groups():
    """(corpus, group id, incomplete, docs), with the group ids of the translators."""
    C = rw.CORPORA
    def by_dir(corpus, r, files):
        groups, templ = {}, set()
        for f in files:
            groups.setdefault(f.parent, []).extend(load_k8s_docs(f))
            if is_templated(f):
                templ.add(f.parent)
        return [(corpus, str(d.relative_to(r)), d in templ, docs) for d, docs in sorted(groups.items()) if docs]
    r = C / rw.REPOS["online-boutique"]
    out = by_dir("online-boutique", r, [r / "release" / "kubernetes-manifests.yaml"])
    r = C / rw.REPOS["sock-shop"]
    out += by_dir("sock-shop", r, [r / "deploy" / "kubernetes" / "complete-demo.yaml"])
    r = C / rw.REPOS["k8s-examples"]
    out += by_dir("k8s-examples", r, sorted(p for p in r.rglob("*") if p.suffix in (".yaml", ".yml") and ".git" not in p.parts))
    out += [("apps-k8s", src, inc, docs) for src, docs, inc in rw.app_k8s_units()]
    return out


def compose_files():
    """(corpus, source id, document)."""
    C = rw.CORPORA
    r = C / rw.REPOS["awesome-compose"]
    out = []
    for f in sorted(p for p in r.glob("*/*") if p.name in ("compose.yaml", "compose.yml", "docker-compose.yaml",
                                                           "docker-compose.yml")):
        try:
            doc = yaml.safe_load(f.read_text(errors="ignore"))
        except yaml.YAMLError:
            continue
        out.append(("awesome-compose", str(f.relative_to(r)), doc))
    for path, root, doc in rw.app_compose_units():
        out.append(("apps-compose", str(path.relative_to(root)), doc))
    return out


def opa(policy, query, inp):
    files = ["-d", str(NATIVE / "common.rego"), "-d", str(NATIVE / policy)]
    res = subprocess.run(["opa", "eval", *files, "--stdin-input", "--format", "json", query],
                         input=json.dumps(inp, default=str), capture_output=True, text=True)
    if res.returncode:
        raise RuntimeError(res.stderr)
    out = json.loads(res.stdout)
    return {tuple(v) for v in out["result"][0]["expressions"][0]["value"]} if out.get("result") else set()


def lines(path, keep=None):
    """Lines without blanks and comments; with keep, only the rules whose text matches keep."""
    text = Path(path).read_text()
    if keep is not None:
        blocks = re.split(r"\n(?=\S)", text)
        text = "\n".join(b for b in blocks if re.search(keep, b))
    return sum(1 for l in text.splitlines() if l.strip() and not l.strip().startswith("#"))


def main():
    native = set()
    for corpus, group, inc, docs in k8s_groups():
        native |= {(corpus, i, c) for i, c in opa("kubernetes.rego", "data.native.kubernetes.violation",
                                                  {"group": group, "incomplete": inc, "docs": docs})}
    for corpus, src, doc in compose_files():
        if isinstance(doc, dict):
            native |= {(corpus, i, c) for i, c in opa("compose.rego", "data.native.compose.violation",
                                                      {"source": src, "doc": doc})}
    corpora = set(K8S_CORPORA) | set(COMPOSE_CORPORA)
    ref = {(f["corpus"], f["id"].split("~")[0], c) for f in json.load(open(ROOT / "results" / "real_world_findings.json"))
           if f["corpus"] in corpora for c in f["rules_closed"] if c in CONSTRAINTS}
    per = {c: dict(microwl=sum(1 for x in ref if x[2] == c), native=sum(1 for x in native if x[2] == c),
                   both=sum(1 for x in ref & native if x[2] == c)) for c in CONSTRAINTS}
    abstract_rego = ROOT / "experiments" / "rego" / "microwl_closed.rego"
    size = dict(native_common=lines(NATIVE / "common.rego"), native_kubernetes=lines(NATIVE / "kubernetes.rego"),
                native_compose=lines(NATIVE / "compose.rego"),
                abstract_rego_rules=lines(abstract_rego, r'"(S2c|S10|S11|S16)"\]|^unresolved|^resolved|^workloads'))
    workloads = sum(c["n_workloads"] for k, c in json.load(open(ROOT / "results" / "real_world.json"))["corpora"].items()
                    if k in corpora)
    n = workloads * len(CONSTRAINTS)
    pos, neg = len(ref & native), n - len(ref | native)
    pe = ((len(ref) / n) * (len(native) / n)) + ((1 - len(ref) / n) * (1 - len(native) / n))
    po = (pos + neg) / n
    allp = dict(workloads=workloads, pairs=n, both_positive=pos, both_negative=neg, disagreements=n - pos - neg,
                agreement=round(po, 4), cohen_kappa=round((po - pe) / (1 - pe), 4))
    res = dict(per_constraint=per, all_pairs=allp, only_microwl=sorted(ref - native), only_native=sorted(native - ref), lines=size)
    json.dump(res, open(ROOT / "results" / "native_rego.json", "w"), indent=1)
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
