"""Latency of the hybrid validator with a warm Java virtual machine (RQ4).

The per-invocation times of benchmark.py start a new Java virtual machine for every configuration, as
Owlready2 does. Here the 250 single-microservice configurations of part A are saved as RDF/XML (TBox,
SWRL rules, and the ABox of one configuration), and java/WarmPellet.java validates all of them with
Pellet inside one virtual machine, through the OWL API: two warm-up passes, then three measured passes.
The violatesConstraint values inferred in the warm virtual machine are compared with those inferred by
the usual cold invocation through Owlready2, configuration by configuration.

Usage: python warm_jvm.py
Writes results/warm_jvm.json.
"""
import json
import os
import statistics
import subprocess
import tempfile
from pathlib import Path

import owlready2
from owlready2 import World

from benchmark import generate
from microwl_lib import ROOT, PelletValidator

HERE = Path(__file__).resolve().parent
PELLET = Path(owlready2.__file__).parent / "pellet"
CP = os.pathsep.join([str(PELLET)] + [str(p) for p in sorted(PELLET.glob("*.jar"))])


def cold_violations(v, c):
    """(individual, constraint) pairs inferred by the cold Owlready2 + Pellet invocation."""
    _, _, err = v.validate([c])
    assert err is None, err
    return {f"{i.name}:{x}" for i in v.onto.individuals() for x in getattr(i, "violatesConstraint", [])}


def main():
    tbox = ROOT / "ontology" / "microwl-tbox-noS2.owl"
    tmp = Path(tempfile.mkdtemp())
    v = PelletValidator(tbox)
    cold = {}
    for i, c in enumerate(generate()):
        w = World()
        onto = w.get_ontology("file://" + str(tbox)).load()
        v._populate(onto, [c])
        onto.save(file=str(tmp / f"c{i:03d}.owl"), format="rdfxml")
        cold[f"c{i:03d}.owl"] = cold_violations(v, c)
    build = tmp / "classes"
    build.mkdir()
    subprocess.run(["javac", "-proc:none", "-cp", CP, "-d", str(build), str(HERE / "java" / "WarmPellet.java")],
                   check=True)
    out = subprocess.run(["java", "-Xmx2000M", "-cp", CP + os.pathsep + str(build), "WarmPellet", str(tmp), "2", "3"],
                         capture_output=True, text=True, check=True).stdout
    ms, mismatches = [], set()
    for line in out.splitlines():
        parts = line.split(" ")
        ms.append(float(parts[1]))
        warm = set(parts[2].split(",")) - {""} if len(parts) > 2 else set()
        if warm != cold[parts[0]]:
            mismatches.add(parts[0])
    pc = json.load(open(ROOT / "results" / "benchmark.json"))["per_config"]
    shacl_part = pc["hybrid"]["mean_ms"] - pc["pellet"]["mean_ms"]
    res = dict(configurations=len(cold), with_violations=sum(1 for x in cold.values() if x),
               measured_runs=len(ms), verdict_mismatches=sorted(mismatches),
               pellet_warm=dict(mean_ms=round(statistics.mean(ms), 2), median_ms=round(statistics.median(ms), 2),
                                sd_ms=round(statistics.pstdev(ms), 2), p95_ms=round(sorted(ms)[int(0.95 * len(ms))], 2)),
               pellet_cold_mean_ms=pc["pellet"]["mean_ms"], hybrid_cold_mean_ms=pc["hybrid"]["mean_ms"],
               shacl_part_mean_ms=round(shacl_part, 1),
               hybrid_warm_estimate_ms=round(statistics.mean(ms) + shacl_part, 1))
    json.dump(res, open(ROOT / "results" / "warm_jvm.json", "w"), indent=1)
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
