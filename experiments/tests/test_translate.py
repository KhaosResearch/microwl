"""Unit tests of the translators, independent of the validation pipeline.

Each test translates a small hand-written descriptor and compares the extracted facts with the facts
written by hand from the platform documentation (a gold standard per construct). Run from experiments/:

  python -m unittest discover -s tests -v
"""
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from translate import (compose_to_configs, ecs_cfn_doc_to_configs, env_dependencies, image_tag,  # noqa: E402
                       k8s_group_to_configs, k8s_canon)


def k8s(text, source="unit"):
    return {c.id: c for c in k8s_group_to_configs([d for d in yaml.safe_load_all(text) if d], source)}


def compose(text):
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "compose.yaml"
        p.write_text(text)
        return {c.id: c for c in compose_to_configs(p, Path(d))}


DEPLOY = """
apiVersion: apps/v1
kind: Deployment
metadata: {name: api}
spec:
  replicas: 3
  template:
    metadata: {labels: {app: api}}
    spec:
      containers:
      - name: api
        image: registry.example.org/team/api:1.4.2
        ports: [{containerPort: 8080, name: http}, {containerPort: 9090}]
        livenessProbe: {httpGet: {port: http}}
        readinessProbe: {tcpSocket: {port: 9090}}
        resources: {limits: {memory: 256Mi}}
        env:
        - {name: DB_URL, value: "postgres://db:5432/shop"}
        - {name: CACHE_HOST, value: cache}
        - {name: CACHE_PORT, value: "6379"}
        - {name: QUEUE, value: "broker.messaging:5672"}
        - {name: EXTERNAL, value: "https://api.example.com/v1"}
        - {name: LOCAL, value: "http://localhost:8080"}
        - {name: FROM_VAR, value: "http://$(OTHER):80"}
        envFrom: [{configMapRef: {name: api-config}}]
        volumeMounts: [{name: data, mountPath: /data}]
      volumes: [{name: data, persistentVolumeClaim: {claimName: api-data}}]
---
apiVersion: v1
kind: ConfigMap
metadata: {name: api-config}
data: {PAYMENT_SERVICE: payment}
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata: {name: api-data}
spec: {accessModes: [ReadWriteOnce], resources: {requests: {storage: 1Gi}}}
---
apiVersion: v1
kind: Service
metadata: {name: api}
spec:
  type: NodePort
  selector: {app: api}
  ports: [{port: 80, targetPort: http, nodePort: 30080}, {port: 9090}]
---
apiVersion: v1
kind: Service
metadata: {name: orphan}
spec:
  selector: {app: nothing}
  ports: [{port: 80}]
---
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata: {name: web}
spec:
  rules:
  - http:
      paths:
      - path: /
        pathType: Prefix
        backend: {service: {name: api, port: {number: 80}}}
"""

STATEFUL = """
apiVersion: apps/v1
kind: StatefulSet
metadata: {name: db}
spec:
  replicas: 2
  template:
    metadata: {labels: {app: db}}
    spec:
      containers:
      - {name: db, image: postgres, ports: [{containerPort: 5432, hostPort: 15432}]}
  volumeClaimTemplates:
  - metadata: {name: data}
    spec: {accessModes: [ReadWriteOncePod], resources: {requests: {storage: 5Gi}}}
"""

COMPOSE = """
services:
  web:
    image: nginx:1.27
    ports: ["8080:80", {target: 443, published: 8443}]
    environment:
      API_URL: http://api:8080/v1
      SEARCH_HOST: search
      REDIS: redis:6379
    deploy: {replicas: 2, resources: {limits: {memory: 512M}}}
  api:
    image: shop/api
    expose: ["8080"]
    environment: ["SELF=http://api:8080", "DB=db:5432"]
    volumes: ["pgdata:/var/lib/data", "./config:/config"]
    depends_on: [db]
    networks: {backend: {aliases: [api-internal]}}
  db:
    image: postgres@sha256:0123
volumes: {pgdata: {}}
"""

CFN = {
    "Resources": {
        "TaskDef": {"Type": "AWS::ECS::TaskDefinition", "Properties": {
            "NetworkMode": "awsvpc", "RequiresCompatibilities": ["FARGATE"], "Memory": "1024",
            "ContainerDefinitions": [{"Name": "app", "Image": "repo/app:2", "Memory": 512,
                                      "PortMappings": [{"ContainerPort": 3000}]}]}},
        "Service": {"Type": "AWS::ECS::Service", "Properties": {
            "TaskDefinition": {"Ref": "TaskDef"}, "DesiredCount": 2,
            "LoadBalancers": [{"ContainerName": "app", "ContainerPort": 8080,
                               "TargetGroupArn": {"Ref": "TargetGroup"}}]}},
    }
}


class ImageTags(unittest.TestCase):
    def test_tags(self):
        self.assertEqual(image_tag("nginx"), "latest")
        self.assertEqual(image_tag("nginx:1.27"), "1.27")
        self.assertEqual(image_tag("registry.example.org:5000/team/api"), "latest")
        self.assertEqual(image_tag("postgres@sha256:0123"), "sha256:0123")
        self.assertIsNone(image_tag("${REGISTRY}/api:${TAG}"))


class Dependencies(unittest.TestCase):
    def test_env_values(self):
        deps = env_dependencies({"A_URL": "http://a:80/x", "B": "b:9000", "C_HOST": "c", "C_PORT": "7",
                                 "NAME": "plain", "IP": "http://10.0.0.1:80", "EXT": "https://x.example.com"},
                                k8s_canon("default", {"default"}))
        self.assertEqual({(d.host, d.port, d.key) for d in deps},
                         {("a.default", 80, "A_URL"), ("b.default", 9000, "B"), ("c.default", 7, "C_HOST")})


class Kubernetes(unittest.TestCase):
    def setUp(self):
        self.c = k8s(DEPLOY)
        self.w = self.c["unit::Deployment/api"]

    def test_workload_facts(self):
        w = self.w
        self.assertEqual(w.replicas, 3)
        self.assertEqual(w.image_tag, "1.4.2")
        self.assertEqual(sorted(w.container_ports), [8080, 9090])
        self.assertEqual(sorted(w.probe_ports), [8080, 9090])          # named probe port resolved
        self.assertEqual(w.memory_limit, "256Mi")

    def test_service_ports_and_named_target(self):
        ports = {(p.exposed, p.target, p.node_port) for p in self.w.ports}
        self.assertEqual(ports, {(80, 8080, 30080), (9090, 9090, None)})

    def test_shared_storage(self):
        self.assertEqual([(s.access_mode, s.size, s.scope) for s in self.w.storage], [("ReadWriteOnce", "1Gi", "shared")])

    def test_dependencies(self):
        deps = {(d.host, d.port) for d in self.w.dependencies}
        # localhost, external domains, and values with variable references are ignored; the ConfigMap is read.
        # broker.messaging is not resolved: no object of the group declares the namespace messaging, so the
        # host cannot be told apart from an external domain
        self.assertEqual(deps, {("db.default", 5432), ("cache.default", 6379), ("payment.default", None)})

    def test_dependency_in_other_namespace(self):
        w = k8s(DEPLOY + "---\napiVersion: v1\nkind: Namespace\nmetadata: {name: messaging}\n")["unit::Deployment/api"]
        self.assertIn(("broker.messaging", 5672), {(d.host, d.port) for d in w.dependencies})

    def test_endpoints(self):
        api, orphan = self.c["unit::Service/api"], self.c["unit::Service/orphan"]
        self.assertEqual(api.names, ["api.default"])
        self.assertEqual(api.routes_to, ["unit::Deployment/api"])
        self.assertEqual(orphan.routes_to, [])
        self.assertTrue(orphan.selector)

    def test_ingress(self):
        ing = self.c["unit::Ingress/web"]
        self.assertEqual([(d.host, d.port) for d in ing.dependencies], [("api.default", 80)])

    def test_statefulset(self):
        w = k8s(STATEFUL)["unit::StatefulSet/db"]
        self.assertEqual(w.image_tag, "latest")
        self.assertEqual([(s.access_mode, s.scope) for s in w.storage], [("ReadWriteOncePod", "perReplica")])
        self.assertEqual([p.host_port for p in w.ports], [15432])
        self.assertIsNone(w.memory_limit)


class Compose(unittest.TestCase):
    def setUp(self):
        self.c = compose(COMPOSE)

    def test_web(self):
        w = self.c["compose.yaml::web"]
        self.assertEqual(w.replicas, 2)
        self.assertEqual(w.memory_limit, "512M")
        self.assertEqual({(p.exposed, p.target, p.host_port) for p in w.ports}, {(8080, 80, 8080), (8443, 443, 8443)})
        self.assertEqual({(d.host, d.port) for d in w.dependencies}, {("api", 8080), ("search", None), ("redis", 6379)})

    def test_api(self):
        a = self.c["compose.yaml::api"]
        self.assertEqual(a.container_ports, [8080])
        self.assertEqual(a.image_tag, "latest")
        self.assertEqual([s.scope for s in a.storage], ["shared"])      # named volume only, not the bind mount
        self.assertEqual({(d.host, d.port) for d in a.dependencies}, {("db", 5432)})   # not on itself
        self.assertIsNone(a.replicas)

    def test_endpoint_names(self):
        e = self.c["compose.yaml::api@endpoint"]
        self.assertEqual(sorted(e.names), ["api", "api-internal"])
        self.assertEqual([p.exposed for p in e.ports], [8080])

    def test_digest(self):
        self.assertEqual(self.c["compose.yaml::db"].image_tag, "sha256:0123")


class ECS(unittest.TestCase):
    def test_service(self):
        cfgs = ecs_cfn_doc_to_configs(CFN, "stack.yaml")
        w = [c for c in cfgs if c.kind == "workload"]
        self.assertEqual(len(w), 1)
        self.assertEqual(w[0].replicas, 2)
        self.assertEqual(w[0].container_ports, [3000])
        self.assertEqual([p.target for p in w[0].ports if p.target is not None], [8080])
        self.assertIsNotNone(w[0].memory_limit)


if __name__ == "__main__":
    unittest.main()
