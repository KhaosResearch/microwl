# Format-independent helpers shared by the native policies (image tags and dependencies read from
# environment variables, with the heuristic of the MicrOWL translators).
package native.common

import rego.v1

local_hosts := {"localhost", "0.0.0.0", "127.0.0.1"}

not_hosts := {"true", "false", "yes", "no", "on", "off", "none", "null", "enabled", "disabled"}

host_key := `(?i)_?(HOST|HOSTNAME|ADDR|ADDRESS|SERVER|SERVICE|ENDPOINT)$`

url_re := `(?i)^[a-z][a-z0-9+.-]*://(?:[^@/]*@)?([^:/?#,@]+)(?::(\d+))?(?:[/?#].*)?$`

hostport_re := `^([A-Za-z0-9._-]+):(\d+)$`

# tag of an image reference: the digest if pinned, "latest" if neither tag nor digest
image_tag(image) := tag if {
	not contains(image, "$")
	not contains(image, "{")
	contains(image, "@")
	tag := split(image, "@")[1]
} else := tag if {
	not contains(image, "$")
	not contains(image, "{")
	parts := split(image, "/")
	last := parts[count(parts) - 1]
	contains(last, ":")
	tag := split(last, ":")[1]
} else := "latest" if {
	not contains(image, "$")
	not contains(image, "{")
}

# hosts named by the environment variables (map name -> value)
dependency_hosts(env) := {h |
	some key, value in env
	is_string(value)
	not contains(value, "$")
	not contains(value, "{")
	some raw in split(value, ",")
	item := trim_space(raw)
	h := host_of(key, item)
	not lower(h) in local_hosts
	not lower(h) in not_hosts
	not regex.match(`^[0-9.]+$`, h)
}

host_of(key, item) := h if {
	m := regex.find_all_string_submatch_n(url_re, item, 1)
	count(m) == 1
	h := m[0][1]
} else := h if {
	m := regex.find_all_string_submatch_n(hostport_re, item, 1)
	count(m) == 1
	h := m[0][1]
} else := item if {
	regex.match(host_key, key)
	regex.match(`^[A-Za-z0-9._-]+$`, item)
}
