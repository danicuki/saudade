"""The interface in more than one language (docs/I18N.md, contacts/i18n.py, static/i18n.js).

The rule that makes these checks possible: **a msgid is always a string literal** at the call.
Python: t("..."), tx("ctx", "..."), tn(n, "one", "other"), N_("..."), NX_("ctx", "..."),
msg("..."), msgn(n, "one", "other"). JavaScript: the same plus tHtml("..."); never a template
literal, never text glued with +. t() may take a variable only to translate a msgid marked
elsewhere (a table of N_ labels); t(a ? "x" : "y") reads as both literals, and a literal mixed
with a variable (t(x || "y")) breaks the rule. The legacy plural(n, "pessoa", "pessoas") of lib.js is read
too: its pair is a catalog key, required once its file translates anything (calls t/tn).

Checked here: every msgid has an English translation; each translation keeps the msgid's
{placeholders} and its markup (<b> <i> <strong> <code> <br>); the catalogs are valid JSON
holding only msgids the code still uses (a translation left behind fails); nothing is
translated while a module loads; plurals, contexts, messages and formats in each language;
the web server speaks the request's language, to the page without its key too, and a job
keeps the language of the request that started it.
"""

from __future__ import annotations

import ast
import json
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from contacts import i18n

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "contacts"
STATIC = SRC / "web" / "static"
CTX = "\x04"

PY_CALLS = {"t": "one", "N_": "one", "msg": "one", "tx": "ctx", "NX_": "ctx", "tn": "plural", "msgn": "plural"}
JS_CALLS = {"t": "one", "tHtml": "one", "N_": "one", "tx": "ctx", "NX_": "ctx", "tn": "plural", "plural": "plural"}
MARKUP = re.compile(r"</?(?:b|i|strong|code)>|<br\s*/?>")
FIELD = re.compile(r"\{(\w+)\}")


# ---------------------------------------------------------------- reading the msgids

def _py_name(func) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "i18n":
        return func.attr
    return None


def _is_surface_say(func, imports_say: bool) -> bool:
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return func.value.id == "surface" and func.attr == "say"
    return imports_say and isinstance(func, ast.Name) and func.id == "say"


def _py_literal(node) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


GLUED = "<glued>"   # text made at the call (an f-string, a +): never a msgid


def _py_alternatives(node) -> list:
    """What a msgid argument may be: each literal a ternary or an `or` can give, None for a
    variable (a msgid marked elsewhere), GLUED for text made at the call."""
    if isinstance(node, ast.IfExp):
        return _py_alternatives(node.body) + _py_alternatives(node.orelse)
    if isinstance(node, ast.BoolOp):
        return [x for v in node.values for x in _py_alternatives(v)]
    if isinstance(node, (ast.JoinedStr, ast.BinOp, ast.Constant)):
        return [_py_literal(node) or GLUED]
    return [None]


def _choose(alternatives: list) -> list[str] | None:
    """The msgids of an argument that is not one literal: all of them when every branch is a
    literal; [] when none is (a variable: a msgid marked elsewhere); None when it mixes the two
    or glues text (breaks the rule: a literal there would go untranslated)."""
    texts = [a for a in alternatives if isinstance(a, str) and a is not GLUED]
    if GLUED in alternatives or (texts and len(texts) < len(alternatives)):
        return None
    return texts


def _imports_surface_say(tree: ast.AST) -> bool:
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and (n.module or "").endswith("surface"):
            if any((a.asname or a.name) == "say" for a in n.names):
                return True
    return False


def python_msgids_in(text: str, name: str, plumbing: bool = False) -> tuple[dict[str, str], list[str]]:
    """{key: where} of the msgids in one Python source, and the calls that break the rule."""
    found: dict[str, str] = {}
    bad: list[str] = []
    tree = ast.parse(text, name)
    imports_say = _imports_surface_say(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if _is_surface_say(node.func, imports_say):
            if plumbing:
                continue
            where = f"{name}:{node.lineno}"
            kw_map = {kw.arg: kw.value for kw in node.keywords if kw.arg in ("terminal", "screen")}
            pair = []
            if len(node.args) >= 2 and not kw_map:
                pair = [node.args[0], node.args[1]]
            elif len(node.args) == 1 and "screen" in kw_map and "terminal" not in kw_map:
                pair = [node.args[0], kw_map["screen"]]
            elif not node.args and "terminal" in kw_map and "screen" in kw_map:
                pair = [kw_map["terminal"], kw_map["screen"]]
            if len(pair) != 2:
                bad.append(f"{where}: say() precisa de terminal e screen")
                continue
            for arg in pair:
                chosen = _choose(_py_alternatives(arg))
                if chosen is None:
                    bad.append(f"{where}: say() sem texto literal")
                    break
                for key in chosen:
                    found.setdefault(key, where)
            continue
        call = _py_name(node.func)
        if call not in PY_CALLS:
            continue
        where = f"{name}:{node.lineno}"
        kind = PY_CALLS[call]
        first = 1 if kind == "plural" else 0
        args = node.args[first:first + (1 if kind == "one" else 2)]
        texts = [_py_literal(a) for a in args]
        if len(args) < (1 if kind == "one" else 2) or None in texts:
            if plumbing:
                continue   # i18n.py passes msgids on
            if call == "t" and node.args:
                chosen = _choose(_py_alternatives(node.args[0]))
                if chosen is not None:   # t(variable), or each branch of a ternary of literals
                    for key in chosen:
                        found.setdefault(key, where)
                    continue
            bad.append(f"{where}: {call}() sem texto literal")
            continue
        key = texts[0] if kind == "one" else (f"{texts[0]}{CTX}{texts[1]}" if kind == "ctx" else f"{texts[0]}|{texts[1]}")
        found.setdefault(key, where)
    return found, bad


def python_msgids() -> tuple[dict[str, str], list[str]]:
    """{key: where} of every msgid in the Python code, and the calls that break the rule (i18n.py
    itself passes msgids on: only its literal ones count)."""
    found: dict[str, str] = {}
    bad: list[str] = []
    for file in sorted(SRC.rglob("*.py")):
        got, wrong = python_msgids_in(file.read_text(), str(file.relative_to(ROOT)), plumbing=file.name == "i18n.py")
        for key, where in got.items():
            found.setdefault(key, where)
        bad += wrong
    return found, bad


_STR = r"""("(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*')"""


def _without_comments(src: str) -> str:
    """The code without its comment lines and doc comments (examples there are not msgids);
    the lines stay where they were."""
    blank = lambda m: re.sub(r"[^\n]", " ", m[0])   # noqa: E731
    src = re.sub(r"^[ \t]*/\*[\s\S]*?\*/", blank, src, flags=re.M)
    return re.sub(r"^[ \t]*//.*$", blank, src, flags=re.M)


def _js_string(token: str) -> str:
    if token.startswith("'"):
        token = '"' + token[1:-1].replace('\\"', '"').replace('"', '\\"').replace("\\'", "'") + '"'
    return json.loads(token)


def _skip_arg(src: str, i: int) -> int:
    """The index of the comma (or closing parenthesis) that ends the argument starting at i."""
    depth = 0
    while i < len(src):
        c = src[i]
        if c in "\"'`":
            j = i + 1
            while j < len(src) and src[j] != c:
                j += 2 if src[j] == "\\" else 1
            i = j + 1
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                return i
            depth -= 1
        elif c == "," and depth == 0:
            return i
        i += 1
    return i


def _read_strings(src: str, i: int, count: int) -> tuple[list[str] | None, int]:
    out = []
    for n in range(count):
        m = re.compile(r"\s*" + _STR + r"\s*([,)])").match(src, i)
        if not m:
            return None, i
        out.append(_js_string(m[1]))
        i = m.end()
        if n < count - 1 and m[2] != ",":
            return None, i
    return out, i


def _js_top(expr: str):
    """(index, char) of what stands at the top of an expression: outside strings and brackets;
    a string or a template literal shows as its opening quote."""
    depth = 0
    i = 0
    while i < len(expr):
        c = expr[i]
        if c in "\"'`":
            j = i + 1
            while j < len(expr) and expr[j] != c:
                j += 2 if expr[j] == "\\" else 1
            if depth == 0:
                yield i, c
            i = j + 1
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif depth == 0:
            yield i, c
        i += 1


def _js_alternatives(expr: str) -> list:
    """What a JavaScript msgid argument may be, as _py_alternatives says it."""
    expr = expr.strip()
    if re.fullmatch(_STR, expr):
        return [_js_string(expr)]
    if expr.startswith("(") and _skip_arg(expr, 1) == len(expr) - 1:
        return _js_alternatives(expr[1:-1])
    top = list(_js_top(expr))
    question = lambda k: expr[k] == "?" and expr[k + 1:k + 2] not in (".", "?") and expr[k - 1:k] != "?"  # noqa: E731
    asks = [k for k, _ in top if question(k)]
    if asks:   # cond ? a : b, the ":" that answers the first "?"
        nest = 0
        for k, c in top:
            if k <= asks[0]:
                continue
            if question(k):
                nest += 1
            elif c == ":":
                if not nest:
                    return _js_alternatives(expr[asks[0] + 1:k]) + _js_alternatives(expr[k + 1:])
                nest -= 1
    cuts = [k for k, _ in top if expr[k:k + 2] in ("||", "??")]
    if cuts:
        parts, at = [], 0
        for k in cuts:
            parts.append(expr[at:k])
            at = k + 2
        return [x for part in parts + [expr[at:]] for x in _js_alternatives(part)]
    return [GLUED if any(c in "\"'`" for _, c in top) else None]


def js_msgids_in(text: str, name: str, plumbing: bool = False) -> tuple[dict[str, str], dict[str, str], list[str]]:
    """({key: where} required, {key: where} only allowed, calls that break the rule) of one file."""
    required: dict[str, str] = {}
    allowed: dict[str, str] = {}
    bad: list[str] = []
    call = re.compile(r"(?<![\w$.])(" + "|".join(JS_CALLS) + r")\(")
    src = _without_comments(text)
    translated = bool(re.search(r"(?<![\w$.])(t|tn|tx|tHtml)\(", src))
    for m in call.finditer(src):
        fn, kind = m[1], JS_CALLS[m[1]]
        if src[max(0, m.start() - 9):m.start()].endswith("function "):
            continue   # a definition
        where = f"{name}:{src.count(chr(10), 0, m.start()) + 1}"
        i = m.end()
        if kind == "plural":
            i = _skip_arg(src, i)
            if i >= len(src) or src[i] != ",":
                continue
            i += 1
        texts, _ = _read_strings(src, i, 1 if kind == "one" else 2)
        if texts is None:
            if plumbing:
                continue   # where t, tn, plural... are defined and passed on
            if fn in ("t", "plural"):
                spans, at = [], i
                for _ in range(1 if kind == "one" else 2):
                    end = _skip_arg(src, at)
                    spans.append(src[at:end])
                    at = end + 1
                chosen = [_choose(_js_alternatives(span)) for span in spans]
                if kind == "one" and chosen[0] is not None:   # t(variable), or each branch of a ternary
                    for key in chosen[0]:
                        required.setdefault(key, where)
                    continue
                if kind == "plural" and all(c == [] for c in chosen):
                    continue   # plural(n, one, other) passing its words on
            bad.append(f"{where}: {fn}() sem texto literal")
            continue
        key = texts[0] if kind == "one" else (f"{texts[0]}{CTX}{texts[1]}" if kind == "ctx" else f"{texts[0]}|{texts[1]}")
        if fn == "plural" and not translated:
            allowed.setdefault(key, where)
        else:
            required.setdefault(key, where)
    return required, allowed, bad


def js_msgids() -> tuple[dict[str, str], dict[str, str], list[str]]:
    """({key: where} required, {key: where} only allowed, calls that break the rule)."""
    required: dict[str, str] = {}
    allowed: dict[str, str] = {}
    bad: list[str] = []
    plumbing = {STATIC / "i18n.js", STATIC / "lib.js"}
    for file in sorted(STATIC.rglob("*.js")):
        got, maybe, wrong = js_msgids_in(file.read_text(), str(file.relative_to(ROOT)), plumbing=file in plumbing)
        for key, where in got.items():
            required.setdefault(key, where)
        for key, where in maybe.items():
            allowed.setdefault(key, where)
        bad += wrong
    return required, allowed, bad


def catalogs(lang: str) -> dict[str, dict]:
    """{file name: its entries} of a language."""
    folder = SRC / "locales" / lang
    return {f.name: json.loads(f.read_text(encoding="utf-8")) for f in sorted(folder.glob("*.json"))} if folder.is_dir() else {}


@pytest.fixture(scope="module")
def msgids():
    py, py_bad = python_msgids()
    js, js_allowed, js_bad = js_msgids()
    return {"required": {**js, **py}, "allowed": js_allowed, "bad": py_bad + js_bad}


def _variants(entry) -> list[str]:
    return list(entry.values()) if isinstance(entry, dict) else [entry]


def _sources(key: str) -> list[str]:
    bare = key.rsplit(CTX, 1)[-1]
    return bare.split("|") if "|" in bare and CTX not in key else [bare]


# ---------------------------------------------------------------- the catalogs

def test_msgids_are_literals(msgids):
    assert not msgids["bad"], "\n".join(msgids["bad"])
    assert len(msgids["required"]) > 150   # the reading works: lib, app, drawer, charts, server...


def test_the_readers_take_each_branch_of_a_ternary_and_refuse_a_mix():
    """A ternary (or an `or`) of literals is two msgids, both to be translated; a literal mixed
    with a variable, or text made at the call, breaks the rule."""
    py = 't("Frase A" if x else "Frase B")\nt(label)\nt(x or "Frase C")\nt(f"Frase {x}")\nt("Frase D" if x else ("E" if y else "F"))\n'
    found, bad = python_msgids_in(py, "x.py")
    assert set(found) == {"Frase A", "Frase B", "Frase D", "E", "F"} and bad == ["x.py:3: t() sem texto literal", "x.py:4: t() sem texto literal"]
    js = """const a = t(document.hidden ? "Frase A" : "Frase B");
const b = t(LABEL[x]);
const c = t(x?.y ?? "Frase C");
const d = t(`Frase ${x}`);
const e = t((n > 1) ? 'Frase D' : n ? "E" : "F", { n });
const f = plural(n, ok ? "a" : "b", "c");
const g = plural(n, one, other);
const h = t(cond(a, "x") ? "Frase G" : "Frase H");
"""
    required, _, bad = js_msgids_in(js, "x.js")
    assert set(required) == {"Frase A", "Frase B", "Frase D", "E", "F", "Frase G", "Frase H"}
    assert bad == ["x.js:3: t() sem texto literal", "x.js:4: t() sem texto literal", "x.js:6: plural() sem texto literal"]


def test_every_msgid_has_an_english_translation(msgids):
    english = {k: v for entries in catalogs("en").values() for k, v in entries.items()}
    missing = [f"{where}: {key!r}" for key, where in sorted(msgids["required"].items(), key=lambda kv: kv[1])
               if key not in english]
    assert not missing, "sem tradução para o inglês:\n" + "\n".join(missing)


@pytest.mark.parametrize("lang", [code for code in i18n.SUPPORTED if code != "pt"])
def test_catalogs_are_valid_and_hold_only_msgids_in_use(msgids, lang):
    known = {**msgids["required"], **msgids["allowed"]}
    seen: dict[str, tuple[str, object]] = {}
    problems = []
    for name, entries in catalogs(lang).items():
        assert isinstance(entries, dict), name
        for key, value in entries.items():
            plural = "|" in key and CTX not in key
            if plural:
                if not (isinstance(value, dict) and set(value) == {"one", "other"} and all(isinstance(v, str) and v for v in value.values())):
                    problems.append(f"{name}: {key!r} precisa de one e other")
            elif not (isinstance(value, str) and value):
                problems.append(f"{name}: {key!r} sem texto")
            if key not in known:
                problems.append(f"{name}: {key!r} não é usado no código")
            if key in seen and seen[key][1] != value:
                problems.append(f"{name}: {key!r} traduzido diferente em {seen[key][0]}")
            seen.setdefault(key, (name, value))
    assert not problems, "\n".join(problems)


def placeholder_problems(name: str, entries: dict) -> list[str]:
    """What a catalog's translations changed of their msgid: the {placeholders} (a plural form
    may say its number in words, "one person", but keeps every other parameter of its own
    source, and none comes from nowhere) and the markup."""
    problems = []
    for key, value in entries.items():
        sources = _sources(key)
        want_fields = set().union(*(FIELD.findall(s) for s in sources))
        plural = "|" in key and CTX not in key
        forms = zip(sources, ("one", "other")) if plural else [(sources[0], None)]
        for source, form in forms:
            text = value.get(form) if plural and isinstance(value, dict) else value
            if not isinstance(text, str):
                continue
            found = set(FIELD.findall(text))
            must = set(FIELD.findall(source)) - ({"n"} if plural else set())
            if found - want_fields or not must <= found or (not plural and found != want_fields):
                problems.append(f"{name}: {key!r} -> {text!r}: parâmetros diferentes")
            if sorted(MARKUP.findall(text)) != sorted(MARKUP.findall(source)) or re.search(r"<(?!/?(?:b|i|strong|code)>|br\s*/?>)", text):
                problems.append(f"{name}: {key!r} -> {text!r}: marcação diferente")
    return problems


@pytest.mark.parametrize("lang", [code for code in i18n.SUPPORTED if code != "pt"])
def test_translations_keep_the_placeholders_and_the_markup(lang):
    problems = [p for name, entries in catalogs(lang).items() for p in placeholder_problems(name, entries)]
    assert not problems, "\n".join(problems)


def test_the_placeholder_check_catches_a_parameter_lost_or_invented():
    plural = "{n} mensagem recente, desde {year}.|{n} mensagens registradas, desde {year}."
    good = {plural: {"one": "One recent message, since {year}.", "other": "{n} messages on record, since {year}."},
            "Olá, {name}": "Hello, {name}", "Leia <b>{x}</b>": "Read <b>{x}</b>"}
    assert placeholder_problems("x", good) == []
    bad = {plural: {"one": "{n} recent message.", "other": "{n} recorded messages."},   # the year is gone
           "Olá, {name}": "Hello, {nome}", "Leia <b>{x}</b>": "Read {x}",
           "{n} pessoa|{n} pessoas": {"one": "{n} person", "other": "{n} people in {place}"}}
    assert len(placeholder_problems("x", bad)) == 5


def test_the_languages_offered_have_complete_catalogs(msgids):
    assert i18n.offered()[0] == "pt" and set(i18n.offered()) <= set(i18n.SUPPORTED)
    for lang in i18n.offered():
        if lang == "pt":
            continue
        entries = {k for e in catalogs(lang).values() for k in e}
        assert set(msgids["required"]) <= entries, lang


# ---------------------------------------------------------------- nothing translated at import

IMPORT_CALLS_PY = {"t", "tx", "tn", "label", "render", "fmt_num", "fmt_pct", "fmt_date", "fmt_month", "fmt_ago", "join"}
IMPORT_CALLS_JS = {"t", "tx", "tn", "tHtml", "label", "plural"}


def python_runs_at_import(text: str, name: str) -> list[int]:
    """The lines where a translation runs while the module loads: everything but the bodies of
    functions (their defaults and decorators do run; a class body runs too)."""
    found = []
    tree = ast.parse(text, name)
    imports_say = _imports_surface_say(tree)
    stack = list(tree.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            stack.extend(d for d in node.args.defaults + node.args.kw_defaults if d is not None)
            stack.extend(getattr(node, "decorator_list", []))
            continue
        if isinstance(node, ast.Call) and (_py_name(node.func) in IMPORT_CALLS_PY or _is_surface_say(node.func, imports_say)):
            found.append(node.lineno)
        stack.extend(ast.iter_child_nodes(node))
    return sorted(found)


def test_python_translates_nothing_while_a_module_loads():
    """t() at module level would freeze the language of the first import."""
    found = []
    for file in sorted(SRC.rglob("*.py")):
        text = file.read_text()
        if "i18n" in text or "surface" in text:
            found += [f"{file.relative_to(ROOT)}:{n}" for n in python_runs_at_import(text, str(file))]
    assert not found, found


# Array methods that call the function they are given at once: a callback there runs when the
# line runs (at the top of a module, while it loads).
_JS_CALLS_AT_ONCE = {"map", "forEach", "filter", "reduce", "flatMap", "find", "findIndex", "some", "every", "sort", "fromEntries"}
_JS_NOT_A_FUNCTION = {"if", "for", "while", "switch", "catch", "with", "return", "typeof", "await", "in", "of", "do", "else"}


def javascript_runs_at_import(src: str) -> list[int]:
    """The lines where a translation runs while the module loads: any statement at the top of
    the file, outside the bodies of functions (a block, a class body or an object do run; a
    callback given to map, forEach... runs too). A small reader of the language: strings,
    template literals, comments and regular expressions are skipped; a call followed by "{"
    is a definition (a method, a function), not a call."""
    frames: list[dict] = []   # open brackets: {"kind", "later" (code there runs later), "call", "before"}
    found: list[int] = []
    last = ""        # the last significant character of code
    word = ""        # the last word, when it is the last thing read
    closed = None    # the frame of the last ")" closed
    arrow_body = False
    i, n = 0, len(src)

    def later():
        return any(f["later"] for f in frames)

    def calls_at_once():
        return bool(frames) and frames[-1]["kind"] == "(" and frames[-1]["before"] in _JS_CALLS_AT_ONCE

    def pop_to(kinds):
        while frames:
            f = frames.pop()
            if f["kind"] in kinds:
                return f
        return None

    while i < n:
        top = frames[-1]["kind"] if frames else ""
        c = src[i]
        if top == "`":   # inside a template literal: only ${ and its end matter
            if c == "\\":
                i += 2
            elif c == "`":
                frames.pop()
                last, word = "`", ""
                i += 1
            elif src.startswith("${", i):
                frames.append({"kind": "${", "later": False, "call": None, "before": None})
                last, word = "{", ""
                i += 2
            else:
                i += 1
            continue
        if src.startswith("//", i):
            i = src.find("\n", i)
            i = n if i < 0 else i
            continue
        if src.startswith("/*", i):
            i = src.find("*/", i + 2)
            i = n if i < 0 else i + 2
            continue
        if c.isspace():
            i += 1
            continue
        if c in "\"'":
            j = i + 1
            while j < n and src[j] != c:
                j += 2 if src[j] == "\\" else 1
            i, last, word = j + 1, c, ""
            continue
        if c == "`":
            frames.append({"kind": "`", "later": False, "call": None, "before": None})
            i += 1
            continue
        if c == "/" and (not last or last in "(,=:[!&|?{};+-*%<>~^" or word in ("return", "typeof")):
            j, klass = i + 1, False   # a regular expression
            while j < n and (klass or src[j] != "/"):
                if src[j] == "\\":
                    j += 1
                elif src[j] == "[":
                    klass = True
                elif src[j] == "]":
                    klass = False
                j += 1
            i = j + 1
            while i < n and src[i].isalpha():
                i += 1
            last, word = "/", ""
            continue
        m = re.compile(r"[\w$]+").match(src, i)
        if m:
            name = m[0]
            nxt = re.compile(r"\s*\(").match(src, m.end())
            pending = None
            if nxt and name in IMPORT_CALLS_JS and last != "." and not later():
                pending = src.count("\n", 0, i) + 1
            if nxt:
                frames.append({"kind": "(", "later": False, "call": pending, "before": name})
                i, last, word = nxt.end(), "(", ""
            else:
                i, last, word = m.end(), name[-1], name
            continue
        if src.startswith("=>", i):
            i += 2
            if re.compile(r"\s*\{").match(src, i):
                arrow_body = True
            else:   # a body without braces: up to the "," ";" or bracket that ends it
                frames.append({"kind": "=>", "later": not calls_at_once(), "call": None, "before": None})
            last, word = ">", ""
            continue
        if c == "(":
            frames.append({"kind": "(", "later": False, "call": None, "before": word or None})
        elif c == ")":
            closed = pop_to({"("})
            if closed and closed["call"] and not re.compile(r"\s*\{").match(src, i + 1):
                found.append(closed["call"])
        elif c == "[":
            frames.append({"kind": "[", "later": False, "call": None, "before": None})
        elif c == "]":
            pop_to({"["})
        elif c == "{":
            body = arrow_body or (last == ")" and closed is not None and closed["before"] not in _JS_NOT_A_FUNCTION)
            frames.append({"kind": "{", "later": body and not calls_at_once(), "call": None, "before": None})
            arrow_body = False
        elif c == "}":
            opened = pop_to({"{", "${"})
            if opened and opened["kind"] == "${":
                i += 1
                continue   # back inside the template literal
        elif c in ",;":
            while frames and frames[-1]["kind"] == "=>":
                frames.pop()
        last, word = c, ""
        i += 1
    return sorted(found)


def test_javascript_translates_nothing_while_a_module_loads():
    """A translation run as the page loads (a top-level constant holding t(...), a title set
    at the top of a file) keeps the language the page started in."""
    found = []
    for file in sorted(STATIC.rglob("*.js")):
        found += [f"{file.relative_to(ROOT)}:{line}" for line in javascript_runs_at_import(file.read_text())]
    assert not found, found


def test_the_import_readers_see_decorators_and_any_statement_at_the_top():
    py = """import functools
from contacts.i18n import t

@functools.lru_cache(maxsize=t("Pessoas") and 1)
def f(x=t("padrão")):
    return t("dentro")

class A:
    nome = t("na classe")
    def g(self):
        return t("no método")

g = lambda: t("depois")
"""
    assert python_runs_at_import(py, "x.py") == [4, 5, 9]
    js = r"""import { t, label } from "./lib.js";
document.title = t("Contatos");
const later = () => t("depois");
const now = ROLES.map((r) => [r, t(r)]);
const object = { name: t("já") };
export function label(code) { return t(code); }
const api = { t(msgid) { return msgid; }, get label() { return t("x"); } };
if (window.x) { label("role", "y"); }
function draw() { if (a) { t("no corpo"); } return [1].map((x) => t("também")); }
const re = /t\(/g, s = "t(", tpl = html`${t("no template")} ${() => t("depois")}`;
window.addEventListener("x", () => { t("no evento"); });
class View { render() { return t("no método"); } }
// t("comentário")
"""
    assert javascript_runs_at_import(js) == [2, 4, 5, 8, 10]


def test_no_variable_hides_the_translator():
    """A local `t` (a loop variable, an arrow's parameter) makes t("...") fail on that screen."""
    hiding = re.compile(
        r"\b(?:const|let|var)\s+t\b"                       # const t = ...
        r"|\(\s*(?:[\w$]+\s*,\s*)*t\s*(?:,[^()]*)?\)\s*=>"  # (t) => / (x, t) =>
        r"|(?<![\w$.])t\s*=>"                               # t => ...
        r"|\bfunction\b[^(]*\(\s*(?:[\w$]+\s*,\s*)*t\s*[,)]")
    found = []
    for file in sorted(STATIC.rglob("*.js")):
        src = _without_comments(file.read_text())
        if re.search(r"(?<![\w$.])(t|tn|tx|tHtml)\(", src):
            found += [f"{file.relative_to(ROOT)}:{src.count(chr(10), 0, m.start()) + 1}" for m in hiding.finditer(src)]
    for file in sorted(SRC.rglob("*.py")):
        tree = ast.parse(file.read_text(), str(file))
        imports_t = any(isinstance(n, ast.ImportFrom) and any(a.name == "t" for a in n.names) for n in ast.walk(tree))
        if imports_t:
            found += [f"{file.relative_to(ROOT)}:{n.lineno}" for n in ast.walk(tree)
                      if (isinstance(n, ast.Name) and n.id == "t" and isinstance(n.ctx, ast.Store))
                      or (isinstance(n, ast.arg) and n.arg == "t")]
    assert not found, found


# ---------------------------------------------------------------- the rules in each language

@pytest.fixture
def catalog(monkeypatch):
    """Invented entries for a language, as if its catalog had them."""
    def put(lang, entries):
        monkeypatch.setitem(i18n._catalogs, lang, {**i18n.catalog(lang), **entries})
    return put


def test_the_tests_speak_portuguese_whatever_the_machine_says():
    import os

    assert os.environ.get("CONTACTS_LANG") == "pt" and i18n.current() == "pt"
    assert i18n.t("Pessoas") == "Pessoas" and i18n.tn(0, "{n} pessoa", "{n} pessoas") == "0 pessoas"


@pytest.mark.parametrize("lang", i18n.SUPPORTED)
def test_tn_picks_one_only_for_exactly_one(catalog, lang):
    catalog(lang, {"{n} pessoa|{n} pessoas": {"one": f"{lang}:{{n}}:1", "other": f"{lang}:{{n}}:*"}})
    with i18n.using(lang):
        got = [i18n.tn(n, "{n} pessoa", "{n} pessoas") for n in (0, 1, 2, 1.0, 21)]
    if lang == "pt":
        assert got == ["0 pessoas", "1 pessoa", "2 pessoas", "1 pessoa", "21 pessoas"]
    else:
        assert got == [f"{lang}:0:*", f"{lang}:1:1", f"{lang}:2:*", f"{lang}:1:1", f"{lang}:21:*"]


def test_english_words_contexts_and_fallbacks():
    with i18n.using("en"):
        assert i18n.t("Pessoas") == "People"
        assert i18n.tn(1, "{n} mensagem", "{n} mensagens") == "1 message"
        assert i18n.tn(1234, "{n} mensagem", "{n} mensagens") == "1,234 messages"
        assert i18n.label("circle", "presentes") == "present" and i18n.tx("quando", "passado") == "past"
        assert i18n.t("um texto que ninguém traduziu: {x}", x=1) == "um texto que ninguém traduziu: 1"
        assert i18n.tx("contexto novo", "palavra") == "palavra"
        assert i18n.label("role", "familia") == "family" and i18n.label("role", "codigo_novo") == "codigo_novo"
    assert i18n.label("circle", "presentes") == "presentes"


def test_messages_travel_as_json_and_read_in_each_language():
    m = json.loads(json.dumps(i18n.msg("Não concluiu: {error}", error=i18n.msg("rota desconhecida"))))
    many = json.loads(json.dumps(i18n.msgn(3, "{n} mensagem", "{n} mensagens")))
    assert i18n.render(m) == "Não concluiu: rota desconhecida" and i18n.render(many) == "3 mensagens"
    assert i18n.render(m, lang="en") == "Did not finish: unknown route" and i18n.render(many, lang="en") == "3 messages"
    assert i18n.render("texto antigo, guardado como texto") == "texto antigo, guardado como texto"
    assert i18n.render(None) == "" and i18n.current() == "pt"


def test_negotiation_reads_headers_locales_and_auto():
    assert i18n.negotiate("en-US,en;q=0.9,pt;q=0.8") == "en"
    assert i18n.negotiate("fr-FR,pt-BR;q=0.5,en;q=0.7") == "en"      # by preference, among the offered
    assert i18n.negotiate("pt_BR.UTF-8") == "pt" and i18n.negotiate("en_US.UTF-8") == "en"
    assert i18n.negotiate("auto", None, "", "en") == "en"            # "auto" leaves it to the next
    assert i18n.negotiate("de", "fr") == "pt"                        # nothing offered: Portuguese
    assert i18n.negotiate("it", among=i18n.SUPPORTED) == "it"
    assert i18n.negotiate("en;q=0") == "pt"


def test_the_preference_decides_when_nothing_else_does(monkeypatch):
    from contacts import settings

    monkeypatch.delenv("CONTACTS_LANG")
    assert i18n.current() == "pt"
    settings.save({"interface_language": "en"})
    assert i18n.current() == "en"                     # read on every call, never kept
    settings.save({"interface_language": "auto", "language": "en"})
    assert i18n.current() == "en"                     # "auto" follows your language
    settings.save({"language": "fr"})
    assert i18n.current() == "pt"                     # not offered: Portuguese
    monkeypatch.setenv("CONTACTS_LANG", "pt")
    settings.save({"interface_language": "en"})
    assert i18n.current() == "pt"                     # the environment before the preference
    with i18n.using("en"):
        assert i18n.current() == "en"                 # and this context before everything


def test_formats_in_each_language():
    cases = {
        "pt": ("1.234.567", "1.234,5", "42%", "3 mar 2015", "3 de março de 2015", "mar 2015", "a, b e c"),
        "en": ("1,234,567", "1,234.5", "42%", "Mar 3, 2015", "March 3, 2015", "Mar 2015", "a, b and c"),
        "it": ("1.234.567", "1.234,5", "42%", "3 mar 2015", "3 marzo 2015", "mar 2015", "a, b e c"),
        "es": ("1.234.567", "1234,5", "42\u00a0%", "3 mar 2015", "3 de marzo de 2015", "mar 2015", "a, b e c"),
    }
    for lang, want in cases.items():
        with i18n.using(lang):
            got = (i18n.fmt_num(1234567), i18n.fmt_num(1234.5, 1), i18n.fmt_pct(0.42), i18n.fmt_date("2015-03-03"),
                   i18n.fmt_date("2015-03-03", "long"), i18n.fmt_month("2015-03"), i18n.join(["a", "b", "c"]))
        assert got == want, lang
    assert i18n.fmt_num(2.5) == "3" and i18n.fmt_num(-1234) == "-1.234" and i18n.fmt_num(None) == "–"
    assert i18n.fmt_date("2015") == "2015" and i18n.fmt_date("2015-03") == "mar 2015" and i18n.fmt_date("") == "–"
    assert i18n.join(["só"]) == "só" and i18n.join([]) == "" and i18n.join(["a", "b"], last="or") == "a ou b"


def test_how_long_ago_as_the_page_says_it():
    from datetime import date

    today = date(2026, 1, 31)
    said = [i18n.fmt_ago(d, today) for d in (0, 13, 45, 400, 800)]
    assert said == ["esta semana", "há 1 sem.", "há 1 mês", "há 1 ano", "há 2 anos"]
    assert i18n.fmt_ago("2025-12-01", today) == "há 2 meses"
    with i18n.using("en"):
        assert [i18n.fmt_ago(d, today) for d in (0, 13, 45, 70, 800)] == [
            "this week", "1 week ago", "1 month ago", "2 months ago", "2 years ago"]


def test_the_catalogs_are_package_data():
    """The catalogs live inside the package (uv_build puts its every file in the wheel), found
    next to i18n.py wherever it is installed."""
    from importlib import resources

    found = resources.files("contacts").joinpath("locales", "en", "core.json")
    assert found.is_file() and json.loads(found.read_text(encoding="utf-8"))
    assert i18n.LOCALES == Path(i18n.__file__).parent / "locales"


# ---------------------------------------------------------------- the web server

@pytest.fixture(scope="module")
def web(tmp_path_factory):
    import demo
    from contacts import db, paths
    from contacts.web import server

    keep = (db.DB, paths.DB)
    demo.generate(tmp_path_factory.mktemp("i18n") / "demo.db", n_people=40, quiet=True)
    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield base, srv.key
    finally:
        srv.shutdown()
        srv.server_close()
        db.DB, paths.DB = keep


def call(base, path, body=None, key=None, headers=None):
    head = {"Accept": "application/json", **(headers or {})}
    if key:
        head["X-Contatos-Key"] = key
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        head["Content-Type"] = "application/json"
        head["Origin"] = base
    request = urllib.request.Request(base + path, data=data, headers=head, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, dict(response.headers), json.loads(response.read())
    except urllib.error.HTTPError as err:
        return err.code, dict(err.headers), json.loads(err.read() or b"{}")


def test_each_request_speaks_its_language(web):
    base, key = web
    status, headers, meta = call(base, "/api/meta", key=key)
    assert status == 200 and meta["lang"] == "pt" and headers["Content-Language"] == "pt-BR"
    assert [x["code"] for x in meta["langs"]] == ["pt", "en"] and meta["langs"][1]["name"] == "English"
    status, headers, meta = call(base, "/api/meta", key=key, headers={"X-Contatos-Lang": "en"})
    assert meta["lang"] == "en" and headers["Content-Language"] == "en"
    # The browser's language counts only when neither the page nor the preference says one.
    status, headers, meta = call(base, "/api/meta", key=key, headers={"Accept-Language": "en-US,en;q=0.9"})
    assert meta["lang"] == "pt"
    status, _, r = call(base, "/api/people/rebuild", {"uids": "x"}, key=key, headers={"X-Contatos-Lang": "en"})
    assert status == 400 and r == {"error": "invalid uids", "code": "bad_request"}
    status, _, r = call(base, "/api/nada", key=key, headers={"X-Contatos-Lang": "en"})
    assert status == 404 and r["code"] == "unknown_route" and r["error"] == "unknown route"
    status, _, r = call(base, "/api/nada", key=key)
    assert r["error"] == "rota desconhecida"


def test_the_catalog_needs_no_key_and_tells_nothing_of_the_owner(web):
    from contacts import settings

    base, key = web
    status, headers, body = call(base, "/api/i18n?lang=en")
    assert status == 200 and body["lang"] == "en" and body["catalog"]["Pessoas"] == "People"
    assert set(body) == {"lang", "tag", "langs", "catalog"}
    assert call(base, "/api/i18n?lang=pt")[2]["catalog"] == {}
    assert call(base, "/api/i18n?lang=de,en;q=0.5")[2]["lang"] == "en"
    settings.save({"interface_language": "en"})
    try:
        # Without the key, the preference is not told (not even by the language of the answer).
        status, headers, body = call(base, "/api/i18n")
        assert body["lang"] == "pt" and headers["Content-Language"] == "pt-BR"
        status, _, r = call(base, "/api/meta")
        assert status == 401 and r["code"] == "key" and "chave" in r["error"]
        assert call(base, "/api/i18n", key=key)[2]["lang"] == "en"
        assert call(base, "/api/meta", key=key)[2]["lang"] == "en"
    finally:
        settings.save({"interface_language": "auto"})


def _finished(base, key, job_id) -> dict:
    for _ in range(300):   # polled without a language: the job says what it said when it began
        job = call(base, f"/api/jobs/{job_id}", key=key)[2]
        if job["status"] != "running":
            return job
        time.sleep(0.05)
    raise AssertionError("the job did not finish")


def test_a_job_started_in_english_reports_in_english(web, monkeypatch):
    from contacts import circles, cli

    base, key = web
    monkeypatch.setattr(cli, "main", lambda argv=None: None)   # the people as they are
    monkeypatch.setattr(circles, "build", lambda *a, **k: None)
    status, _, r = call(base, "/api/people/rebuild", {}, key=key, headers={"X-Contatos-Lang": "en"})
    assert status == 200
    job = _finished(base, key, r["job"])
    assert job["status"] == "done", job
    assert job["label"] == "apply your decisions" and job["detail"] == "done"
    assert job["result"]["message"] == "Done: people rebuilt; ties and circles redone."
    status, _, r = call(base, "/api/people/rebuild", {}, key=key)
    job = _finished(base, key, r["job"])
    assert job["label"] == "aplicar suas decisões"
    assert job["result"]["message"] == "Pronto: pessoas reconstruídas; laços e círculos refeitos."


def test_a_background_thread_keeps_the_language_of_its_start():
    from contacts.web import server

    seen = {}

    def work(con, progress):
        progress(1, 2, i18n.t("reconstruindo as pessoas…"))
        seen["lang"] = i18n.current()
        return {"message": i18n.t("pronto")}

    with i18n.using("en"):
        job = server.JOBS.start(i18n.t("aplicar suas decisões"), work)
    for _ in range(200):
        if job["status"] != "running":
            break
        time.sleep(0.02)
    assert seen["lang"] == "en" and job["detail"] == "rebuilding people…" and job["result"]["message"] == "done"
    assert i18n.current() == "pt"


# ---------------------------------------------------------------- terminal output (T2 AST)

_TERMINAL_CALLS = {"print", "SystemExit"}
_TERMINAL_TRANSLATORS = {
    "t", "tx", "tn", "render", "label", "fmt_num", "fmt_pct", "fmt_date",
    "fmt_month", "fmt_ago", "join", "display_argv", "say",
}
_TERMINAL_LOOKUP_METHODS = {
    "get", "pop", "setdefault", "replace", "split", "rsplit", "strip",
    "lstrip", "rstrip", "removeprefix", "removesuffix", "strftime",
}
# Universal units, program/log tags, and shell command templates that are not natural-language prose.
_NON_PROSE = re.compile(
    r"^[\s\d\W]*(?:GB|MB|KB|min|ms|s|h|MRR|contacts|dns|\[web\])[\s\d\W]*$"
)
_SHELL_TEMPLATE = re.compile(r"^\s*(?:scp|python3)\s+")


def _any_call_name(func) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _untranslated_prose(node) -> list[str]:
    """String literals inside a print/SystemExit argument that carry prose outside t()/tn()/tx()."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        s = node.value
        return [s] if any(c.isalpha() for c in s) and not _NON_PROSE.match(s) else []
    if isinstance(node, ast.JoinedStr):
        first = node.values[0] if node.values else None
        if isinstance(first, ast.Constant) and isinstance(first.value, str) and _SHELL_TEMPLATE.match(first.value):
            return []
        return [lit for v in node.values for lit in _untranslated_prose(v)]
    if isinstance(node, ast.FormattedValue):
        return _untranslated_prose(node.value)   # skip format_spec (e.g. ":>10", ":.2f")
    if isinstance(node, ast.Subscript):
        return []   # row["key"]: subscript keys are lookups, not printed prose
    if isinstance(node, ast.Call):
        fn = _any_call_name(node.func)
        if fn in _TERMINAL_TRANSLATORS:
            return []
        if fn in _TERMINAL_LOOKUP_METHODS and isinstance(node.func, ast.Attribute):
            return _untranslated_prose(node.func.value)
        if fn == "join" and isinstance(node.func, ast.Attribute):
            return _untranslated_prose(node.func.value) + [lit for a in node.args for lit in _untranslated_prose(a)]
        return []
    return [lit for child in ast.iter_child_nodes(node) for lit in _untranslated_prose(child)]


def untranslated_terminal_calls_in(text: str, name: str) -> list[str]:
    """Lines in one Python module where print() or SystemExit() prints literal text outside t()."""
    found = []
    for node in ast.walk(ast.parse(text, name)):
        if isinstance(node, ast.Call) and _any_call_name(node.func) in _TERMINAL_CALLS:
            lits = [lit for arg in node.args for lit in _untranslated_prose(arg)]
            if lits:
                found.append(f"{name}:{node.lineno}: {_any_call_name(node.func)} fora de t(): {lits!r}")
    return sorted(found)


def test_the_terminal_ast_check_catches_untranslated_prints_and_exits():
    sample = """from contacts.i18n import t, tn
print(t("Pronto."))
print(tn(n, "{n} pessoa", "{n} pessoas"))
print(f"  {row['name']}  ({score:.2f})")
raise SystemExit(t("Falhou: {err}", err=code))
print("Esqueci de traduzir")
print(f"Feitos: {done} itens")
print("sim" if ok else t("não"))
raise SystemExit("Erro fixo em texto")
"""
    got = untranslated_terminal_calls_in(sample, "sample.py")
    assert [line.split(":", 2)[1] for line in got] == ["6", "7", "8", "9"]


def test_terminal_prints_and_exits_go_through_t():
    """Every print() and SystemExit() with literal prose passes through t()/tn()/tx()."""
    problems = []
    for file in sorted(SRC.rglob("*.py")):
        problems.extend(untranslated_terminal_calls_in(file.read_text(), str(file.relative_to(ROOT))))
    assert not problems, "\n".join(problems)


def test_english_catalogs_quote_english_cli_commands():
    """English translations never quote Portuguese CLI command names."""
    from contacts import cli

    pt_subcommands = "|".join(
        re.escape(" ".join(path)) for path in sorted(cli.COMMAND_ALIASES, key=len, reverse=True)
    )
    pattern = re.compile(rf"\bcontacts\s+(?:{pt_subcommands})\b")
    leaks = []
    for path in sorted((i18n.LOCALES / "en").glob("*.json")):
        for key, value in json.loads(path.read_text(encoding="utf-8")).items():
            texts = value.values() if isinstance(value, dict) else (value,)
            for text in texts:
                if pattern.search(text):
                    leaks.append(f"{path.name}: {key!r} -> {text!r}")
    assert not leaks, "\n".join(leaks)
