"""Consistency between the descriptors of the same application on different platforms.

Several reference applications publish the same deployment for Kubernetes and for Docker Compose.
Because MicrOWL describes both with the same abstract layer, the two versions can be compared
without writing format-specific code. This script

  1. builds a separate ontology module, ontology/microwl-xplat.owl, which imports MicrOWL without
     modifying it and adds two symmetric object properties, correspondsTo (between microservices)
     and correspondsToUnit (between deployment units), and the catalog entries of seven
     cross-platform constraints X1-X7;
  2. writes their closed-world SHACL shapes, shapes/microwl-shapes-xplat.ttl. The shapes are written
     once over the abstract layer and never mention a platform, so they apply to any pair of
     platforms. X7 uses the dependsOn relations inferred by rules D1 and D2;
  3. translates the Kubernetes and Compose descriptors of every application, links the two units
     (correspondsToUnit) and the workloads with the same name (correspondsTo; a prefix shared by all
     workloads of a unit, such as "teastore-", is ignored), reasons with Pellet (the core SWRL rules
     and the symmetric properties of the module), and evaluates the shapes over the reasoned graph;
  4. writes results/cross_platform.json with every finding and the number of comparable pairs per
     constraint, for manual inspection.

  X1  corresponding microservices run different images (repository, after the canonical Docker
      normalization: docker.io/ and library/ removed)
  X2  they run the same image with different tags (a missing tag counts as latest)
  X3  one of them listens on a port (container or target port) on which the other does not
  X4  both declare replicas, and the numbers differ
  X5  both declare a memory limit, and the limits differ
  X6  a microservice of a unit that has a corresponding unit has no counterpart in it
  X7  a microservice depends on another one, but its counterpart does not depend on the
      counterpart of the latter

All constraints are warnings: a difference between two versions may be intended (a development
configuration that differs from production), and the manual inspection decides.

Usage: python cross_platform.py <corpora_dir>   (corpora checked out as for real_world.py, with the
       Helm charts rendered into <corpora_dir>/rendered/)
"""
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

import rdflib
from rdflib import RDF, RDFS, OWL, URIRef, Literal

import real_world as rw
from microwl_lib import ROOT, MW, OMSAC, PelletValidator, reasoned_graph, element_names, safe, make_tbox_without_rule
import yaml
from translate import k8s_group_to_configs, compose_to_configs, load_k8s_docs, merge_compose, is_templated

MODULE = ROOT / "ontology" / "microwl-xplat.owl"
SHAPES = Path(__file__).resolve().parent / "shapes" / "microwl-shapes-xplat.ttl"
XP = "http://www.khaos.uma.es/microwl/xplat/"
# Pairs of descriptors published by the same application for Kubernetes and for Docker Compose, for
# the same purpose (repository key of real_world.REPOS or "rendered", files). The Kubernetes
# quickstart of TrainTicket installs its databases from Helm charts that are not translated, so
# that unit is marked as incomplete. eShopOnContainers is deployed on Kubernetes with one Helm
# chart per service; the charts are rendered as its deploy-all.sh script installs them (see README).
PAIRS = [
    ("TrainTicket (Jaeger)", ("trainticket", ["deployment/kubernetes-manifests/k8s-with-jaeger/ts-deployment-part1.yml",
                                              "deployment/kubernetes-manifests/k8s-with-jaeger/ts-deployment-part2.yml",
                                              "deployment/kubernetes-manifests/k8s-with-jaeger/ts-deployment-part3.yml"]),
     ("trainticket", ["deployment/docker-compose-manifests/docker-compose-with-jaeger.yml"]), False),
    ("TrainTicket (quickstart)", ("trainticket", ["deployment/kubernetes-manifests/quickstart-k8s/yamls/deploy.yaml.sample",
                                                  "deployment/kubernetes-manifests/quickstart-k8s/yamls/svc.yaml"]),
     ("trainticket", ["deployment/docker-compose-manifests/quickstart-docker-compose.yml"]), True),
    ("Hotel Reservation", ("deathstarbench", ["hotelReservation/kubernetes"]),
     ("deathstarbench", ["hotelReservation/docker-compose.yml"]), False),
    ("Social Network", ("rendered", ["dsb-socialnetwork.yaml"]), ("deathstarbench", ["socialNetwork/docker-compose.yml"]), False),
    ("Media Microservices", ("rendered", ["dsb-mediamicroservices.yaml"]),
     ("deathstarbench", ["mediaMicroservices/docker-compose.yml"]), False),
    ("TeaStore", ("teastore", ["examples/kubernetes/teastore-clusterip.yaml"]),
     ("teastore", ["examples/docker/docker-compose_default.yaml"]), False),
    ("eShopOnContainers", ("rendered", ["eshop-k8s.yaml"]),
     ("eshop", ["src/docker-compose.yml", "src/docker-compose.override.yml"]), False),
]
CONSTRAINTS = {
    "X1": "corresponding microservices run different images",
    "X2": "corresponding microservices run the same image with different tags",
    "X3": "a microservice listens on a port on which its counterpart does not",
    "X4": "corresponding microservices declare different numbers of replicas",
    "X5": "corresponding microservices declare different memory limits",
    "X6": "a microservice has no counterpart in the corresponding deployment unit",
    "X7": "a dependency of a microservice has no counterpart among the dependencies of its counterpart",
}

# canonical image name: without the docker.io/ registry, the library/ namespace, the tag, and the digest
CANON = 'REPLACE(REPLACE(REPLACE(str(?{v}), "@.*$", ""), ":[^:/]*$", ""), "^(docker[.]io/)?(library/)?", "")'
LPORT = "{{ {s} mw:hasContainerSpec/mw:hasContainerPort {p} }} UNION {{ {s} mw:hasNetworkSpec/mw:hasTargetPort {p} }}"
QUERIES = {
    "X1": ("{?mine} / {?theirs}", f'''$this xp:correspondsTo ?o .
      $this mw:hasContainerSpec/mw:hasContainerImage ?a . ?o mw:hasContainerSpec/mw:hasContainerImage ?b .
      FILTER(!CONTAINS(str(?a), "${{") && !CONTAINS(str(?b), "${{"))
      BIND({CANON.format(v="a")} AS ?mine) BIND({CANON.format(v="b")} AS ?theirs)
      FILTER(?mine != ?theirs)'''),
    "X2": ("{?image}: tag {?t1} / {?t2}", f'''$this xp:correspondsTo ?o .
      $this mw:hasContainerSpec ?c1 . ?o mw:hasContainerSpec ?c2 .
      ?c1 mw:hasContainerImage ?a ; mw:hasImageTag ?t1 . ?c2 mw:hasContainerImage ?b ; mw:hasImageTag ?t2 .
      FILTER(!CONTAINS(str(?a), "${{") && !CONTAINS(str(?b), "${{") && !CONTAINS(str(?t1), "${{") && !CONTAINS(str(?t2), "${{"))
      BIND({CANON.format(v="a")} AS ?image)
      FILTER(?image = {CANON.format(v="b")} && str(?t1) != str(?t2))'''),
    "X3": ("port {?p} is not a port of {?o}", f'''$this xp:correspondsTo ?o .
      {LPORT.format(s="$this", p="?p")}
      FILTER EXISTS {{ {LPORT.format(s="?o", p="?any")} }}
      FILTER NOT EXISTS {{ {LPORT.format(s="?o", p="?q")} FILTER(?q = ?p) }}'''),
    "X4": ("{?r1} / {?r2} replicas", '''$this xp:correspondsTo ?o .
      $this mw:hasWorkloadSpec/mw:hasReplicas ?r1 . ?o mw:hasWorkloadSpec/mw:hasReplicas ?r2 . FILTER(?r1 != ?r2)'''),
    "X5": ("memory limit {?l1} / {?l2}", '''$this xp:correspondsTo ?o .
      $this mw:hasContainerSpec/mw:hasMemoryLimit ?l1 . ?o mw:hasContainerSpec/mw:hasMemoryLimit ?l2 .
      FILTER(str(?l1) != str(?l2))'''),
    "X6": ("no counterpart in {?v}", '''$this mw:inDeployment ?u . ?u xp:correspondsToUnit ?v .
      FILTER NOT EXISTS { ?v mw:isIncomplete true }
      FILTER NOT EXISTS { $this xp:correspondsTo ?o }'''),
    "X7": ("depends on {?t}, but {?o} does not depend on {?t2}", '''$this xp:correspondsTo ?o ; mw:dependsOn ?t .
      ?t xp:correspondsTo ?t2 .
      FILTER NOT EXISTS { ?o mw:dependsOn ?t2 }'''),
}
# pairs on which each constraint can be evaluated (both members provide the facts it compares)
COMPARABLE = {
    "X1": 'FILTER EXISTS { ?m mw:hasContainerSpec/mw:hasContainerImage ?a FILTER(!CONTAINS(str(?a), "${")) } '
          'FILTER EXISTS { ?o mw:hasContainerSpec/mw:hasContainerImage ?b FILTER(!CONTAINS(str(?b), "${")) }',
    "X2": 'FILTER EXISTS { ?m mw:hasContainerSpec ?c1 . ?c1 mw:hasImageTag ?t1 ; mw:hasContainerImage ?a '
          'FILTER(!CONTAINS(str(?a), "${") && !CONTAINS(str(?t1), "${")) } '
          'FILTER EXISTS { ?o mw:hasContainerSpec ?c2 . ?c2 mw:hasImageTag ?t2 ; mw:hasContainerImage ?b '
          'FILTER(!CONTAINS(str(?b), "${") && !CONTAINS(str(?t2), "${")) }',
    "X3": f"FILTER EXISTS {{ {LPORT.format(s='?m', p='?a')} }} FILTER EXISTS {{ {LPORT.format(s='?o', p='?b')} }}",
    "X4": "?m mw:hasWorkloadSpec/mw:hasReplicas ?a . ?o mw:hasWorkloadSpec/mw:hasReplicas ?b .",
    "X5": "?m mw:hasContainerSpec/mw:hasMemoryLimit ?a . ?o mw:hasContainerSpec/mw:hasMemoryLimit ?b .",
    "X7": "FILTER EXISTS { ?m mw:dependsOn ?a } FILTER EXISTS { ?o mw:dependsOn ?b }",
}


# Manual inspection of every finding (outcome per application, constraint, and element pattern):
#   version       the two versions run different versions of the same image
#   architecture  the two versions deploy different sets of services (one of them is outdated)
#   declaration   the ports declared in one version are incomplete or wrong; traffic is not affected
#   intentional   a helper deployed only for local development (a DNS server, a log viewer), or the Redis
#                 keystore that shares data-protection keys among Kubernetes replicas (second rater;
#                 results/rating/resolution.csv)
#   linking       the two services correspond, but their names differ and their image is not unique
#   translation   the Kubernetes version reaches the service through its Ingress (http://localhost/...), which
#                 the translator does not read as a dependency
INSPECTION = [
    ("*", "X2", ".*", "version"),
    ("*", "X3", ".*", "declaration"),
    ("*", "X7", ".*", "translation"),
    ("Media Microservices", "X6", "dns-media$", "intentional"),
    ("eShopOnContainers", "X6", "seq$", "intentional"),
    ("eShopOnContainers", "X6", "keystore-data$", "intentional"),
    ("eShopOnContainers", "X6", "(apigw|basket-?data)", "linking"),
    ("*", "X6", ".*", "architecture"),
]


def inspect(app, f):
    for a, cid, pattern, outcome in INSPECTION:
        if a in ("*", app) and cid == f["constraint"] and re.search(pattern, f["element"]):
            return outcome
    return "not inspected"


def build_module():
    g = rdflib.Graph()
    mw, xp = rdflib.Namespace(MW), rdflib.Namespace(XP)
    ont = URIRef(XP.rstrip("/"))
    g.add((ont, RDF.type, OWL.Ontology))
    g.add((ont, OWL.imports, URIRef(MW.rstrip("/"))))
    g.add((ont, RDFS.comment, Literal("Cross-platform consistency module of MicrOWL: correspondences between the "
                                      "descriptions of the same application on different platforms.", lang="en")))
    for p, dom, comment in ((xp.correspondsTo, URIRef(OMSAC + "Microservice"),
                             "The two microservices describe the same service of an application on different platforms."),
                            (xp.correspondsToUnit, mw.DeploymentUnit,
                             "The two deployment units describe the same application on different platforms.")):
        g.add((p, RDF.type, OWL.ObjectProperty)); g.add((p, RDF.type, OWL.SymmetricProperty))
        g.add((p, RDFS.domain, dom)); g.add((p, RDFS.range, dom)); g.add((p, RDFS.comment, Literal(comment, lang="en")))
    for cid, text in CONSTRAINTS.items():
        c = xp[f"Constraint_{cid}"]
        g.add((c, RDF.type, OWL.NamedIndividual)); g.add((c, RDF.type, mw.WarningConstraint))
        g.add((c, mw.hasConstraintId, Literal(cid))); g.add((c, RDFS.comment, Literal(text[0].upper() + text[1:] + ".", lang="en")))
    g.serialize(str(MODULE), format="xml")


def build_shapes():
    out = f'''@prefix sh:    <http://www.w3.org/ns/shacl#> .
@prefix xsd:   <http://www.w3.org/2001/XMLSchema#> .
@prefix owl:   <http://www.w3.org/2002/07/owl#> .
@prefix omsac: <http://www.semanticweb.org/ontologyOfMicroservicesArchitecture/> .
@prefix ex:    <http://www.khaos.uma.es/microwl/shapes/> .

# Cross-platform consistency constraints X1-X7 (generated by experiments/cross_platform.py).
# Evaluated over the graph reasoned by Pellet with the module microwl-xplat.owl; every message
# starts with the identifier of the constraint. All of them are warnings.
ex:xplat a owl:Ontology ;
  sh:declare [ sh:prefix "mw" ; sh:namespace "{MW}"^^xsd:anyURI ] ,
             [ sh:prefix "xp" ; sh:namespace "{XP}"^^xsd:anyURI ] .

ex:CrossPlatformShape a sh:NodeShape ;
  sh:targetClass omsac:Microservice ;
  sh:severity sh:Warning ;
'''
    parts = []
    for cid, (msg, body) in QUERIES.items():
        vs = ["$this"] + ["?" + v for v in dict.fromkeys(re.findall(r"[{][?](\w+)[}]", msg))]
        parts.append(f'''  sh:sparql [ sh:prefixes ex:xplat ; sh:message "{cid}: {msg}" ;
    sh:select """SELECT {" ".join(vs)} WHERE {{
      {body} }}""" ]''')
    SHAPES.write_text(out + " ;\n".join(parts) + " .\n")


def strip_prefix(names):
    """Names without a prefix that ends in '-' and is shared by every name of the unit."""
    first = [n.split("-", 1)[0] + "-" for n in names]
    if len(names) > 1 and len(set(first)) == 1 and all("-" in n for n in names):
        p = first[0]
        return {n: n[len(p):] for n in names}
    return {n: n for n in names}


def short(c):
    return c.id.split("::")[-1].split("/")[-1].lower()


def link(k8s, compose):
    """correspondsTo pairs (Kubernetes id, Compose id) between workloads with the same name; a prefix
    shared by every workload of one unit (e.g. "teastore-") is ignored when the names differ only by it."""
    kw = [c for c in k8s if c.kind == "workload"]
    cw = [c for c in compose if c.kind == "workload"]
    kn, cn = strip_prefix([short(c) for c in kw]), strip_prefix([short(c) for c in cw])
    pairs = []
    for c in kw:
        a = short(c)
        exact = [d for d in cw if short(d) == a]
        loose = [d for d in cw if {a, kn[a]} & {short(d), cn[short(d)]}]
        pairs += [(c.id, d.id) for d in (exact or loose)]
    # workloads left without a counterpart are linked when they are the only ones of their unit that
    # run a given image (e.g. sqldata and eshop-sql-data, both running the SQL Server image)
    linked_k, linked_c = {a for a, _ in pairs}, {b for _, b in pairs}
    def by_image(ws, linked):
        out = {}
        for w in ws:
            if w.image and "${" not in w.image:
                out.setdefault(canon(w.image), []).append(w)
        return {i: v[0] for i, v in out.items() if len(v) == 1 and v[0].id not in linked}
    ki, ci = by_image(kw, linked_k), by_image(cw, linked_c)
    pairs += [(ki[i].id, ci[i].id) for i in sorted(set(ki) & set(ci))]
    return pairs


def canon(image):
    """Canonical image name, as in the shapes: without docker.io/, library/, tag, and digest."""
    i = re.sub(r"@.*$", "", image)
    i = re.sub(r":[^:/]*$", "", i)
    return re.sub(r"^(docker[.]io/)?(library/)?", "", i)


def validate(cfgs, pairs, units):
    """Pellet with the core rules and the module, then the cross-platform shapes over the reasoned graph."""
    from owlready2 import World, sync_reasoner_pellet
    tbox = ROOT / "ontology" / "microwl-tbox-noS2.owl"
    if not tbox.exists():
        make_tbox_without_rule(ROOT / "ontology" / "microwl-tbox.owl", tbox, "S2_PortAlignmentConsistency")
    v = PelletValidator(tbox)
    w = World()
    onto = w.get_ontology("file://" + str(tbox)).load()
    mod = w.get_ontology("file://" + str(MODULE)).load()
    v._populate(onto, cfgs)
    xp, mw, om = mod.get_namespace(XP), onto.get_namespace(MW), onto.get_namespace(OMSAC)
    with mod:
        for a, b in pairs:   # asserted in one direction only: Pellet infers the other
            om.Microservice(f"ms_{safe(a)}", namespace=mw).correspondsTo.append(om.Microservice(f"ms_{safe(b)}", namespace=mw))
        for a, b in units:   # the units are individuals of the working ontology (see PelletValidator._populate)
            mw.DeploymentUnit(f"du_{safe(a)}", namespace=onto).correspondsToUnit.append(mw.DeploymentUnit(f"du_{safe(b)}", namespace=onto))
    t0 = time.perf_counter()
    with mod:
        sync_reasoner_pellet(w, infer_property_values=True, infer_data_property_values=True, debug=0)
    t_reason = time.perf_counter() - t0
    v.world, v.onto = w, onto
    g = reasoned_graph(v)
    import pyshacl
    shapes = rdflib.Graph().parse(str(SHAPES), format="turtle")
    t0 = time.perf_counter()
    _, report, _ = pyshacl.validate(g, shacl_graph=shapes, inference="none", advanced=True, allow_warnings=True)
    t_shacl = time.perf_counter() - t0
    SH = rdflib.Namespace("http://www.w3.org/ns/shacl#")
    names = element_names(cfgs)
    found = []
    for r in report.subjects(SH.focusNode, None):
        focus = re.split(r"[/#]", str(report.value(r, SH.focusNode)))[-1]
        msg = str(report.value(r, SH.resultMessage) or "")
        msg = re.sub(r"http://www\.khaos\.uma\.es/microwl/(ms_|du_)?", "", msg)
        found.append(dict(element=names.get(focus, focus), constraint=msg.split(":", 1)[0], message=msg))
    q = "PREFIX mw: <%s> PREFIX xp: <%s> SELECT (COUNT(*) AS ?n) WHERE { ?m xp:correspondsTo ?o . %s }"
    comparable = {cid: int(next(iter(g.query(q % (MW, XP, body))))[0]) // 2 for cid, body in COMPARABLE.items()}
    depends = int(next(iter(g.query("PREFIX mw: <%s> SELECT (COUNT(*) AS ?n) WHERE { ?a mw:dependsOn ?b }" % MW)))[0])
    return found, comparable, depends, t_reason, t_shacl


def load_k8s(key, rel, incomplete):
    r = rw.repo_dir(key)
    files = []
    for x in rel:
        q = r / x
        files += sorted(f for f in q.rglob("*") if f.suffix in (".yaml", ".yml")) if q.is_dir() else [q]
    docs = [d for f in files for d in load_k8s_docs(f)]
    src = str((r / rel[0]).relative_to(rw.CORPORA))
    return k8s_group_to_configs(docs, src, incomplete=incomplete or any(is_templated(f) for f in files)), src


def interpolate(text, env):
    """Compose variable interpolation: ${VAR} and $VAR take the value of the .env file of the project;
    ${VAR:-default} and ${VAR-default} fall back to the default. Variables without a value are left
    as they are, and the facts that contain them are not compared (see the shapes)."""
    def sub(m):
        name, op, default = m.group(1) or m.group(4), m.group(2), m.group(3)
        if name in env:
            return env[name]
        return default if op is not None else m.group(0)
    return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?:(:?-)([^}]*))?\}|\$([A-Za-z_][A-Za-z0-9_]*)", sub, text)


def load_compose(key, rel):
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
        d = yaml.safe_load(interpolate((r / x).read_text(errors="ignore"), env))
        doc = d if doc is None else merge_compose(doc, d)
    return compose_to_configs(r / rel[0], rw.CORPORA, doc), str((r / rel[0]).relative_to(rw.CORPORA))


def main():
    build_module()
    build_shapes()
    results = []
    for app, (kkey, krel), (ckey, crel), incomplete in PAIRS:
        k8s, src = load_k8s(kkey, krel, incomplete)
        compose, csrc = load_compose(ckey, crel)
        pairs = link(k8s, compose)
        units = [(k8s[0].deployment, compose[0].deployment)]
        found, comparable, depends, t_reason, t_shacl = validate(k8s + compose, pairs, units)
        nk = sum(c.kind == "workload" for c in k8s)
        nc = sum(c.kind == "workload" for c in compose)
        res = dict(application=app, kubernetes=src, compose=csrc, kubernetes_incomplete=k8s[0].incomplete, workloads_k8s=nk,
                   workloads_compose=nc, pairs=len(pairs), comparable=comparable, depends_on=depends,
                   reasoning_s=round(t_reason, 2), shacl_s=round(t_shacl, 2),
                   findings=sorted(({**f, "outcome": inspect(app, f)} for f in found), key=lambda f: (f["constraint"], f["element"])),
                   by_constraint=dict(Counter(f["constraint"] for f in found)))
        results.append(res)
        print(json.dumps({k: v for k, v in res.items() if k != "findings"}), flush=True)
    # X1, X2, X4, and X5 are symmetric and reported on both members of a pair: count them per pair
    symmetric = {"X1", "X2", "X4", "X5"}
    def count(findings):
        c = Counter((f["constraint"], f["outcome"]) for f in findings)
        return {f"{k[0]} {k[1]}": (v // 2 if k[0] in symmetric else v) for k, v in sorted(c.items())}
    for r in results:
        r["by_outcome"] = count(r["findings"])
    total = dict(applications=len({r["application"].split(" (")[0] for r in results}), descriptor_pairs=len(results),
                 workloads_k8s=sum(r["workloads_k8s"] for r in results),
                 workloads_compose=sum(r["workloads_compose"] for r in results),
                 pairs=sum(r["pairs"] for r in results),
                 comparable={c: sum(r["comparable"][c] for r in results) for c in COMPARABLE},
                 by_outcome=count([f for r in results for f in r["findings"]]),
                 reasoning_s=round(sum(r["reasoning_s"] for r in results), 2),
                 shacl_s=round(sum(r["shacl_s"] for r in results), 2))
    print(json.dumps(total, indent=1))
    with open(ROOT / "results" / "cross_platform.json", "w") as f:
        json.dump(dict(total=total, applications=results), f, indent=1)


if __name__ == "__main__":
    main()
