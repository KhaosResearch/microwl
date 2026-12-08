"""How often do microservice repositories ship both Docker Compose and Kubernetes descriptors?

Population: the GitHub repositories with the topic `microservices`, at least 100 stars, that are
neither forks nor archived (GitHub search, at most 1,000 results). For each repository, the file
tree of its default branch is listed with the GitHub API, and
  Compose      a file named docker-compose*.y(a)ml or compose*.y(a)ml;
  Kubernetes   a Helm chart (Chart.yaml), a kustomization.yaml, or a YAML file whose content declares
               `apiVersion:` and the kind of a workload or Service (Deployment, StatefulSet, DaemonSet,
               Pod, Job, CronJob, ReplicaSet, or Service). At most 40 candidate YAML files are read per
               repository, those whose path mentions k8s, kube, deploy, manifest, or helm first.
Files under .github/ are ignored. Contents are only matched with regular expressions.

Usage: python mine_dual_format.py
Writes results/dual_format.json.
"""
import json
import re
import subprocess
import urllib.request
from collections import Counter

from microwl_lib import ROOT

QUERY = "topic:microservices stars:>=100 fork:false archived:false"
YAML = re.compile(r"\.ya?ml$", re.I)
COMPOSE = re.compile(r"(^|/)(docker-)?compose[^/]*\.ya?ml$", re.I)
PRIORITY = re.compile(r"k8s|kube|deploy|manifest|helm", re.I)
K8S_KIND = re.compile(r"^kind:\s*(Deployment|StatefulSet|DaemonSet|Pod|Job|CronJob|ReplicaSet|Service)\s*$", re.M)
API_VERSION = re.compile(r"^apiVersion:\s*\S+", re.M)
MAX_FILES = 40


def gh(path):
    res = subprocess.run(["gh", "api", path], capture_output=True, text=True)
    return json.loads(res.stdout) if res.returncode == 0 and res.stdout else None


def repositories():
    out = []
    for page in range(1, 11):
        q = urllib.parse.quote(QUERY)
        data = gh(f"search/repositories?q={q}&sort=stars&order=desc&per_page=100&page={page}")
        items = (data or {}).get("items") or []
        out += [dict(name=i["full_name"], stars=i["stargazers_count"], branch=i["default_branch"]) for i in items]
        if len(items) < 100:
            break
    return out


def raw(repo, branch, path):
    url = f"https://raw.githubusercontent.com/{repo}/{urllib.parse.quote(branch)}/{urllib.parse.quote(path)}"
    try:
        with urllib.request.urlopen(url, timeout=20) as r:
            return r.read(200_000).decode("utf-8", errors="ignore")
    except Exception:
        return ""


def classify(repo):
    tree = gh(f"repos/{repo['name']}/git/trees/{urllib.parse.quote(repo['branch'])}?recursive=1")
    if tree is None:
        return dict(repo, error=True)
    paths = [t["path"] for t in tree.get("tree", []) if t.get("type") == "blob" and not t["path"].startswith(".github/")]
    compose = [p for p in paths if COMPOSE.search(p)]
    k8s, how = [], None
    charts = [p for p in paths if p.split("/")[-1] in ("Chart.yaml", "kustomization.yaml", "kustomization.yml")]
    if charts:
        k8s, how = charts[:3], "helm/kustomize"
    else:
        cands = [p for p in paths if YAML.search(p) and not COMPOSE.search(p)]
        cands.sort(key=lambda p: (not PRIORITY.search(p), p))
        for p in cands[:MAX_FILES]:
            text = raw(repo["name"], repo["branch"], p)
            if API_VERSION.search(text) and K8S_KIND.search(text):
                k8s, how = [p], "manifest"
                break
    return dict(repo, truncated=tree.get("truncated", False), compose=compose[:3], kubernetes=k8s, how=how)


def main():
    repos = repositories()
    rows = []
    for i, r in enumerate(repos):
        rows.append(classify(r))
        print(i, json.dumps(rows[-1]), flush=True)
    ok = [r for r in rows if not r.get("error")]
    c = Counter((bool(r["compose"]), bool(r["kubernetes"])) for r in ok)
    summary = dict(query=QUERY, repositories=len(rows), analyzed=len(ok),
                   compose_only=c[(True, False)], kubernetes_only=c[(False, True)], both=c[(True, True)],
                   neither=c[(False, False)],
                   kubernetes_by=dict(Counter(r["how"] for r in ok if r["kubernetes"])))
    json.dump(dict(summary=summary, repositories=rows), open(ROOT / "results" / "dual_format.json", "w"), indent=1)
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    import urllib.parse  # noqa: F401
    main()
