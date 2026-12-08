"""Baseline for RQ3: convert the Compose files with Kompose and diff them with the published manifests.

For each of the seven descriptor pairs of cross_platform.py, the Compose file (with its .env variables
interpolated and its override files merged, as cross_platform.py reads it) is converted into Kubernetes
manifests with `kompose convert --stdout`. The converted workloads are then compared with the published
Kubernetes workloads, without MicrOWL, translators, or ontology:

  matching   the linking heuristic of cross_platform.py applied to the raw workloads: same name (after
             the normalization that Kompose applies to service names: lower case, '_' -> '-'), then the
             same name without a prefix shared by every workload of one side, then the only workload of
             each side that runs a given image; images with unresolved variables are not compared
  B1 / B2    the first containers of two matched workloads run different images / the same image with
             different tags (images in canonical form, as in the shapes X1 and X2)
  B3         a container port of one workload is not a container port of the other (both declare ports)
  B4         the replica counts differ
  B5         the memory limits differ (both declare one)
  B6         a workload has no workload with the same name on the other side
There is no counterpart of X7: the converted manifests carry the environment variables, but nothing
resolves them to services.

The baseline findings are then compared, constraint by constraint, with the inspected findings of
MicrOWL in results/cross_platform.json (X1 with B1, ..., X6 with B6): how many MicrOWL findings the
baseline also reports, which it misses, and which baseline findings MicrOWL does not report.

The baseline is run twice: with the linking heuristic of MicrOWL, and with matching by name only.

Usage: python kompose_baseline.py <corpora_dir>      (Kompose 1.39.0 on the PATH)
Writes results/kompose_baseline.json.
"""
import json
import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

import yaml

import real_world as rw
import cross_platform as xp
from microwl_lib import ROOT
from translate import load_k8s_docs, merge_compose

# Kompose converts services with restart_policy on-failure into Pods
KINDS = {"Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "ReplicationController", "Job", "CronJob", "Pod"}
SYMMETRIC = {"X1", "X2", "X4", "X5"}


def norm(name):
    return name.lower().replace("_", "-")


def pod_spec(doc):
    spec = doc.get("spec") or {}
    if doc.get("kind") == "Pod":
        return spec
    if doc.get("kind") == "CronJob":
        spec = ((spec.get("jobTemplate") or {}).get("spec") or {})
    return ((spec.get("template") or {}).get("spec") or {})


def workloads(docs):
    out = {}
    for d in docs:
        if not isinstance(d, dict) or d.get("kind") not in KINDS:
            continue
        cs = pod_spec(d).get("containers") or []
        if not cs:
            continue
        c = cs[0]
        image = str(c.get("image") or "")
        mem = ((c.get("resources") or {}).get("limits") or {}).get("memory")
        out[norm(d["metadata"]["name"])] = dict(
            image=image, ports={int(p["containerPort"]) for x in cs for p in (x.get("ports") or [])
                                if str(p.get("containerPort", "")).isdigit()},
            replicas=(d.get("spec") or {}).get("replicas"), memory=str(mem) if mem is not None else None)
    return out


def tag(image):
    m = re.search(r":([^:/@]+)(@.*)?$", image)
    return m.group(1) if m else "latest"


def compose_doc(key, rel):
    r = rw.repo_dir(key)
    envfile = (r / rel[0]).parent / ".env"
    env = {}
    if envfile.exists():
        for line in envfile.read_text(errors="ignore").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    doc = None
    for x in rel:
        d = yaml.safe_load(xp.interpolate((r / x).read_text(errors="ignore"), env))
        doc = d if doc is None else merge_compose(doc, d)
    return doc


def kompose(doc, directory):
    """Converts the merged and interpolated Compose document with Kompose. The document is written next
    to the original file, because Kompose reads the files that the services mount, and removed afterwards."""
    unresolved = {norm(n) for n, s in (doc.get("services") or {}).items()
                  if isinstance(s, dict) and "${" in str(s.get("image", ""))}
    for s in (doc.get("services") or {}).values():
        if isinstance(s, dict):  # build contexts and env files are irrelevant to the conversion
            s.pop("build", None)
            s.pop("env_file", None)
    with tempfile.NamedTemporaryFile("w", suffix=".yml", prefix=".kompose-", dir=directory, delete=False) as f:
        yaml.safe_dump(doc, f, sort_keys=False)
    try:
        res = subprocess.run(["kompose", "convert", "-f", f.name, "--stdout", "--with-kompose-annotation=false"],
                             capture_output=True, text=True, cwd=directory)
    finally:
        Path(f.name).unlink()
    docs = [d for d in yaml.safe_load_all(res.stdout) if d] if res.stdout.strip() else []
    items = []
    for d in docs:  # Kompose may wrap the objects in a List
        items += d.get("items", []) if d.get("kind") == "List" else [d]
    return items, res.returncode, [re.sub(r"\x1b\[[0-9;]*m", "", l) for l in res.stderr.strip().splitlines()[-3:]], unresolved


def link(k8s, comp, heuristic=True):
    """(Kubernetes name, Compose name) pairs, with the heuristic of cross_platform.link, or by name only."""
    if not heuristic:
        return [(a, a) for a in k8s if a in comp]
    kn, cn = xp.strip_prefix(list(k8s)), xp.strip_prefix(list(comp))
    pairs = []
    for a in k8s:
        exact = [b for b in comp if b == a]
        loose = [b for b in comp if {a, kn[a]} & {b, cn[b]}]
        pairs += [(a, b) for b in (exact or loose)]
    lk, lc = {a for a, _ in pairs}, {b for _, b in pairs}

    def by_image(ws, linked):
        out = {}
        for n, w in ws.items():
            if w["image"] and "${" not in w["image"]:
                out.setdefault(xp.canon(w["image"]), []).append(n)
        return {i: v[0] for i, v in out.items() if len(v) == 1 and v[0] not in linked}
    ki, ci = by_image(k8s, lk), by_image(comp, lc)
    return pairs + [(ki[i], ci[i]) for i in sorted(set(ki) & set(ci))]


def baseline(k8s, comp, heuristic=True):
    found = set()
    pairs = link(k8s, comp, heuristic)
    found |= {("B6", "k8s", n, "") for n in k8s if n not in {a for a, _ in pairs}}
    found |= {("B6", "compose", n, "") for n in comp if n not in {b for _, b in pairs}}
    for ka, cb in pairs:
        a, b = k8s[ka], comp[cb]
        n = cb
        if a["image"] and b["image"] and "${" not in a["image"] + b["image"]:
            if xp.canon(a["image"]) != xp.canon(b["image"]):
                found.add(("B1", "pair", n, ""))
            elif tag(a["image"]) != tag(b["image"]):
                found.add(("B2", "pair", n, " / ".join(sorted((tag(a["image"]), tag(b["image"]))))))
        if a["ports"] and b["ports"]:
            found |= {("B3", "k8s", ka, str(p)) for p in a["ports"] - b["ports"]}
            found |= {("B3", "compose", n, str(p)) for p in b["ports"] - a["ports"]}
        if a["replicas"] is not None and b["replicas"] is not None and a["replicas"] != b["replicas"]:
            found.add(("B4", "pair", n, ""))
        if a["memory"] and b["memory"] and a["memory"] != b["memory"]:
            found.add(("B5", "pair", n, ""))
    return found, len(pairs)


def microwl(app):
    """MicrOWL findings of one application in the form of the baseline findings."""
    out = {}
    for f in app["findings"]:
        side = "compose" if f["element"].startswith(app["compose"] + "::") else "k8s"
        name = norm(f["element"].split("::")[-1].split("/")[-1])
        c = f["constraint"]
        if c in SYMMETRIC:
            if side != "compose":
                continue
            m = re.search(r"tag (\S+) / (\S+)$", f["message"])
            detail = " / ".join(sorted(m.groups())) if c == "X2" and m else ""
            key = ("B" + c[1], "pair", name, detail)
        elif c == "X3":
            key = ("B3", side, name, re.search(r"port (\d+)", f["message"]).group(1))
        elif c == "X6":
            key = ("B6", side, name, "")
        else:
            key = (c, side, name, f["message"])
        out[key] = f["outcome"]
    return out


def main():
    rows, tot = [], Counter()
    for app, (kkey, krel), (ckey, crel), incomplete in xp.PAIRS:
        r = rw.repo_dir(kkey)
        files = []
        for x in krel:
            q = r / x
            files += sorted(f for f in q.rglob("*") if f.suffix in (".yaml", ".yml")) if q.is_dir() else [q]
        k8s = workloads([d for f in files for d in load_k8s_docs(f)])
        items, code, err, unresolved = kompose(compose_doc(ckey, crel), rw.repo_dir(ckey) / Path(crel[0]).parent)
        comp = workloads(items)
        for n in unresolved & set(comp):
            comp[n]["image"] = "${unresolved}"
        base, linked = baseline(k8s, comp)
        base_names, linked_names = baseline(k8s, comp, heuristic=False)
        ref = next(a for a in json.load(open(ROOT / "results" / "cross_platform.json"))["applications"]
                   if a["application"] == app)
        mic = microwl(ref)
        real = {k for k, o in mic.items() if o in ("version", "architecture", "declaration")}
        row = dict(application=app, kompose_exit=code, kompose_messages=err, workloads_k8s=len(k8s),
                   workloads_converted=len(comp), linked=linked,
                   baseline=Counter(b[0] for b in base),
                   microwl=Counter(m[0] for m in mic), microwl_real=Counter(m[0] for m in real),
                   recovered=Counter(m[0] for m in mic if m in base),
                   recovered_real=Counter(m[0] for m in real if m in base),
                   missed=sorted("|".join(m) + f" ({mic[m]})" for m in mic if m not in base),
                   baseline_only=sorted("|".join(b) for b in base if b not in mic),
                   names_only=dict(linked=linked_names, recovered_real=Counter(m[0] for m in real if m in base_names),
                                   baseline_only=Counter(b[0] for b in base_names if b not in mic)))
        rows.append(row)
        for k in ("baseline", "microwl", "microwl_real", "recovered", "recovered_real"):
            tot.update({f"{k}:{c}": v for c, v in row[k].items()})
        print(json.dumps({k: v for k, v in row.items() if k not in ("missed", "baseline_only")}), flush=True)
    summary = {}
    for k in ("baseline", "microwl", "microwl_real", "recovered", "recovered_real"):
        summary[k] = {c.split(":")[1]: v for c, v in sorted(tot.items()) if c.startswith(k + ":")}
    summary["baseline_only"] = Counter(b.split("|")[0] for r in rows for b in r["baseline_only"])
    summary["names_only"] = dict(linked=sum(r["names_only"]["linked"] for r in rows),
                                 recovered_real=sum((Counter() + sum((Counter(r["names_only"]["recovered_real"]) for r in rows), Counter())).values()),
                                 baseline_only=sum(sum(r["names_only"]["baseline_only"].values()) for r in rows))
    summary["linked"] = sum(r["linked"] for r in rows)
    json.dump(dict(kompose=subprocess.run(["kompose", "version"], capture_output=True, text=True).stdout.strip(),
                   summary=summary, applications=rows), open(ROOT / "results" / "kompose_baseline.json", "w"), indent=1)
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
