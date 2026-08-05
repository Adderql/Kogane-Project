"""find_dupes.py — throwaway AST-based duplicate-logic finder for the
kogane.py refactor initiative (M3).

Parses a Python file, normalises each function/method body (blanks out
variable/parameter names and literal values, keeps control-flow shape,
attribute names, and call targets), then:
  1. groups functions whose normalised body hashes IDENTICAL — true
     copy-paste, differing only in variable names/literals;
  2. for everything else, runs difflib.SequenceMatcher over the
     normalised token stream and reports pairs above a ratio threshold
     (default 0.85) — catches the "parallel guard, different call
     target" pattern that line-diff tools miss (e.g. two retry loops
     with the same shape calling two different network functions).

Trivial bodies (getters/setters, one-liners) are filtered out via
--min-nodes so pyqtProperty boilerplate doesn't drown the report.

Usage:
    py tools/find_dupes.py kogane.py
    py tools/find_dupes.py kogane.py --min-nodes 8 --ratio 0.8
"""
import argparse
import ast
import difflib
import hashlib
import sys
from collections import defaultdict


class _Normalizer(ast.NodeTransformer):
    """Blanks out identifiers/literals in place on a COPY of the subtree
    so the original AST (and its line numbers) is left untouched."""

    def visit_Name(self, node):
        return ast.copy_location(ast.Name(id="_N_", ctx=node.ctx), node)

    def visit_arg(self, node):
        node.arg = "_A_"
        return node

    def visit_Constant(self, node):
        return ast.copy_location(ast.Constant(value=f"_C_{type(node.value).__name__}"), node)

    # Keep Attribute.attr and Call targets as-is (see module docstring —
    # this is what lets the ratio pass distinguish "same shape, calls
    # something different" from genuine copy-paste, instead of treating
    # every retry loop as identical regardless of what it retries).


def _collect_functions(tree, min_nodes):
    out = []

    def walk(node, owner=None):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = child.name if owner is None else f"{owner}.{child.name}"
                n_nodes = sum(1 for _ in ast.walk(child))
                if n_nodes >= min_nodes:
                    out.append((name, child))
                walk(child, owner=name)
            elif isinstance(child, ast.ClassDef):
                walk(child, owner=child.name)
    walk(tree)
    return out


def _normalized_dump(func_node):
    clone = ast.parse(ast.unparse(func_node))  # deep-copy via round-trip
    _Normalizer().visit(clone)
    return ast.dump(clone, annotate_fields=False)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--min-nodes", type=int, default=8,
                     help="skip functions smaller than this many AST nodes "
                          "(filters out trivial getters/setters)")
    ap.add_argument("--ratio", type=float, default=0.85,
                     help="difflib ratio threshold for near-duplicate pairs")
    args = ap.parse_args()

    src = open(args.path, encoding="utf-8").read()
    tree = ast.parse(src)
    funcs = _collect_functions(tree, args.min_nodes)
    print(f"{len(funcs)} functions/methods with >= {args.min_nodes} AST nodes "
          f"(of {sum(1 for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)))} total)")

    dumps = {}
    for name, node in funcs:
        try:
            dumps[name] = _normalized_dump(node)
        except Exception as exc:
            print(f"  (skipping {name}: {exc})", file=sys.stderr)

    # 1. exact-hash groups (true copy-paste modulo names/literals)
    by_hash = defaultdict(list)
    for name, dump in dumps.items():
        h = hashlib.sha1(dump.encode()).hexdigest()[:12]
        by_hash[h].append(name)

    exact_groups = [(h, names) for h, names in by_hash.items() if len(names) > 1]
    print(f"\n=== EXACT normalised-body matches: {len(exact_groups)} group(s) ===")
    for h, names in sorted(exact_groups, key=lambda kv: -len(kv[1])):
        print(f"  [{h}] {len(names)} functions:")
        for n in names:
            print(f"      {n}")

    # 2. near-duplicate pairs (ratio-based), skipping anything already
    # in an exact group together.
    exact_pairs = set()
    for _, names in exact_groups:
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                exact_pairs.add(frozenset((names[i], names[j])))

    names_list = list(dumps.keys())
    near_pairs = []
    for i in range(len(names_list)):
        for j in range(i + 1, len(names_list)):
            n1, n2 = names_list[i], names_list[j]
            if frozenset((n1, n2)) in exact_pairs:
                continue
            d1, d2 = dumps[n1], dumps[n2]
            # cheap length pre-filter before the O(n*m) SequenceMatcher call
            if len(d1) == 0 or len(d2) == 0:
                continue
            if min(len(d1), len(d2)) / max(len(d1), len(d2)) < args.ratio - 0.1:
                continue
            ratio = difflib.SequenceMatcher(None, d1, d2).ratio()
            if ratio >= args.ratio:
                near_pairs.append((ratio, n1, n2))

    near_pairs.sort(reverse=True)
    print(f"\n=== NEAR-DUPLICATE pairs (ratio >= {args.ratio}): {len(near_pairs)} ===")
    for ratio, n1, n2 in near_pairs:
        print(f"  {ratio:.3f}  {n1}  <->  {n2}")


if __name__ == "__main__":
    main()
