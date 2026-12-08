"""Recall of the dependency heuristic of the translators against developer-declared dependencies.

Compose files may declare, with depends_on, the services that a service needs before it starts. These
declarations are written by the developers, independently of MicrOWL, and almost always name a service
that the client uses (a database, a broker, or another microservice). For every Compose file of the
corpus (awesome-compose and the reference applications), this script compares the depends_on edges
with the dependencies that the Compose translator extracts from environment variables, resolved to the
service whose endpoint names the host.

  recall      share of depends_on edges that the translator also extracts;
  agreement   share of extracted dependencies (of services that declare depends_on) that depends_on
              also declares; a lower bound of precision, since depends_on is not always complete.
Every missed edge is classified automatically: the name of the dependency occurs in the client's
environment (the heuristic did not read it), or it does not (the address is configured elsewhere, for
example in a configuration file or in the image).

Usage: python dependency_recall.py <corpora_dir>
Writes results/dependency_recall.json.
"""
import json
import re
from collections import Counter

import yaml

import real_world as rw
from microwl_lib import ROOT
from translate import compose_to_configs


def compose_units():
    r = rw.CORPORA / rw.REPOS["awesome-compose"]
    out = []
    for f in sorted(p for p in r.glob("*/*") if p.name in ("compose.yaml", "compose.yml", "docker-compose.yaml",
                                                           "docker-compose.yml")):
        try:
            doc = yaml.safe_load(f.read_text(errors="ignore"))
        except yaml.YAMLError:
            continue
        out.append(("awesome-compose", f, r, doc))
    out += [("apps-compose", path, root, doc) for path, root, doc in rw.app_compose_units()]
    return out


def main():
    edges, extracted, rows = set(), set(), []
    for corpus, path, root, doc in compose_units():
        if not isinstance(doc, dict):
            continue
        services = doc.get("services") or {}
        cfgs = compose_to_configs(path, root, doc)
        owner = {}
        for e in cfgs:
            if e.kind == "endpoint":
                for n in e.names:
                    owner[n] = e.id.split("::")[-1].split("@")[0]
        unit = str(path.relative_to(rw.CORPORA))
        for c in cfgs:
            if c.kind != "workload":
                continue
            name = c.id.split("::")[-1]
            s = services.get(name) or {}
            dep = s.get("depends_on") or []
            declared = set(dep if isinstance(dep, list) else dep.keys()) & set(services)
            found = {owner.get(x.host, x.host) for x in c.dependencies or []}
            env = json.dumps(s.get("environment") or {})
            for d in declared:
                in_env = bool(re.search(r"(?<![A-Za-z0-9_-])" + re.escape(d) + r"(?![A-Za-z0-9_-])", env))
                edges.add((unit, name, d))
                rows.append(dict(unit=unit, service=name, depends_on=d, extracted=d in found,
                                 named_in_environment=in_env))
            if declared:
                extracted |= {(unit, name, f) for f in found}
    hit = {(r["unit"], r["service"], r["depends_on"]) for r in rows if r["extracted"]}
    missed = [r for r in rows if not r["extracted"]]
    summary = dict(edges=len(edges), units=len({u for u, _, _ in edges}),
                   clients=len({(u, s) for u, s, _ in edges}), extracted=len(hit),
                   recall=round(len(hit) / len(edges), 3),
                   missed_named_in_environment=sum(r["named_in_environment"] for r in missed),
                   missed_not_in_environment=sum(not r["named_in_environment"] for r in missed),
                   extracted_of_declaring_services=len(extracted),
                   agreement=round(len(extracted & edges) / len(extracted), 3) if extracted else None,
                   by_corpus={k: dict(edges=v, extracted=sum(1 for r in rows if r["extracted"] and r["unit"].startswith(
                       rw.REPOS["awesome-compose"]) == (k == "awesome-compose")))
                              for k, v in Counter("awesome-compose" if u.startswith(rw.REPOS["awesome-compose"])
                                                  else "apps-compose" for u, _, _ in edges).items()})
    json.dump(dict(summary=summary, edges=rows, extracted_not_declared=sorted("::".join(x) for x in extracted - edges)),
              open(ROOT / "results" / "dependency_recall.json", "w"), indent=1)
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
