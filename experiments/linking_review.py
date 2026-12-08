"""Every correspondence asserted by the linking step of cross_platform.py, for manual review (RQ3).

For each of the seven Kubernetes-Compose pairs, the script lists the linked workloads (with the rule
that linked them: same name, possibly without a shared prefix, or unique image) and the workloads left
without a counterpart. The manual verdict on every image-based link and every unlinked workload is
recorded in LINK_REVIEW; links by name were checked by reading the two names and images.

Usage: python linking_review.py <corpora_dir>
Writes results/linking.json.
"""
import json

import cross_platform as xp
from microwl_lib import ROOT

# Manual review: every link joins the same service of the application (the four image-based links are
# jaeger/jaeger-agent, eshop-webhooks-web/webhooks-client, eshop-sql-data/sqldata, and
# eshop-nosql-data/nosqldata). Three services of eShopOnContainers have a counterpart that linking
# missed, because their names differ and their images are not unique. The other unlinked workloads
# have no counterpart: they are the X6 findings classified as architecture or intentional.
LINK_REVIEW = dict(incorrect_links=[],
                   missed_links=[["eShopOnContainers", "eshop-apigwms", "mobileshoppingapigw"],
                                 ["eShopOnContainers", "eshop-apigwws", "webshoppingapigw"],
                                 ["eShopOnContainers", "eshop-basket-data", "basketdata"]])


def main():
    out, total = [], dict(links=0, by_name=0, by_image=0)
    for app, (kkey, krel), (ckey, crel), incomplete in xp.PAIRS:
        k8s, _ = xp.load_k8s(kkey, krel, incomplete)
        compose, _ = xp.load_compose(ckey, crel)
        pairs = xp.link(k8s, compose)
        byid = {c.id: c for c in k8s + compose}
        kw = [c for c in k8s if c.kind == "workload"]
        cw = [c for c in compose if c.kind == "workload"]
        kn, cn = xp.strip_prefix([xp.short(c) for c in kw]), xp.strip_prefix([xp.short(c) for c in cw])
        rows = []
        for a, b in pairs:
            ka, cb = xp.short(byid[a]), xp.short(byid[b])
            rule = "name" if {ka, kn[ka]} & {cb, cn[cb]} else "image"
            rows.append(dict(kubernetes=ka, compose=cb, rule=rule, image_k8s=byid[a].image, image_compose=byid[b].image))
        lk, lc = {a for a, _ in pairs}, {b for _, b in pairs}
        out.append(dict(application=app, links=rows,
                        unlinked_kubernetes=sorted(xp.short(c) for c in kw if c.id not in lk),
                        unlinked_compose=sorted(xp.short(c) for c in cw if c.id not in lc)))
        total["links"] += len(rows)
        total["by_name"] += sum(r["rule"] == "name" for r in rows)
        total["by_image"] += sum(r["rule"] == "image" for r in rows)
    n = total["links"]
    total.update(precision=round((n - len(LINK_REVIEW["incorrect_links"])) / n, 3),
                 recall=round((n - len(LINK_REVIEW["incorrect_links"])) / (n + len(LINK_REVIEW["missed_links"])), 3))
    json.dump(dict(total=total, review=LINK_REVIEW, applications=out), open(ROOT / "results" / "linking.json", "w"), indent=1)
    print(json.dumps(total))


if __name__ == "__main__":
    main()
