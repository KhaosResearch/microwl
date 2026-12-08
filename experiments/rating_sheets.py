"""Sheets for an independent second rater, and agreement with the first rater.

  python rating_sheets.py make     writes results/rating/*.csv (blank sheets for the second rater)
                                   and results/rating/key/*.json (labels of the first rater, which the
                                   second rater must not open; see results/rating/README.md)
  python rating_sheets.py agree    reads the filled sheets and writes results/rating/agreement.json

Sheets (the second rater fills the empty columns without seeing the first rater's labels):
  fix_commits_sample.csv   the 100 fix commits returned by generic searches, in random order:
                           `in_scope` (yes/no), `category` (M1-M16 when in scope), and `label`
                           (one of LABELS when out of scope)
  fix_commits_accepted.csv the 60 accepted fix commits, in random order, without the category assigned
                           by the first rater: `category` (M1-M16, or `none` when the commit does not fix
                           a fault of the fifteen categories) and `reason`
  corpus_findings.csv      the 12 corpus elements that violate an error constraint: `outcome`
                           (one of OUTCOMES)
  cross_platform.csv       the 139 cross-platform findings, in random order: `outcome` (one of XOUTCOMES)
  translation_check.csv    30 workloads of the corpus (10 per platform) with the facts extracted by
                           the translators: `correct`, `incorrect`, `missing` (counts of facts) and notes
"""
import csv
import json
import random
import sys
from pathlib import Path

from microwl_lib import ROOT

OUT = ROOT / "results" / "rating"
LABELS = ["schema/syntax", "env-value", "image", "ports-other", "volumes-paths", "security", "labels-other",
          "networking-other", "other"]
OUTCOMES = ["genuine", "wrong declaration", "declaration gap", "intentional", "false positive", "benign"]
XOUTCOMES = ["version", "architecture", "declaration", "intentional", "linking", "translation"]
KEY = OUT / "key"
# Outcomes of the manual inspection of the first rater (Table 6 of the paper)
FINDINGS = {
    "release::Deployment/frontend": "genuine",
    "AI/vllm-deployment/hpa::Service/gpu-dcgm-exporter-service": "false positive",
    "AI/vllm-deployment/hpa::Service/gke-managed-dcgm-exporter": "false positive",
    "_archived/storage/minio::StatefulSet/minio": "intentional",
    "_archived/storm::Deployment/storm-worker-controller": "intentional",
    "_archived/sysdig-cloud::ReplicationController/sysdig-agent": "intentional",
    "_archived/volumes/flocker::ReplicationController/flocker-ghost": "genuine",
    "react-java-mysql/compose.yaml::frontend": "wrong declaration",
    "FudanSELab_train-ticket/deployment/kubernetes-manifests/k8s-with-jaeger/ts-deployment-part1.yml"
    "::Deployment/jaeger": "declaration gap",
    "rendered/dsb-socialnetwork.yaml::Deployment/media-frontend": "wrong declaration",
    "FudanSELab_train-ticket/deployment/docker-compose-manifests/quickstart-docker-compose.yml"
    "::ts-assurance-service": "genuine",
    "FudanSELab_train-ticket/deployment/docker-compose-manifests/quickstart-docker-compose.yml"
    "::ts-gateway-service": "genuine",
}
FACTS = ["replicas", "image", "container_ports", "probe_ports", "memory_limit", "ports", "storage", "dependencies"]


def write(name, rows, fields):
    with open(OUT / name, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def make():
    KEY.mkdir(parents=True, exist_ok=True)
    rnd = random.Random(42)
    sample = json.load(open(ROOT / "results" / "real_fixes_coverage.json"))
    order = list(range(len(sample)))
    rnd.shuffle(order)
    write("fix_commits_sample.csv",
          [dict(id=i, url=f"https://github.com/{sample[k]['repo']}/commit/{sample[k]['sha']}",
                platform=sample[k]["platform"], in_scope="", category="", label="", notes="")
           for i, k in enumerate(order)],
          ["id", "url", "platform", "in_scope", "category", "label", "notes"])
    json.dump({str(i): sample[k]["label"] for i, k in enumerate(order)}, open(KEY / "fix_commits_sample.json", "w"),
              indent=1)

    acc = [c for c in json.load(open(ROOT / "results" / "real_fixes_candidates.json"))
           if c.get("source", "targeted search") == "targeted search"]
    rnd.shuffle(acc)
    write("fix_commits_accepted.csv",
          [dict(id=i, url=f"https://github.com/{c['repo']}/commit/{c['sha']}", platform=c["platform"],
                files=" ".join(c.get("files") or []) or c.get("dir", ""), category="", reason="")
           for i, c in enumerate(acc)],
          ["id", "url", "platform", "files", "category", "reason"])
    json.dump({str(i): c["category"].split("/")[0] for i, c in enumerate(acc)},
              open(KEY / "fix_commits_accepted.json", "w"), indent=1)

    commits = json.load(open(ROOT / "results" / "real_world.json"))["commits"]
    found = [x for x in json.load(open(ROOT / "results" / "real_world_findings.json")) if x["id"] in FINDINGS]
    write("corpus_findings.csv",
          [dict(id=i, corpus=x["corpus"], element=x["id"], constraints=" ".join(x["rules_closed"]),
                source=x["config"]["source"], outcome="", notes="") for i, x in enumerate(found)],
          ["id", "corpus", "element", "constraints", "source", "outcome", "notes"])
    json.dump({str(i): FINDINGS[x["id"]] for i, x in enumerate(found)}, open(KEY / "corpus_findings.json", "w"),
              indent=1)

    xp = [dict(application=a["application"], kubernetes=a["kubernetes"], compose=a["compose"], **f)
          for a in json.load(open(ROOT / "results" / "cross_platform.json"))["applications"] for f in a["findings"]
          # X1, X2, X4, and X5 are reported on both members of a pair: keep the Compose member, as the paper counts
          if f["constraint"] not in ("X1", "X2", "X4", "X5") or f["element"].startswith(a["compose"] + "::")]
    rnd.shuffle(xp)
    write("cross_platform.csv",
          [dict(id=i, application=f["application"], kubernetes=f["kubernetes"], compose=f["compose"],
                element=f["element"], constraint=f["constraint"], message=f["message"], outcome="", notes="")
           for i, f in enumerate(xp)],
          ["id", "application", "kubernetes", "compose", "element", "constraint", "message", "outcome", "notes"])
    json.dump({str(i): f["outcome"] for i, f in enumerate(xp)}, open(KEY / "cross_platform.json", "w"), indent=1)

    work = [x for x in json.load(open(ROOT / "results" / "real_world_findings.json")) if x["kind"] == "workload"]
    rows = []
    for platform in ("kubernetes", "compose", "ecs"):
        pool = sorted((x for x in work if x["config"]["platform"].startswith(platform)), key=lambda x: x["id"])
        for x in rnd.sample(pool, min(10, len(pool))):
            rows.append(dict(id=len(rows), corpus=x["corpus"], commit=commits.get(x["corpus"], ""),
                             element=x["id"], source=x["config"]["source"],
                             facts=json.dumps({k: x["config"].get(k) for k in FACTS}),
                             correct="", incorrect="", missing="", notes=""))
    write("translation_check.csv", rows,
          ["id", "corpus", "commit", "element", "source", "facts", "correct", "incorrect", "missing", "notes"])
    print("written:", ", ".join(sorted(p.name for p in OUT.iterdir())))


def kappa(a, b):
    """Cohen's kappa of two equally long label lists."""
    n = len(a)
    po = sum(x == y for x, y in zip(a, b)) / n
    cats = set(a) | set(b)
    pe = sum((a.count(c) / n) * (b.count(c) / n) for c in cats)
    return (po - pe) / (1 - pe) if pe < 1 else 1.0


def read(name):
    return list(csv.DictReader(open(OUT / name)))


def agree():
    res = {}
    key = json.load(open(KEY / "fix_commits_sample.json"))
    rows = [r for r in read("fix_commits_sample.csv") if r["in_scope"].strip()]
    first = [key[r["id"]] for r in rows]
    second = [r["category"].strip() if r["in_scope"].strip().lower() == "yes" else r["label"].strip() for r in rows]
    scope1 = [k.startswith("M") for k in first]
    scope2 = [s.startswith("M") for s in second]
    res["fix_commits_sample"] = dict(n=len(rows), in_scope_agreement=sum(x == y for x, y in zip(scope1, scope2)),
                                     kappa_in_scope=kappa(scope1, scope2), label_agreement=sum(
                                         x == y for x, y in zip(first, second)), kappa_label=kappa(first, second))
    key = json.load(open(KEY / "fix_commits_accepted.json"))
    rows = [r for r in read("fix_commits_accepted.csv") if r["category"].strip()]
    a, b = [key[r["id"]] for r in rows], [r["category"].strip() for r in rows]
    res["fix_commits_accepted"] = dict(n=len(rows), agreement=sum(x == y for x, y in zip(a, b)), kappa=kappa(a, b),
                                       disagreements=[dict(id=r["id"], first=x, second=y) for r, x, y in
                                                      zip(rows, a, b) if x != y])
    key = json.load(open(KEY / "corpus_findings.json"))
    rows = [r for r in read("corpus_findings.csv") if r["outcome"].strip()]
    a, b = [key[r["id"]] for r in rows], [r["outcome"].strip() for r in rows]
    res["corpus_findings"] = dict(n=len(rows), agreement=sum(x == y for x, y in zip(a, b)), kappa=kappa(a, b),
                                  genuine_second=sum(y == "genuine" for y in b),
                                  disagreements=[dict(id=r["id"], first=x, second=y) for r, x, y in zip(rows, a, b)
                                                 if x != y])
    key = json.load(open(KEY / "cross_platform.json"))
    rows = [r for r in read("cross_platform.csv") if r["outcome"].strip()]
    a, b = [key[r["id"]] for r in rows], [r["outcome"].strip() for r in rows]
    real = {"version", "architecture", "declaration"}
    res["cross_platform"] = dict(n=len(rows), agreement=sum(x == y for x, y in zip(a, b)), kappa=kappa(a, b),
                                 real_first=sum(x in real for x in a), real_second=sum(y in real for y in b),
                                 kappa_real=kappa([x in real for x in a], [y in real for y in b]),
                                 disagreements=[dict(id=r["id"], first=x, second=y) for r, x, y in zip(rows, a, b)
                                                if x != y])
    rows = [r for r in read("translation_check.csv") if r["correct"].strip()]
    tot = {k: sum(int(r[k] or 0) for r in rows) for k in ("correct", "incorrect", "missing")}
    res["translation_check"] = dict(workloads=len(rows), **tot)
    json.dump(res, open(OUT / "agreement.json", "w"), indent=1)
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    {"make": make, "agree": agree}[sys.argv[1]]()
