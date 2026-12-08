# S2c, S10, S11, and S16 written directly over the Kubernetes manifests of one group
# (input: {"group": <id>, "incomplete": <bool>, "docs": [<manifest>, ...]}).
package native.kubernetes

import data.native.common
import rego.v1

workload_kinds := {"Deployment", "StatefulSet", "ReplicaSet", "ReplicationController", "DaemonSet"}

label := `^[a-z0-9]([a-z0-9_-]*[a-z0-9])?$`

ns(d) := object.get(object.get(d, "metadata", {}), "namespace", "default")

name(d) := object.get(object.get(d, "metadata", {}), "name", "unnamed")

workloads contains d if {
	some d in input.docs
	d.kind in workload_kinds
	count(containers(d)) > 0
}

containers(d) := [c | some c in object.get(object.get(object.get(d, "spec", {}), "template", {}), "spec", {}).containers; is_object(c)]

pod_labels(d) := object.get(object.get(object.get(object.get(d, "spec", {}), "template", {}), "metadata", {}), "labels", {})

id(d) := sprintf("%s::%s/%s", [input.group, d.kind, name(d)])

services contains s if {
	some s in input.docs
	s.kind == "Service"
}

container_ports(d) := {p.containerPort | some c in containers(d); some p in object.get(c, "ports", []); p.containerPort}

named_ports(d) := {p.name: p.containerPort | some c in containers(d); some p in object.get(c, "ports", []); p.name; p.containerPort}

selects(s, d) if {
	sel := object.get(object.get(s, "spec", {}), "selector", {})
	count(sel) > 0
	ns(s) == ns(d)
	labels := pod_labels(d)
	every k, v in sel { labels[k] == v }
}

target(p, _) := p.targetPort if is_number(p.targetPort)
target(p, _) := to_number(p.targetPort) if { is_string(p.targetPort); regex.match(`^[0-9]+$`, p.targetPort) }
target(p, named) := named[p.targetPort] if is_string(p.targetPort)
target(p, _) := p.port if not p.targetPort

# S2c: a Service forwards traffic to a port on which no container of the selected pods listens
violation contains [id(d), "S2c"] if {
	some d in workloads
	ports := container_ports(d)
	count(ports) > 0
	some s in services
	selects(s, d)
	some p in object.get(s.spec, "ports", [])
	t := target(p, named_ports(d))
	not t in ports
}

# S11: several replicas with an image without tag (or latest)
violation contains [id(d), "S11"] if {
	some d in workloads
	d.kind != "DaemonSet"
	object.get(d.spec, "replicas", 1) > 1
	common.image_tag(containers(d)[0].image) == "latest"
}

limit_range_namespaces contains ns(d) if {
	some d in input.docs
	d.kind == "LimitRange"
	some l in object.get(object.get(d, "spec", {}), "limits", [])
	object.get(l, "type", "Container") == "Container"
	l["default"].memory
}

# S16: some container declares no memory limit, and its namespace has no LimitRange default
violation contains [id(d), "S16"] if {
	some d in workloads
	some c in containers(d)
	not c.resources.limits.memory
	not ns(d) in limit_range_namespaces
}

configmaps[[name(d), ns(d)]] := object.get(d, "data", {}) if {
	some d in input.docs
	d.kind == "ConfigMap"
}

env(d) := object.union(from_configmaps(d), from_env(d))

from_configmaps(d) := {sprintf("%s%s", [object.get(ef, "prefix", ""), k]): v |
	some c in containers(d)
	some ef in object.get(c, "envFrom", [])
	cm := configmaps[[ef.configMapRef.name, ns(d)]]
	some k, v in cm
}

from_env(d) := {e.name: v |
	some c in containers(d)
	some e in object.get(c, "env", [])
	v := env_value(e, d)
}

env_value(e, _) := e.value if is_string(e.value)
env_value(e, d) := configmaps[[e.valueFrom.configMapKeyRef.name, ns(d)]][e.valueFrom.configMapKeyRef.key]

namespaces := {ns(d) | some d in input.docs} | {name(d) | some d in input.docs; d.kind == "Namespace"}

# canonical Service name (name.namespace) of a host, resolved from namespace n
canon(h0, n) := c if {
	h := trim_right(lower(h0), ".")
	some suffix in [".svc.cluster.local", ".svc"]
	endswith(h, suffix)
	parts := split(trim_suffix(h, suffix), ".")
	count(parts) >= 2
	regex.match(label, parts[count(parts) - 2])
	c := sprintf("%s.%s", [parts[count(parts) - 2], parts[count(parts) - 1]])
} else := sprintf("%s.%s", [h, n]) if {
	h := trim_right(lower(h0), ".")
	not contains(h, ".")
	regex.match(label, h)
	not contains(h, "_")
} else := h if {
	h := trim_right(lower(h0), ".")
	parts := split(h, ".")
	count(parts) == 2
	parts[1] in namespaces
	regex.match(label, parts[0])
}

service_names := {sprintf("%s.%s", [name(s), ns(s)]) | some s in services}

own_names(d) := {sprintf("%s.%s", [name(s), ns(s)]) | some s in services; selects(s, d)}

# S10: a dependency names no Service of the group (not evaluated on incomplete groups)
violation contains [id(d), "S10"] if {
	not input.incomplete
	some d in workloads
	some h in common.dependency_hosts(env(d))
	c := canon(h, ns(d))
	not c in own_names(d)
	not c in service_names
}
