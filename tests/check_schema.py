"""Check a dtaostats.json against dtaostats.schema.json, standard library only.

  python -I check_schema.py [--p2] SCHEMA DATA  exit 0 = pass, 1 = data mismatch, 2 = schema fault
  python -I check_schema.py --table SCHEMA      print every declared key path with its type

--p2 requires the meta object. It is optional when checking a site file.

Implements the part of JSON Schema 2020-12 the schema uses: $ref (local JSON
pointers), type, enum, const, pattern, properties, patternProperties,
additionalProperties, propertyNames, required, items and boolean subschemas.
At load it resolves every $ref and checks every type name, pattern, enum and
required list; it also rejects a $ref cycle, and a const or enum value that
the type of its own subschema forbids. Any fault, or any other validation
keyword, gives exit 2.

Stricter than the spec, on purpose: "integer" takes JSON integers only, not
1.0; NaN, Infinity and numbers that overflow to infinity (1e400) fail; data
nested deeper than the parser allows fails with one line.

Four rules beyond JSON Schema, each reporting one mismatch line:
- pending: the schema's meta.model_pending item enum names the keys that may
  wait for the simulation (yield_4wpct, root_sell_tao_per_block). A null
  under one of those keys, anywhere in the data, must be listed in the
  data's meta.model_pending.
- order: in each row, the legacy keys (the row schema's required list) come
  first, in the schema's order.
- equal: a numeric yield_4wpct must match the four-week return selected by
  meta.choices. ROOT_SELL and MINER_SELL each default to "all". With both
  selling, use root_miner's estimated yield. With only root selling, use
  root's net yield. Compare when the inputs are numeric. With neither selling,
  compare nothing because the file does not carry the forecast's own observed
  four-week yield. Selling by miners alone has no scenario.
- not started: a netuid listed in meta.not_started cannot have a subnet row.
"""
import functools
import hashlib
import json
import math
import re
import sys

TYPES = {
    "null": lambda v: v is None,
    "boolean": lambda v: isinstance(v, bool),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "string": lambda v: isinstance(v, str),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
}
CHECKED = {"$ref", "type", "enum", "const", "pattern", "properties", "patternProperties",
           "additionalProperties", "propertyNames", "required", "items"}
ANNOTATIONS = {"$schema", "$id", "$defs", "$comment", "title", "description", "format"}
OBJECT_KEYWORDS = ("properties", "patternProperties", "additionalProperties",
                   "propertyNames", "required")
SINGLE_SUBSCHEMAS = ("additionalProperties", "propertyNames", "items")
SCENARIO = re.compile(r"sell_scenario: ([^.(]+)")
MAX_SHOWN = 50


class SchemaFault(Exception):
    pass


@functools.lru_cache(maxsize=None)
def ecma(pattern):
    if pattern.endswith("$") and not pattern.endswith("\\$"):
        pattern = pattern[:-1] + "\\Z"
    return re.compile(pattern)


def search(pattern, text):
    return ecma(pattern).search(text) is not None


def json_type(value):
    for name in ("null", "boolean", "integer", "number", "string", "array", "object"):
        if TYPES[name](value):
            return name
    return type(value).__name__


def join(path, name):
    shown = name if name.isprintable() else repr(name)
    return "%s.%s" % (path, shown) if path else shown


def same(a, b):
    return json_type(a) == json_type(b) and a == b


def dig(value, path):
    for part in path:
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def finite_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("%s is not a finite number" % text)
    return value


def reject_constant(name):
    raise ValueError("%s is not standard JSON" % name)


def parse_data(text):
    return json.loads(text, parse_float=finite_float, parse_constant=reject_constant)


def sha12(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()[:12]


class Schema:
    def __init__(self, root):
        if not isinstance(root, dict):
            raise SchemaFault("the schema root must be an object")
        self.root = root
        self.nodes = []
        self.audit(root, "#")
        self.check_cycles()
        self.audit_values()
        self.row_pattern = next(iter(root.get("patternProperties", {})), None)
        row = self.merged(root.get("patternProperties", {}).get(self.row_pattern, {}))
        self.legacy = [k for k in row.get("required", []) if isinstance(k, str)]
        self.pending = self.pending_names()
        self.keys = 0
        self.mismatches = []
        self.failed = set()

    def ref(self, ref):
        if ref == "#":
            return self.root
        if not isinstance(ref, str) or not ref.startswith("#/"):
            raise SchemaFault("$ref %r is not a local JSON pointer" % (ref,))
        node = self.root
        for part in ref[2:].split("/"):
            part = part.replace("~1", "/").replace("~0", "~")
            if not isinstance(node, dict) or part not in node:
                raise SchemaFault("$ref %s does not resolve" % ref)
            node = node[part]
        if not isinstance(node, (dict, bool)):
            raise SchemaFault("$ref %s does not point at a schema" % ref)
        return node

    def audit(self, node, where):
        if isinstance(node, bool):
            return
        if not isinstance(node, dict):
            raise SchemaFault("%s: a subschema must be an object or a boolean" % where)
        self.nodes.append((where, node))
        unknown = set(node) - CHECKED - ANNOTATIONS
        if unknown:
            raise SchemaFault("%s: keyword(s) not implemented: %s" % (where, sorted(unknown)))
        if "$ref" in node:
            self.ref(node["$ref"])
        names = node.get("type", [])
        for name in names if isinstance(names, list) else [names]:
            if name not in TYPES:
                raise SchemaFault("%s: unknown type %r" % (where, name))
        patterns = list(node.get("patternProperties", {}))
        if "pattern" in node:
            patterns.append(node["pattern"])
        for pattern in patterns:
            try:
                ecma(pattern)
            except (re.error, TypeError) as e:
                raise SchemaFault("%s: pattern %r: %s" % (where, pattern, e))
        if "enum" in node and not (isinstance(node["enum"], list) and node["enum"]):
            raise SchemaFault("%s: enum must be a non-empty list" % where)
        for name in node.get("required", []):
            declared = name in node.get("properties", {})
            if not declared and not any(search(p, name) for p in node.get("patternProperties", {})):
                raise SchemaFault("%s: required key %r is not declared" % (where, name))
        for group in ("properties", "patternProperties", "$defs"):
            for name, sub in node.get(group, {}).items():
                self.audit(sub, "%s/%s/%s" % (where, group, name))
        for single in SINGLE_SUBSCHEMAS:
            if single in node:
                self.audit(node[single], "%s/%s" % (where, single))

    def refs_in(self, node):
        found, todo = [], [node]
        while todo:
            cur = todo.pop()
            if not isinstance(cur, dict):
                continue
            if "$ref" in cur:
                found.append(cur["$ref"])
            for group in ("properties", "patternProperties"):
                todo.extend(cur.get(group, {}).values())
            todo.extend(cur[s] for s in SINGLE_SUBSCHEMAS if s in cur)
        return found

    def check_cycles(self):
        # A $ref path that leads back to a schema on the way is a fault, also
        # through nested properties: check, --table and the coverage walk follow them.
        state = {}

        def visit(node, trail):
            state[id(node)] = "open"
            for ref in self.refs_in(node):
                target = self.ref(ref)
                if not isinstance(target, dict):
                    continue
                if state.get(id(target)) == "open":
                    raise SchemaFault("$ref cycle: %s" % " -> ".join(trail + [ref]))
                if id(target) not in state:
                    visit(target, trail + [ref])
            state[id(node)] = "done"

        visit(self.root, ["#"])
        for name, sub in self.root.get("$defs", {}).items():
            if isinstance(sub, dict) and id(sub) not in state:
                visit(sub, ["#/$defs/" + name])

    def audit_values(self):
        # The const / enum of a subschema against its own type, or, when it has
        # none, the type its $ref gives it.
        for where, node in self.nodes:
            names = node["type"] if "type" in node else self.merged(node).get("type")
            if names is None:
                continue
            allowed = names if isinstance(names, list) else [names]
            values = [("const", node["const"])] if "const" in node else []
            values += [("enum", v) for v in node.get("enum", [])]
            for word, value in values:
                if not any(TYPES[t](value) for t in allowed):
                    raise SchemaFault("%s: %s %s conflicts with type %s" % (
                        where, word, json.dumps(value), "|".join(allowed)))

    def fail(self, path, text):
        self.failed.add(path)
        self.mismatches.append("%s: %s" % (path or "(top)", text))

    def check(self, value, node, path):
        if node is True:
            return
        if node is False:
            self.fail(path, "not allowed by the schema")
            return
        if "$ref" in node:
            self.check(value, self.ref(node["$ref"]), path)
        if "type" in node:
            allowed = node["type"] if isinstance(node["type"], list) else [node["type"]]
            if not any(TYPES[t](value) for t in allowed):
                self.fail(path, "type %s, schema wants %s" % (json_type(value), "|".join(allowed)))
                return
        if "const" in node and not same(value, node["const"]):
            self.fail(path, "value %r, schema wants %r" % (value, node["const"]))
        if "enum" in node and not any(same(value, e) for e in node["enum"]):
            self.fail(path, "value %r not in enum %s" % (value, node["enum"]))
        if "pattern" in node and isinstance(value, str) and not search(node["pattern"], value):
            self.fail(path, "value %r does not match %s" % (value, node["pattern"]))
        if isinstance(value, dict) and any(k in node for k in OBJECT_KEYWORDS):
            self.check_object(value, node, path)
        if isinstance(value, list) and "items" in node:
            for i, item in enumerate(value):
                self.check(item, node["items"], "%s[%d]" % (path, i))

    def check_object(self, value, node, path):
        props = node.get("properties", {})
        patterns = node.get("patternProperties", {})
        extra = node.get("additionalProperties", True)
        for name in node.get("required", []):
            if name not in value:
                self.fail(path, "required key %s missing" % name)
        for name, item in value.items():
            self.keys += 1
            where = join(path, name)
            if "propertyNames" in node:
                self.check(name, node["propertyNames"], where + " (key)")
            matched = [props[name]] if name in props else []
            matched += [sub for pat, sub in patterns.items() if search(pat, name)]
            for sub in matched:
                self.check(item, sub, where)
            if not matched:
                if extra is False:
                    self.fail(where, "key not declared in the schema")
                else:
                    self.check(item, extra, where)

    def rows(self, data):
        if not isinstance(data, dict) or self.row_pattern is None:
            return []
        return [(k, v) for k, v in data.items() if search(self.row_pattern, k) and isinstance(v, dict)]

    def pending_names(self):
        node = self.root
        for step in ("meta", "model_pending"):
            node = self.merged(node).get("properties", {}).get(step, {})
        items = self.merged(node).get("items", {})
        return {n for n in self.merged(items).get("enum", []) if isinstance(n, str)}

    def validate(self, data, p2=False):
        self.check(data, self.root, "")
        meta = data.get("meta") if isinstance(data, dict) else None
        if p2 and isinstance(data, dict) and "meta" not in data:
            self.fail("", "required key meta missing (--p2 requires it)")
        listed = meta.get("model_pending") if isinstance(meta, dict) else None
        self.check_pending(data, listed if isinstance(listed, list) else [])
        self.check_order(data)
        self.check_equal(data)
        not_started = meta.get("not_started") if isinstance(meta, dict) else None
        self.check_not_started(data, not_started if isinstance(not_started, list) else [])

    def check_pending(self, data, listed):
        todo = [("", data)]
        while todo:
            path, value = todo.pop()
            if isinstance(value, dict):
                entries = [(join(path, k), k, v) for k, v in value.items()]
            elif isinstance(value, list):
                entries = [("%s[%d]" % (path, i), None, v) for i, v in enumerate(value)]
            else:
                continue
            for where, key, item in entries:
                if item is None and key in self.pending and key not in listed and where not in self.failed:
                    self.fail(where, "null, but meta.model_pending does not list %s" % key)
            todo.extend((where, item) for where, _, item in reversed(entries))

    def check_order(self, data):
        for row, fields in self.rows(data):
            wanted = [k for k in self.legacy if k in fields]
            head = list(fields)[:len(wanted)]
            if head != wanted:
                i = next(i for i, (a, b) in enumerate(zip(head, wanted)) if a != b)
                self.fail(join("", row), "legacy keys must come first in the schema's order (key %d is %s, expected %s)"
                          % (i + 1, head[i], wanted[i]))

    def check_equal(self, data):
        choices = dig(data, ("meta", "choices"))
        choices = choices if isinstance(choices, dict) else {}
        pair = (choices.get("ROOT_SELL", "all"), choices.get("MINER_SELL", "all"))
        if pair == ("none", "all"):
            self.fail("meta.choices", "ROOT_SELL=none with MINER_SELL=all has no forecast scenario")
            return
        if pair == ("all", "none"):
            path = ("sim", "root", "201600", "net_yield_pct")
        elif pair == ("none", "none"):
            return
        else:
            path = ("sim", "root_miner", "201600", "est_yield_pct")
        source = ".".join(path)
        for row, fields in self.rows(data):
            flat, expected = fields.get("yield_4wpct"), dig(fields, path)
            if not TYPES["number"](flat) or not TYPES["number"](expected):
                continue
            where = join(join("", row), "yield_4wpct")
            if flat != expected:
                self.fail(where, "%r, expected %r from %s" % (flat, expected, source))

    def check_not_started(self, data, not_started):
        seen = set()
        for netuid in not_started:
            if not TYPES["integer"](netuid) or netuid in seen:
                continue
            seen.add(netuid)
            row = "sn%d" % netuid
            if isinstance(data, dict) and row in data and row not in self.failed:
                self.fail(row, "netuid %d appears in meta.not_started and cannot have a row" % netuid)

    def merged(self, node):
        if isinstance(node, bool):
            return {}
        if "$ref" in node:
            rest = {k: v for k, v in node.items() if k != "$ref"}
            return {**self.merged(self.ref(node["$ref"])), **rest}
        return node

    def type_text(self, node):
        node = self.merged(node)
        names = node.get("type", "any")
        text = "|".join(names) if isinstance(names, list) else names
        if "items" in node:
            text += " of " + self.type_text(node["items"])
        if "const" in node:
            text += " const " + json.dumps(node["const"])
        if "enum" in node:
            text += " enum " + "|".join(str(e) for e in node["enum"])
        if "pattern" in node:
            text += " pattern " + node["pattern"]
        return text

    def table(self):
        print("path\ttype\trequired\torigin\tsell_scenario")
        self.table_rows(self.root, "", "legacy", "-")

    def table_rows(self, node, prefix, origin, scenario):
        node = self.merged(node)
        required = set(node.get("required", []))
        entries = [(name, sub, "yes" if name in required else "no")
                   for name, sub in node.get("properties", {}).items()]
        for pattern, sub in node.get("patternProperties", {}).items():
            label = "sn<netuid>" if not prefix and pattern == self.row_pattern else "/%s/" % pattern
            entries.append((label, sub, "no"))
        if isinstance(node.get("additionalProperties"), dict):
            entries.append(("*", node["additionalProperties"], "no"))
        for name, sub, req in entries:
            path = "%s.%s" % (prefix, name) if prefix else name
            full = self.merged(sub)
            description = full.get("description", "")
            sub_origin = "P2" if origin == "P2" or description.startswith("P2 addition:") else "legacy"
            found = SCENARIO.search(description)
            sub_scenario = found.group(1).strip() if found else scenario
            print("%s\t%s\t%s\t%s\t%s" % (path, self.type_text(sub), req, sub_origin, sub_scenario))
            if full.get("properties") or full.get("patternProperties"):
                self.table_rows(sub, path, sub_origin, sub_scenario)


def load(schema_obj):
    try:
        return Schema(schema_obj)
    except RecursionError:
        raise SchemaFault("the schema is nested too deep")
    except (SchemaFault, TypeError, AttributeError, KeyError) as e:
        raise SchemaFault(str(e))


def run(schema_obj, text, p2=False):
    try:
        schema = load(schema_obj)
    except SchemaFault as e:
        return 2, ["SCHEMA FAULT %s" % e]
    try:
        data = parse_data(text)
    except RecursionError:
        return 1, ["data is not valid JSON: nested deeper than the parser allows", "FAIL"]
    except ValueError as e:
        return 1, ["data is not valid JSON: %s" % e, "FAIL"]
    try:
        schema.validate(data, p2)
    except RecursionError:
        return 1, ["data is nested too deep to check", "FAIL"]
    lines = ["MISMATCH " + m for m in schema.mismatches[:MAX_SHOWN]]
    if len(schema.mismatches) > MAX_SHOWN:
        lines.append("... %d more" % (len(schema.mismatches) - MAX_SHOWN))
    block = data.get("block", "-") if isinstance(data, dict) else "-"
    lines.append("block=%s subnets=%d keys=%d mismatches=%d" % (
        block, len(schema.rows(data)), schema.keys, len(schema.mismatches)))
    lines.append("FAIL" if schema.mismatches else "PASS")
    return (1 if schema.mismatches else 0), lines


def read_schema(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except RecursionError:
        raise SchemaFault("%s: nested deeper than the parser allows" % path)
    except (OSError, ValueError) as e:
        raise SchemaFault("%s: %s" % (path, e))


def main(argv):
    args = argv[1:]
    if len(args) == 2 and args[0] == "--table":
        try:
            schema = load(read_schema(args[1]))
        except SchemaFault as e:
            print("SCHEMA FAULT %s" % e)
            return 2
        schema.table()
        return 0
    p2 = bool(args) and args[0] == "--p2"
    if p2:
        args = args[1:]
    if len(args) != 2 or any(a.startswith("--") for a in args):
        print(__doc__.strip())
        return 2
    try:
        schema_obj = read_schema(args[0])
    except SchemaFault as e:
        print("SCHEMA FAULT %s" % e)
        return 2
    try:
        with open(args[1], encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        print("data %s: %s\nFAIL" % (args[1], e))
        return 1
    code, lines = run(schema_obj, text, p2)
    if code != 2:
        print("schema %s sha12 %s" % (args[0], sha12(args[0])))
        print("data   %s sha12 %s" % (args[1], sha12(args[1])))
        print("mode   %s" % ("--p2 (meta required)" if p2 else "schema only (meta optional)"))
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv))
