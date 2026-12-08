"""End-to-end validation time of whole applications (RQ4), as a CI job would run MicrOWL.

For each descriptor set below, the time covers every step from the files in the repository to the
violations: rendering the Helm chart (when the application is deployed with one), reading and
translating the descriptors, and running the hybrid validator (Pellet with the SWRL rules, then the
closed-world shapes, including the start-up of the Java virtual machine). Each set is timed REPS times.

  TrainTicket   Kubernetes manifests (k8s-with-jaeger) and Compose file (docker-compose-with-jaeger)
  Social Network (DeathStarBench)  Helm chart rendered with `helm template`, and Compose file

Usage: python e2e_timing.py <corpora_dir>      (Helm 4.3.1 on the PATH)
Writes results/e2e_timing.json.
"""
import json
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

import real_world as rw
import cross_platform as xp
from microwl_lib import ROOT, hybrid_validate
from translate import k8s_group_to_configs, load_k8s_docs

REPS = 3
TT_K8S = ["deployment/kubernetes-manifests/k8s-with-jaeger/ts-deployment-part1.yml",
          "deployment/kubernetes-manifests/k8s-with-jaeger/ts-deployment-part2.yml",
          "deployment/kubernetes-manifests/k8s-with-jaeger/ts-deployment-part3.yml"]
TT_COMPOSE = ["deployment/docker-compose-manifests/docker-compose-with-jaeger.yml"]
SN_CHART = "socialNetwork/helm-chart/socialnetwork"
SN_COMPOSE = ["socialNetwork/docker-compose.yml"]


def k8s_from_chart(tmp):
    out = tmp / "sn.yaml"
    chart = rw.repo_dir("deathstarbench") / SN_CHART
    out.write_text(subprocess.run(["helm", "template", "dsb-socialnetwork", str(chart)], capture_output=True,
                                  text=True, check=True).stdout)
    return k8s_group_to_configs(load_k8s_docs(out), "rendered/sn.yaml")


def run(name, step):
    times, steps = [], []
    for _ in range(REPS):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            t0 = time.perf_counter()
            cfgs = step(tmp)
            t1 = time.perf_counter()
            flagged, _ = hybrid_validate(cfgs, tmp)
            t2 = time.perf_counter()
        times.append(t2 - t0)
        steps.append(dict(read_translate_s=round(t1 - t0, 3), validate_s=round(t2 - t1, 3)))
    row = dict(descriptors=name, elements=len(cfgs), flagged=len(flagged), mean_s=round(statistics.mean(times), 2),
               min_s=round(min(times), 2), max_s=round(max(times), 2), runs=steps)
    print(json.dumps(row), flush=True)
    return row


def main():
    rows = [run("TrainTicket, Kubernetes", lambda tmp: xp.load_k8s("trainticket", TT_K8S, False)[0]),
            run("TrainTicket, Compose", lambda tmp: xp.load_compose("trainticket", TT_COMPOSE)[0]),
            run("Social Network, Helm chart", k8s_from_chart),
            run("Social Network, Compose", lambda tmp: xp.load_compose("deathstarbench", SN_COMPOSE)[0])]
    json.dump(dict(reps=REPS, rows=rows), open(ROOT / "results" / "e2e_timing.json", "w"), indent=1)


if __name__ == "__main__":
    main()
