# S2c, S10, S11, and S16 written directly over a Docker Compose file
# (input: {"source": <id>, "doc": <compose document>}).
package native.compose

import data.native.common
import rego.v1

label := `^[a-z0-9]([a-z0-9_-]*[a-z0-9])?$`

services := {n: s | some n, s in object.get(input.doc, "services", {}); is_object(s)}

id(n) := sprintf("%s::%s", [input.source, n])

expose(s) := {to_number(split(sprintf("%v", [e]), "/")[0]) | some e in object.get(s, "expose", []); regex.match(`^[0-9]+(/(tcp|udp))?$`, sprintf("%v", [e]))}

ports_of(s) := {t | some p in object.get(s, "ports", []); t := target(p)} | expose(s)

target(p) := to_number(p.target) if is_object(p)
target(p) := to_number(m[0][1]) if {
	not is_object(p)
	not contains(sprintf("%v", [p]), "-")
	m := regex.find_all_string_submatch_n(`^(?:\d+\.\d+\.\d+\.\d+:)?(?:[\d]+:)?([\d]+)(?:/(?:tcp|udp))?$`, trim_space(sprintf("%v", [p])), 1)
	count(m) == 1
}

# S2c: a published port is forwarded to a container port that the service does not expose
violation contains [id(n), "S2c"] if {
	some n, s in services
	count(expose(s)) > 0
	some p in object.get(s, "ports", [])
	t := target(p)
	not t in expose(s)
}

# S11: several replicas with an image without tag (or latest)
violation contains [id(n), "S11"] if {
	some n, s in services
	s.deploy.replicas > 1
	common.image_tag(s.image) == "latest"
}

# S16: no memory limit
violation contains [id(n), "S16"] if {
	some n, s in services
	not s.mem_limit
	not s.deploy.resources.limits.memory
}

env(s) := s.environment if is_object(s.environment)
env(s) := {k: v | some x in s.environment; contains(x, "="); parts := split(x, "="); k := parts[0]; v := concat("=", array.slice(parts, 1, count(parts)))} if is_array(s.environment)
env(s) := {} if not s.environment

names(n, s) := ({n} | {s.container_name | is_string(s.container_name)}) | {a | some _, net in object.get(s, "networks", {}); is_object(net); some a in object.get(net, "aliases", [])}

link_aliases := {split(l, ":")[1] | some _, s in services; some l in object.get(s, "links", []); contains(l, ":")}

all_names := {x | some n, s in services; some x in names(n, s)} | link_aliases

# S10: a dependency names no service of the file
violation contains [id(n), "S10"] if {
	some n, s in services
	some h in common.dependency_hosts(env(s))
	regex.match(label, h)
	not contains(h, ".")
	not h in names(n, s)
	not h in all_names
}
