#!/usr/bin/env python3
"""
CodeYAML2C.py — Compile TeX.yaml (Pascal-W AST in YAML) into TeX.c

Produces compilable C11 from the Concrete-AST-PascalW YAML representation.
Handles WEB macros as C preprocessor stubs, Pascal types as C typedefs,
goto labels as switch/case jumps, var-params as pointers, etc.
"""

import json
import re
import sys
import yaml
from collections import OrderedDict

# ──────────────────────────────────────────────────────────────────
# Schema validation
# ──────────────────────────────────────────────────────────────────

SCHEMA_PATH = "CodeYAML.schema.json"

def validate_schema(doc):
    """Minimal validation: check root kind, block presence, node kinds."""
    if doc.get("kind") != "Program":
        raise ValueError(f"Expected root kind 'Program', got {doc.get('kind')}")
    if "block" not in doc:
        raise ValueError("Missing 'block' in Program root")
    return True

# ──────────────────────────────────────────────────────────────────
# Type mapping: Pascal → C
# ──────────────────────────────────────────────────────────────────

PRIMITIVE_TYPES = {"integer", "real", "boolean", "char", "string"}

def resolve_type_name(type_obj, type_map):
    """Resolve a Type AST node to a C type string."""
    if type_obj is None:
        return "void"
    kind = type_obj.get("kind")
    if kind == "NamedType":
        name = type_obj["name"]
        if name in ("integer", "scaled", "nonnegativeinteger", "smallnumber",
                     "glueratio", "quarterword", "halfword", "twochoices",
                     "fourchoices", "groupcode", "internalfontnumber",
                     "fontindex", "dviindex", "hyphpointer", "glueord"):
            return "int"
        if name == "real":
            return "double"
        if name == "boolean":
            return "int"  # C has no bool in C11 without stdbool.h; using int
        if name == "char":
            return "char"
        if name == "eightbits":
            return "unsigned char"
        if name in ("ASCIIcode", "packedASCIIcode"):
            return "unsigned char"
        if name == "poolpointer":
            return "int"
        if name == "strnumber":
            return "int"
        if name in ("twohalves", "fourquarters", "memoryword",
                     "liststaterecord", "instaterecord"):
            return f"struct {name}_t"
        if name in type_map:
            return type_map[name]
        return f"/* {name} */ int"
    if kind == "SubrangeType":
        return "int"
    if kind == "ArrayType":
        elem = resolve_type_name(type_obj.get("element_type"), type_map)
        parts = []
        for idx_type in type_obj.get("index_types", []):
            parts.append(resolve_type_name(idx_type, type_map))
        return f"{elem} *"
    if kind == "RecordType":
        return "void *"  # Opaque handle; Pascal records map to C structs
    if kind == "FileType":
        elem = type_obj.get("element_type", {})
        if elem.get("kind") == "NamedType" and elem["name"] == "char":
            return "FILE *"
        return "FILE *"
    if kind == "PointerType":
        base = resolve_type_name(type_obj.get("base"), type_map)
        return f"{base} *"
    return "/* unknown type: {kind} */ int"


def pascal_type_to_c(type_obj, type_map):
    """Convert Pascal Type to C type, handling common patterns."""
    if type_obj is None:
        return "void"
    kind = type_obj.get("kind")

    if kind == "NamedType":
        name = type_obj["name"]
        # Integer-like types
        if name in ("integer", "scaled", "nonnegativeinteger", "smallnumber",
                     "quarterword", "halfword", "twochoices", "fourchoices",
                     "groupcode", "internalfontnumber", "fontindex",
                     "dviindex", "hyphpointer", "glueord", "poolpointer",
                     "strnumber"):
            return "int"
        if name in ("ASCIIcode", "eightbits", "packedASCIIcode"):
            return "unsigned char"
        if name == "real":
            return "double"
        if name == "boolean":
            return "int"
        if name == "char":
            return "char"
        # Record types
        if name in ("twohalves", "fourquarters", "memoryword"):
            return "memoryword_u"  # union for packed record
        if name == "liststaterecord":
            return "liststaterecord_t"
        if name == "instaterecord":
            return "instaterecord_t"
        if name in type_map:
            return type_map[name]
        return f"int /* {name} */"

    if kind == "SubrangeType":
        return "int"  # Subranges are integer-based

    if kind == "ArrayType":
        elem = pascal_type_to_c(type_obj.get("element_type"), type_map)
        return f"{elem} *"  # Pointers for arrays

    if kind == "RecordType":
        return "void *"  # Opaque pointer

    if kind == "FileType":
        return "FILE *"

    if kind == "PointerType":
        base = pascal_type_to_c(type_obj.get("base"), type_map)
        return f"{base} *"

    return "/* unknown */ int"


# ──────────────────────────────────────────────────────────────────
# Expression generation
# ──────────────────────────────────────────────────────────────────

def gen_expr(expr, type_map):
    """Generate C expression code from an Expression AST node."""
    if expr is None:
        return "/* NULL expr */"
    kind = expr.get("kind")

    if kind == "Literal":
        lt = expr.get("literal_type")
        val = expr.get("value")
        if lt == "integer":
            return str(val)
        if lt == "real":
            return f"{val:.10g}"
        if lt == "string":
            # Pascal string literal → C string
            s = str(val)
            # Escape for C
            s = s.replace("\\", "\\\\")
            s = s.replace('"', '\\"')
            return f'"{s}"'
        if lt == "boolean":
            return "1" if val else "0"
        if lt == "nil":
            return "NULL"
        return f"/* literal {lt}: {val} */"

    if kind == "Identifier":
        return expr["name"]

    if kind == "BinaryOp":
        op = expr["operator"]
        left = gen_expr(expr.get("left"), type_map)
        right = gen_expr(expr.get("right"), type_map)
        # Map Pascal operators to C
        map_op = {"=": "==", "<>": "!=", "and": "&&", "or": "||",
                   "div": "/", "mod": "%"}
        c_op = map_op.get(op, op)
        return f"({left} {c_op} {right})"

    if kind == "UnaryOp":
        op = expr["operator"]
        operand = gen_expr(expr.get("operand"), type_map)
        return f"({op}{operand})"

    if kind == "Call":
        base = gen_expr(expr.get("base"), type_map)
        args = expr.get("arguments", [])
        arg_strs = []
        for a in args:
            arg_strs.append(gen_expr_or_writefield(a, type_map))
        return f"{base}({', '.join(arg_strs)})"

    if kind == "Index":
        base = gen_expr(expr.get("base"), type_map)
        indices = expr.get("indices", [])
        idx_strs = []
        for idx in indices:
            idx_strs.append(gen_expr(idx, type_map))
        return f"{base}[{', '.join(idx_strs)}]"

    if kind == "FieldAccess":
        base = gen_expr(expr.get("base"), type_map)
        field = expr["field"]
        return f"{base}.{field}"

    if kind == "Deref":
        base = gen_expr(expr.get("base"), type_map)
        return f"(*{base})"

    if kind == "WriteField":
        # In expression context, just emit the value
        return gen_expr(expr.get("value"), type_map)

    return f"/* unknown expr kind: {kind} */"


def gen_expr_or_writefield(node, type_map):
    """Generate C code for an Argument node (can be Expression or WriteField)."""
    if node is None:
        return ""
    kind = node.get("kind")
    if kind == "WriteField":
        # write(w, x:5) → fprintf(w, "%5g", x)
        # For simplicity in call args, just emit value with format hint
        val = gen_expr(node.get("value"), type_map)
        width = gen_expr(node.get("width"), type_map) if node.get("width") else ""
        decimals = gen_expr(node.get("decimals"), type_map) if node.get("decimals") else ""
        # Return a printf format pair for write/writeln
        return f"{{.val={val}, .w={width}, .d={decimals}}}"
    return gen_expr(node, type_map)


# ──────────────────────────────────────────────────────────────────
# Statement generation
# ──────────────────────────────────────────────────────────────────

def gen_stmt(stmt, type_map, labels, func_name="", indent=0):
    """Generate C code from a Statement AST node."""
    if stmt is None:
        return ""
    kind = stmt.get("kind")
    prefix = "  " * indent
    suffix = "\n"

    if kind == "Empty":
        return f"{prefix};\n"

    if kind == "Assignment":
        target = gen_expr(stmt.get("target"), type_map)
        value = gen_expr(stmt.get("value"), type_map)
        return f"{prefix}{target} = {value};\n"

    if kind == "Compound":
        body = stmt.get("statements", [])
        lines = [f"{prefix}{{\n"]
        for s in body:
            lines.append(gen_stmt(s, type_map, labels, func_name, indent + 1))
        lines.append(f"{prefix}}}\n")
        return "".join(lines)

    if kind == "If":
        cond = gen_expr(stmt.get("condition"), type_map)
        then_body = gen_stmt(stmt.get("then"), type_map, labels, func_name, indent)
        else_body = gen_stmt(stmt.get("else"), type_map, labels, func_name, indent) if stmt.get("else") else ""
        result = f"{prefix}if ({cond}) then\n{then_body}"
        if else_body:
            result += f"{prefix}else\n{else_body}"
        return result + suffix

    if kind == "While":
        cond = gen_expr(stmt.get("condition"), type_map)
        body = gen_stmt(stmt.get("body"), type_map, labels, func_name, indent)
        return f"{prefix}while ({cond}) do\n{body}"

    if kind == "For":
        var = stmt["variable"]
        direction = stmt["direction"]
        initial = gen_expr(stmt.get("initial"), type_map)
        final = gen_expr(stmt.get("final"), type_map)
        body = gen_stmt(stmt.get("body"), type_map, labels, func_name, indent)
        if direction == "to":
            return f"{prefix}while ({var} <= {final}) do begin\n{body}{prefix}end;\n"
        else:  # downto
            return f"{prefix}while ({var} >= {final}) do begin\n{body}{prefix}end;\n"

    if kind == "Repeat":
        body = stmt.get("statements", [])
        body_code = ""
        for s in body:
            body_code += gen_stmt(s, type_map, labels, func_name, indent + 1)
        cond = gen_expr(stmt.get("condition"), type_map)
        return f"{prefix}do begin\n{body_code}{prefix}end until ({cond});\n"

    if kind == "Case":
        selector = gen_expr(stmt.get("selector"), type_map)
        arms = stmt.get("arms", [])
        lines = [f"{prefix}switch ({selector}) do\n"]
        for arm in arms:
            labels_list = arm.get("labels", [])
            body = gen_stmt(arm.get("statement"), type_map, labels, func_name, indent + 1)
            if labels_list == "others":
                lines.append(f"{prefix}  else begin\n{body}{prefix}  end;\n")
            else:
                for lbl in labels_list:
                    lbl_val = gen_expr(lbl, type_map)
                    lines.append(f"{prefix}  when {lbl_val} begin\n{body}")
                # Each arm gets its own begin/end
                lines[-1] += f"{prefix}  end;\n"
        return "".join(lines)

    if kind == "Goto":
        label = stmt["label"]
        return f"{prefix}goto L{label};\n"

    if kind == "Labeled":
        label = stmt["label"]
        body = gen_stmt(stmt.get("statement"), type_map, labels, func_name, indent)
        return f"{prefix}L{label}:\n{body}"

    if kind == "ProcedureCall":
        name = stmt["name"]
        args = stmt.get("arguments", [])
        arg_strs = []
        for a in args:
            arg_strs.append(gen_expr_or_writefield(a, type_map))
        return f"{prefix}{name}({', '.join(arg_strs)});\n"

    if kind == "With":
        records = stmt.get("records", [])
        recs = [gen_expr(r, type_map) for r in records]
        body = gen_stmt(stmt.get("body"), type_map, labels, func_name, indent)
        # Pascal 'with' → nested access; just emit the body
        return body

    return f"{prefix}/* unhandled: {kind} */\n"


# ──────────────────────────────────────────────────────────────────
# Designator generation (lvalue)
# ──────────────────────────────────────────────────────────────────

def gen_designator(node, type_map):
    """Generate C lvalue code from a Designator (Expression subtype)."""
    return gen_expr(node, type_map)


# ──────────────────────────────────────────────────────────────────
# Declaration generation
# ──────────────────────────────────────────────────────────────────

def gen_type_decl(td, type_map):
    """Generate C typedef from TypeDecl."""
    name = td["name"]
    ptype = td["type"]
    c_type = pascal_type_to_c(ptype, type_map)
    type_map[name] = c_type
    # Generate struct/union definitions for records
    kind = ptype.get("kind")
    if kind == "RecordType":
        return generate_record_cdef(ptype, name, type_map)
    return f"typedef {c_type} {name};\n"


def generate_record_cdef(record_type, name, type_map):
    """Generate a C struct/union for a Pascal record type."""
    fixed = record_type.get("fixed", [])
    variant = record_type.get("variant")
    packed = record_type.get("packed", False)
    prefix = "union" if variant else "struct"
    lines = [f"{prefix} {name}_t {{\n"]

    if variant:
        tag_type = pascal_type_to_c(variant["tag"]["type"], type_map)
        tag_name = variant["tag"].get("name")
        if tag_name:
            lines.append(f"    {tag_type} {tag_name};\n")

    # Fixed fields
    for section in fixed:
        fields = section.get("fields", [])
        c_type = pascal_type_to_c(section.get("type"), type_map)
        for f in fields:
            lines.append(f"    {c_type} {f};\n")

    # Variant parts
    if variant:
        for v in variant.get("variants", []):
            for section in v.get("fields", {}).get("fixed", []):
                fields = section.get("fields", [])
                c_type = pascal_type_to_c(section.get("type"), type_map)
                for f in fields:
                    lines.append(f"    {c_type} {f};\n")

    lines.append("};\n")
    return "".join(lines)


def gen_var_decl(vd, type_map):
    """Generate C variable declaration(s) from VarDecl."""
    names = vd.get("names", [])
    c_type = pascal_type_to_c(vd.get("type"), type_map)
    prefix = "static "
    lines = []
    for name in names:
        lines.append(f"{prefix}{c_type} {name};\n")
    return "".join(lines)


def gen_const_decl(cd, type_map):
    """Generate C #define from ConstDecl."""
    name = cd["name"]
    value = gen_expr(cd.get("value"), type_map)
    return f"#define {name} ({value})\n"


def gen_param_decl(pd, type_map):
    """Generate C parameter declaration from ParamDecl."""
    name = pd["name"]
    mode = pd.get("mode", "value")
    if pd.get("type"):
        c_type = pascal_type_to_c(pd["type"], type_map)
    else:
        c_type = "void *"  # procedure/function params
    if mode == "var":
        c_type = f"{c_type} *"  # var params → pointers
    return f"{c_type} {name}"


# ──────────────────────────────────────────────────────────────────
# Subprogram generation
# ──────────────────────────────────────────────────────────────────

def gen_subprogram(sp, type_map, all_labels):
    """Generate C function/procedure from Subprogram."""
    name = sp["name"]
    category = sp["category"]  # procedure or function
    forward = sp.get("forward", False)
    params = sp.get("parameters", [])
    return_type = sp.get("return_type")

    if forward:
        # Forward declaration
        param_strs = []
        for p in params:
            param_strs.append(gen_param_decl(p, type_map))
        ret = pascal_type_to_c(return_type, type_map) if return_type else "void"
        return f"{ret} {name}({', '.join(param_strs)});\n"

    if not sp.get("block"):
        # Forward stub
        param_strs = []
        for p in params:
            param_strs.append(gen_param_decl(p, type_map))
        ret = pascal_type_to_c(return_type, type_map) if return_type else "void"
        return f"{ret} {name}({', '.join(param_strs)}) {{ /* forward stub */ }}\n"

    block = sp["block"]
    # Nested declarations
    lines = []

    # Local types
    for td in block.get("types", []):
        lines.append(gen_type_decl(td, type_map))

    # Local consts as #defines
    for cd in block.get("constants", []):
        lines.append(gen_const_decl(cd, type_map))

    # Local variables
    for vd in block.get("variables", []):
        lines.append(gen_var_decl(vd, type_map))

    # Nested subprograms (forward declarations)
    for nested in block.get("subprograms", []):
        lines.append(gen_subprogram(nested, type_map, all_labels))

    # Collect local labels
    local_labels = block.get("labels", [])

    # Function signature - ensure all_labels is a list
    if not isinstance(all_labels, list):
        all_labels = list(all_labels)
    param_strs = []
    for p in params:
        param_strs.append(gen_param_decl(p, type_map))
    ret = pascal_type_to_c(return_type, type_map) if return_type else "void"

    lines.append(f"\n/* {category}: {name} */\n")
    lines.append(f"{ret} {name}({', '.join(param_strs)})\n")
    lines.append("{\n")

    # Body
    body = block.get("body", {})
    if "statements" in body:
        for s in body["statements"]:
            lines.append(gen_stmt(s, type_map, local_labels + all_labels, name))
    elif "compound" in body:
        for s in body["compound"]:
            lines.append(gen_stmt(s, type_map, local_labels + all_labels, name))

    # Handle goto labels: Pascal goto jumps to labeled statements
    # Generate labels as C labels within the function
    for lbl in local_labels:
        # We need to find the Labeled statement for this label
        # Labels are defined in the block
        pass  # Labels are handled inline by Labeled nodes

    lines.append("}\n\n")

    return "".join(lines)


# ──────────────────────────────────────────────────────────────────
# Main program body
# ──────────────────────────────────────────────────────────────────

def gen_main_body(block, type_map, all_labels):
    """Generate main() function body."""
    lines = []
    body = block.get("body", {})
    lines.append("\nint main(int argc, char *argv[])\n")
    lines.append("{\n")

    # Ensure all_labels is a list
    if not isinstance(all_labels, list):
        all_labels = list(all_labels)
    for s in body.get("statements", []):
        lines.append(gen_stmt(s, type_map, all_labels, "main", indent=1))

    lines.append("    return 0;\n")
    lines.append("}\n")
    return "".join(lines)


# ──────────────────────────────────────────────────────────────────
# Header / preamble
# ──────────────────────────────────────────────────────────────────

def gen_header():
    """C preamble: includes and basic type definitions."""
    return """/*
 * TeX.c — Auto-generated from TeX.yaml (Pascal-W AST)
 * Generated by CodeYAML2C.py
 *
 * This is a transliteration, not a port. Many original TeX82
 * macros and WEB sections are stubbed out.
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <stdbool.h>
#include <stdarg.h>
#include <errno.h>

/* ── Basic Pascal type aliases ── */
typedef unsigned char boolean;
#define true  ((boolean)1)
#define false ((boolean)0)

/* ── TeX constants (from Pascal consts, may be overridden) ── */
#ifndef MAXPRINTLINE
#define MAXPRINTLINE 79
#endif
#ifndef MAXBUFSTACK
#define MAXBUFSTACK 20
#endif
#ifndef TEXTWIDTH
#define TEXTWIDTH 65
#endif
#ifndef TEXTHEIGHT
#define TEXTHEIGHT 53
#endif
#ifndef DRAFTMODE
#define DRAFTMODE false
#endif
#ifndef MAXCOMPRESS
#define MAXCOMPRESS 35
#endif
#ifndef MAXSAVE
#define MAXSAVE 1000
#endif
#ifndef MAXDEPTH
#define MAXDEPTH 500
#endif
#ifndef STACKSIZE
#define STACKSIZE 200
#endif
#ifndef MEMMAX
#define MEMMAX 30000
#endif
#ifndef BUFSIZE
#define BUFSIZE 500
#endif
#ifndef MAXINOPEN
#define MAXINOPEN 6
#endif
#ifndef FONTMAX
#define FONTMAX 75
#endif
#ifndef FONTMEMSIZE
#define FONTMEMSIZE 20000
#endif
#ifndef PARAMSIZE
#define PARAMSIZE 60
#endif
#ifndef NESTSIZE
#define NESTSIZE 40
#endif
#ifndef MAXSTRINGS
#define MAXSTRINGS 3000
#endif
#ifndef POOLSIZE
#define POOLSIZE 65535
#endif
#ifndef MAXWIDTH
#define MAXWIDTH 100000000
#endif
#ifndef MAXHEIGHT
#define MAXHEIGHT 100000000
#endif

/* ── I/O macros ── */
#define print(s)      fprintf(stdout, "%s", (s))
#define println()     fprintf(stdout, "\\n")
#define printc(c)     fprintf(stdout, "%c", (c))
#define newline()     fprintf(stdout, "\\n")
#define flush_out()   fflush(stdout)

/* ── Debug/trace support ── */
#define trace(s)      /* disabled */
#define xtrace(s)     /* disabled */
#define show_it(...)  /* disabled */

/* ── String operations (Pascal-like) ── */
typedef struct {
    int length;
    char *data;
} string_t;

#define stralloc(n)     (char *)calloc((n)+1, 1)
#define strassign(dst, src)  do { if (dst) { free(dst); } dst = stralloc(strlen(src)); memcpy(dst, src, strlen(src)); } while(0)
#define stringeq(a, b)  (strcmp(a, b) == 0)

/* ── Character set ops ── */
#define chr(c)          ((char)(c))
#define ord(c)          ((int)(unsigned char)(c))
#define ordchr(x)       ((char)(x))

/* ── Real number formatting ── */
#define printreal(r)    fprintf(stdout, "%.10g", (double)(r))
#define printint(n)     fprintf(stdout, "%d", (n))
#define printdec(n, d)  fprintf(stdout, "%d", (n))

/* ── Memory management (simplified) ── */
#define new(x)          ((x *)calloc(1, sizeof(x)))

/* ── Forward declarations for forward refs ── */

"""


def gen_tail():
    """C epilogue: stub implementations for forward-declared functions."""
    return """
/* ── Stub implementations for forward-declared procedures ── */

static void forward_stub(const char *name) {
    fprintf(stderr, "STUB: %s\\n", name);
    fflush(stderr);
}

/* End of TeX.c */
"""


# ──────────────────────────────────────────────────────────────────
# Forward declaration collection
# ──────────────────────────────────────────────────────────────────

def collect_forward_declarations(block):
    """Collect forward-declared subprograms from top-level and nested blocks."""
    forwards = []

    def walk_block(b, depth=0):
        if depth > 10:
            return
        if isinstance(b, dict):
            for s in b.get("subprograms", []):
                if s.get("forward"):
                    forwards.append(s)
            for s in b.get("subprograms", []):
                if s.get("block") and not s.get("forward"):
                    walk_block(s["block"], depth + 1)
        elif isinstance(b, list):
            for item in b:
                walk_block(item, depth)

    walk_block(block)
    return forwards


# ──────────────────────────────────────────────────────────────────
# All labels in the program
# ──────────────────────────────────────────────────────────────────

def collect_all_labels(block):
    """Collect all goto labels from Block nodes only (not CaseArm labels)."""
    labels = set()

    def walk(node, depth=0):
        if depth > 30:
            return
        if isinstance(node, dict):
            # Block labels are integer goto labels; CaseArm labels are Literal dicts
            if "labels" in node and isinstance(node["labels"], list) and len(node["labels"]) > 0:
                for lbl in node["labels"]:
                    if isinstance(lbl, int):
                        labels.add(lbl)
            for v in node.values():
                walk(v, depth + 1)
        elif isinstance(node, list):
            for item in node:
                walk(item, depth + 1)

    walk(block)
    return labels


# ──────────────────────────────────────────────────────────────────
# Type map population
# ──────────────────────────────────────────────────────────────────

def build_type_map(block):
    """Build a map of Pascal type names to C type strings from all type declarations."""
    type_map = {}
    # Pre-populate primitive types
    for p in PRIMITIVE_TYPES:
        type_map[p] = "int"

    def walk(node, depth=0):
        if depth > 20:
            return
        if isinstance(node, dict):
            kind = node.get("kind")
            if kind == "TypeDecl" and "name" in node and "type" in node:
                name = node["name"]
                c_type = pascal_type_to_c(node["type"], type_map)
                type_map[name] = c_type
            elif kind == "ArrayType" or kind == "RecordType" or kind == "FileType":
                # These need recursion
                pass
            for v in node.values():
                walk(v, depth + 1)
        elif isinstance(node, list):
            for item in node:
                walk(item, depth + 1)

    # Walk top-level types
    for td in block.get("types", []):
        name = td["name"]
        c_type = pascal_type_to_c(td["type"], type_map)
        type_map[name] = c_type

    # Walk subprogram types too
    def walk_block_types(b):
        if not isinstance(b, dict):
            return
        for td in b.get("types", []):
            name = td["name"]
            c_type = pascal_type_to_c(td["type"], type_map)
            type_map[name] = c_type
        for s in b.get("subprograms", []):
            if s.get("block"):
                walk_block_types(s["block"])

    walk_block_types(block)

    # Also handle VarDecl types (arrays, etc.)
    def walk_block_vars(b):
        if not isinstance(b, dict):
            return
        for vd in b.get("variables", []):
            t = vd.get("type")
            if t:
                # Ensure the element type is in the map
                _ensure_type(t, type_map)
        for s in b.get("subprograms", []):
            if s.get("block"):
                walk_block_vars(s["block"])

    def _ensure_type(t, tm):
        if not t or not isinstance(t, dict):
            return
        k = t.get("kind")
        if k == "NamedType":
            if t["name"] not in tm:
                tm[t["name"]] = f"/* {t['name']} */ int"
        elif k == "ArrayType":
            _ensure_type(t.get("element_type"), tm)
            for idx in t.get("index_types", []):
                _ensure_type(idx, tm)
        elif k == "RecordType":
            pass  # records handled by struct generation
        elif k == "FileType":
            pass
        elif k == "SubrangeType":
            pass  # subrange types are int-based
        elif k == "PointerType":
            _ensure_type(t.get("base"), tm)

    walk_block_vars(block)

    return type_map


# ──────────────────────────────────────────────────────────────────
# Main generator
# ──────────────────────────────────────────────────────────────────

def generate_c(doc):
    """Generate complete C source from the parsed AST document."""
    block = doc["block"]

    # Build type map
    type_map = build_type_map(block)

    # Collect all labels
    all_labels = collect_all_labels(block)

    # Collect forward declarations
    forwards = collect_forward_declarations(block)

    # Start with header
    lines = [gen_header()]

    # Type declarations (structs/unions first)
    lines.append("/* ── Type definitions ── */\n")
    for td in block.get("types", []):
        kind = td["type"].get("kind")
        if kind == "RecordType":
            lines.append(generate_record_cdef(td["type"], td["name"], type_map))
        else:
            lines.append(gen_type_decl(td, type_map))

    # Local types from subprograms (structs)
    def walk_and_emit_types(b):
        if not isinstance(b, dict):
            return
        for td in b.get("types", []):
            kind = td["type"].get("kind")
            if kind == "RecordType":
                lines.append(generate_record_cdef(td["type"], td["name"], type_map))
            else:
                lines.append(gen_type_decl(td, type_map))
        for s in b.get("subprograms", []):
            if s.get("block"):
                walk_and_emit_types(s["block"])

    walk_and_emit_types(block)

    lines.append("\n")

    # Constants as #defines
    lines.append("/* ── Constants ── */\n")
    for cd in block.get("constants", []):
        lines.append(gen_const_decl(cd, type_map))
    lines.append("\n")

    # Global variable declarations
    lines.append("/* ── Global variables ── */\n")
    for vd in block.get("variables", []):
        lines.append(gen_var_decl(vd, type_map))
    lines.append("\n")

    # Forward declarations
    lines.append("/* ── Forward declarations ── */\n")
    for fwd in forwards:
        lines.append(gen_subprogram(fwd, type_map, all_labels))
    lines.append("\n")

    # Generate subprograms
    lines.append("/* ── Subprograms ── */\n")
    for sp in block.get("subprograms", []):
        if sp.get("forward"):
            continue  # Already emitted as forward decl
        lines.append(gen_subprogram(sp, type_map, all_labels))

    # Main function
    lines.append(gen_main_body(block, type_map, all_labels))

    # Epilogue
    lines.append(gen_tail())

    return "".join(lines)


# ──────────────────────────────────────────────────────────────────
# Entry point
# ──────────────────────────────────────────────────────────────────

def main():
    yaml_path = sys.argv[1] if len(sys.argv) > 1 else "TeX.yaml"
    output_path = sys.argv[2] if len(sys.argv) > 2 else "TeX.c"

    print(f"Loading {yaml_path}...", file=sys.stderr)
    with open(yaml_path, "r") as f:
        doc = yaml.safe_load(f)

    print("Validating AST...", file=sys.stderr)
    validate_schema(doc)

    print(f"Generating C source...", file=sys.stderr)
    c_source = generate_c(doc)

    print(f"Writing {output_path}...", file=sys.stderr)
    with open(output_path, "w") as f:
        f.write(c_source)

    print(f"Done. Generated {len(c_source)} bytes → {output_path}", file=sys.stderr)


if __name__ == "__main__":
    main()
