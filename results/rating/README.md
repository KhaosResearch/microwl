# Guide for the second rater

You are asked to label, independently, the decisions on which the paper's precision and detection
figures rest. You should not have taken part in building MicrOWL.

**Do not open the folder `key/`.** It holds the labels of the first rater. It is only read by
`python experiments/rating_sheets.py agree` once you have filled the sheets. Do not discuss individual
items with the authors until you have finished. Write every label in the empty columns of the CSV files.
Use the `notes` column for doubts.

Expected effort: about one day. The commit sheets are the longest, but most commits can be judged from
their diff on GitHub.

## Fault categories (M*k* violates constraint S*k*)

Use these categories in `fix_commits_sample.csv` and `fix_commits_accepted.csv`. A commit belongs to a
category only if the faulty version (the parent) violates the constraint and the commit removes the
violation.

| Category | The faulty version... |
|---|---|
| M1 | has more than one replica sharing a ReadWriteOnce volume |
| M2 | has a Service (or ECS service) target port that matches no declared container port |
| M3 / M4 | has a NodePort below 30000 / above 32767 |
| M5 | requests a ReadWriteOnce volume for a workload with zero replicas |
| M7 | binds a fixed host port in a workload with more than one replica |
| M8 | has two Services with the same NodePort, or two Compose services publishing the same host port |
| M9 | has a client that uses a port that the service it names does not serve |
| M10 | has a client that names a service that the deployment does not provide |
| M11 | uses an image without tag, or `latest`, in a workload with more than one replica |
| M12 | has a Service whose selector matches no workload |
| M13 | has an Ingress backend that names a missing Service, or a port that the Service does not serve |
| M14 | has a probe on a port that is not a declared container port |
| M15 | has more than one replica sharing a ReadWriteOncePod volume |
| M16 | declares no memory limit for a container |

Only plain Kubernetes manifests and Docker Compose files count (not Helm templates).

## Sheets

**`fix_commits_sample.csv`** (100 commits returned by generic searches such as *fix docker-compose*).
For each commit, fill `in_scope` (`yes`/`no`). If yes, give the `category` (M1–M16). If no, give one
`label`:

- `schema/syntax`: invalid YAML, wrong field names or types, deprecated API versions;
- `env-value`: a wrong value of an environment variable or command argument;
- `image`: a wrong image name or tag;
- `ports-other`: a port change that is not one of the categories;
- `volumes-paths`: wrong volumes, mounts, or paths;
- `security`: security settings (privileges, secrets, users);
- `labels-other`: labels or selectors, not M12;
- `networking-other`: networks, DNS, Ingress, not M13;
- `other`: anything else.

**`fix_commits_accepted.csv`** (60 commits found by searching for the categories). Give the `category`
(M1–M16) that the commit fixes, or `none` if it fixes no fault of the categories (then explain in
`reason`). The `files` column lists the descriptors of the deployment unit.

**`corpus_findings.csv`** (12 elements of public repositories that MicrOWL reports as errors). Open the
`source` at the commit given in `results/real_world.json` and give one `outcome`:

- `genuine`: the fault would break the deployment (a closed port, a missing service, a port conflict);
- `wrong declaration`: a declared port is wrong, but traffic still works;
- `declaration gap`: the container uses a port it does not declare;
- `intentional`: the configuration is deliberate (e.g. a single-node design);
- `false positive`: the constraint does not hold (e.g. the selected pods are deployed elsewhere);
- `benign`: the constraint holds but has no consequence.

**`cross_platform.csv`** (139 findings that compare the Kubernetes and Compose descriptors of the same
application). Give one `outcome`:

- `version`: the two versions run different versions of the same image;
- `architecture`: the two versions deploy different sets of services (one is outdated);
- `declaration`: the ports declared in one version are incomplete or wrong, without affecting traffic;
- `intentional`: a helper deployed only for local development;
- `linking`: the two services correspond, but MicrOWL failed to link them;
- `translation`: MicrOWL misread the descriptors.

**`translation_check.csv`** (30 workloads, 10 per platform). Compare the `facts` that the translators
extracted with the descriptor, and count the `correct`, `incorrect`, and `missing` facts.

## Afterwards

Run `python experiments/rating_sheets.py agree`. It writes `agreement.json` with the agreement, Cohen's
kappa, and the list of disagreements of every sheet. Disagreements are then discussed by both raters,
and the resolution of each is recorded in `resolution.csv` (id, sheet, final label, reason).
