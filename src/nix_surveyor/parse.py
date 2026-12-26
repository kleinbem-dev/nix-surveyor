"""Static parser for Nix module sources: option declarations, the option
paths a file sets, and `imports = [ … ]` lists.

Text-level, not evaluated: comments and strings are blanked first so braces
and keywords inside them don't count. The option namespace (`my` by default)
is a parameter.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

# Not part of a longer identifier or attribute path (`foo.options.x`).
_START = r"(?<![\w.'-])"

# Nix identifiers may end in `''` (`foo''`), which must not open a string.
_IDENT_RE = re.compile(r"[a-zA-Z_][a-zA-Z0-9_'-]*")

# Any `options.<path> = …` declaration, block or `mkOption` (used by the lint)
ANY_OPT_DECL_RE = re.compile(_START + r"options\.([a-zA-Z_][a-zA-Z0-9_.-]*)\s*=(?!=)")


@dataclass(frozen=True)
class _NamespaceRes:
    decl: re.Pattern[str]  # `options.<ns>.<path> = {`
    dot: re.Pattern[str]  # `<ns>.X.Y = …`, not a `==` comparison
    block: re.Pattern[str]  # start of a `<ns> = { … }` group


@functools.cache
def _ns_res(namespace: str) -> _NamespaceRes:
    ns = re.escape(namespace)
    return _NamespaceRes(
        decl=re.compile(rf"{_START}options\.({ns}(?:\.[a-zA-Z0-9_-]+)+)\s*=\s*\{{"),
        # Not `options.<ns>.x = mkOption …`: a declaration, not a setting.
        dot=re.compile(rf"(?<!options\.)\b{ns}((?:\.[a-zA-Z0-9_-]+)+)\s*=(?!=)"),
        block=re.compile(rf"\b{ns}\s*=\s*\{{"),
    )


# Any `options.<path>` declaration — used for stripping before consumer scan
OPT_DECL_BLOCK_RE = re.compile(r"\boptions\.[a-zA-Z_][a-zA-Z0-9_.-]*\s*=\s*\{")

# Top-level `key.path = …` inside an attrset
ATTR_LINE_RE = re.compile(r"([a-zA-Z_][a-zA-Z0-9_-]*(?:\.[a-zA-Z_][a-zA-Z0-9_-]*)*)\s*=")


@dataclass
class Declaration:
    namespace: str
    file: Path
    line: int
    sub_options: list[str] = field(default_factory=list)
    default_enabled: bool = False  # True if `enable` defaults to true (rare; foundational services)


# Detects `enable = mkOption { … default = true … }` — used to flag options that
# are active by default whenever the declaring module is imported.
_ENABLE_OPTION_RE = re.compile(r"(?<![.\w-])enable\s*=\s*(?:lib\.)?mkOption\s*\{")
_DEFAULT_TRUE_RE = re.compile(r"(?<![.\w-])default\s*=\s*true\b")


def _depth(text: str) -> int:
    return text.count("{") - text.count("}")


def _top_level_enable_defaults_true(body: str) -> bool:
    """Only the namespace's own `enable` (not `minio.enable` or
    `minio = { enable = …; }`), and only its own `default`, not one inside
    `example = { … }`."""
    for m in _ENABLE_OPTION_RE.finditer(body):
        if _depth(body[: m.start()]) != 0:
            continue
        close = find_matching_brace(body, m.end())
        if close < 0:
            continue
        option = body[m.end() : close]
        if any(_depth(option[: d.start()]) == 0 for d in _DEFAULT_TRUE_RE.finditer(option)):
            return True
    return False


def _string_end(src: str, i: int) -> int:
    """`src[i]` opens a `"…"` or `''…''` string: the index just past its end.
    `${…}` interpolations may hold strings of their own."""
    n = len(src)
    indented = src.startswith("''", i)
    i += 2 if indented else 1
    while i < n:
        if indented and src.startswith("''", i):
            if src.startswith(("'''", "''$"), i):
                i += 3
                continue
            if src.startswith("''\\", i):
                i += 4
                continue
            return i + 2
        if not indented and src[i] == "\\":
            i += 2
            continue
        if not indented and src[i] == '"':
            return i + 1
        if src.startswith("$$", i):  # `$${` is a literal `${`
            i += 2
            continue
        if src.startswith("${", i):
            i = _interpolation_end(src, i + 2)
            continue
        i += 1
    return n


def _interpolation_end(src: str, i: int) -> int:
    """`i` is just past a `${`: the index just past its closing `}`."""
    n = len(src)
    depth = 0
    while i < n:
        c = src[i]
        if m := _IDENT_RE.match(src, i):
            i = m.end()
            continue
        if c == '"' or src.startswith("''", i):
            i = _string_end(src, i)
            continue
        if c == "#" or src.startswith("/*", i):
            i = _comment_end(src, i)
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            if depth == 0:
                return i + 1
            depth -= 1
        i += 1
    return n


def _comment_end(src: str, i: int) -> int:
    """`src[i]` opens a `#` or `/* */` comment: the index of the newline that
    ends a line comment, or just past `*/`."""
    if src[i] == "#":
        end = src.find("\n", i)
        return len(src) if end < 0 else end
    end = src.find("*/", i + 2)
    return len(src) if end < 0 else end + 2


def _blank(text: str) -> str:
    return re.sub(r"[^\n]", " ", text)


def strip_comments_and_strings(src: str) -> str:
    """Replace line comments, block comments, and string literals with spaces.
    Preserves offsets and line numbers so positions stay meaningful.
    """
    out = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if m := _IDENT_RE.match(src, i):
            out.append(m.group())
            i = m.end()
            continue
        if c == "#" or src.startswith("/*", i):
            end = _comment_end(src, i)
        elif c == '"' or src.startswith("''", i):
            end = _string_end(src, i)
        else:
            out.append(c)
            i += 1
            continue
        out.append(_blank(src[i:end]))
        i = end
    return "".join(out)


def find_matching_brace(src: str, open_pos: int) -> int:
    """Position is just past an opening `{`. Returns position of the matching
    `}` (the character itself), or -1 on mismatch. Input should be stripped.
    """
    depth = 1
    i = open_pos
    n = len(src)
    while i < n:
        c = src[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def blank_declaration_blocks(src: str) -> str:
    """Whitespace out every `options.<…> = { … }` so the consumer scanner
    doesn't mistake a module's own declarations for self-consumption.
    """
    out = list(src)
    for m in OPT_DECL_BLOCK_RE.finditer(src):
        open_brace = src.find("{", m.start())
        if open_brace < 0:
            continue
        close = find_matching_brace(src, open_brace + 1)
        if close < 0:
            continue
        for i in range(m.start(), close + 1):
            if out[i] != "\n":
                out[i] = " "
    return "".join(out)


def extract_paths_from_block(block: str, prefix: str) -> set[str]:
    """Walk attrset body, return dotted paths under `prefix`.
    Recurses into nested attrsets. Block must already be stripped.
    """
    paths: set[str] = set()
    i, n = 0, len(block)
    while i < n:
        c = block[i]
        if c.isspace() or c in ";,":
            i += 1
            continue
        m = ATTR_LINE_RE.match(block, i)
        if not m:
            i += 1
            continue
        key = m.group(1)
        rhs_start = m.end()
        while rhs_start < n and block[rhs_start].isspace():
            rhs_start += 1
        full_path = f"{prefix}.{key}"
        if rhs_start < n and block[rhs_start] == "{":
            close = find_matching_brace(block, rhs_start + 1)
            if close < 0:
                break
            inner = block[rhs_start + 1 : close]
            paths.add(full_path)
            paths |= extract_paths_from_block(inner, full_path)
            i = close + 1
        else:
            paths.add(full_path)
            depth = 0
            j = rhs_start
            while j < n:
                ch = block[j]
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    if depth == 0:
                        break
                    depth -= 1
                elif ch == ";" and depth == 0:
                    j += 1
                    break
                j += 1
            i = j
    return paths


def consumer_paths_in_file(path: Path, namespace: str = "my") -> set[str]:
    """Return every `<namespace>.X.Y…` path this file appears to set."""
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()
    src = strip_comments_and_strings(raw)
    src = blank_declaration_blocks(src)
    paths: set[str] = set()
    res = _ns_res(namespace)
    # Form 1: `my.X.Y = …` — explicit dotted form. Also recurse if RHS is `{ … }`,
    # to catch `my.services = { tang.enable = …; timesync.enable = …; }`.
    for m in res.dot.finditer(src):
        prefix = namespace + m.group(1)
        paths.add(prefix)
        rhs = m.end()
        while rhs < len(src) and src[rhs].isspace():
            rhs += 1
        if rhs < len(src) and src[rhs] == "{":
            close = find_matching_brace(src, rhs + 1)
            if close > 0:
                paths |= extract_paths_from_block(src[rhs + 1 : close], prefix)
    # Form 2: `my = { … }` — grouped form.
    for m in res.block.finditer(src):
        close = find_matching_brace(src, m.end())
        if close < 0:
            continue
        inner = src[m.end() : close]
        paths |= extract_paths_from_block(inner, namespace)
    return paths


def declarations_in_file(path: Path, namespace: str = "my") -> list[Declaration]:
    """Find every `options.<namespace>.X = { … }` declaration in this file."""
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    src = strip_comments_and_strings(raw)
    decls: list[Declaration] = []
    for m in _ns_res(namespace).decl.finditer(src):
        namespace = m.group(1)
        line = src.count("\n", 0, m.start()) + 1
        open_paren = src.find("{", m.start())
        if open_paren < 0:
            continue
        close = find_matching_brace(src, open_paren + 1)
        if close < 0:
            continue
        body = src[open_paren + 1 : close]
        all_sub = {s.lstrip(".") for s in extract_paths_from_block(body, "") if s}
        leaves = sorted(
            s
            for s in all_sub
            if not any(other != s and other.startswith(s + ".") for other in all_sub)
        )
        default_enabled = _top_level_enable_defaults_true(body)
        decls.append(
            Declaration(
                namespace=namespace,
                file=path,
                line=line,
                sub_options=leaves,
                default_enabled=default_enabled,
            )
        )
    return decls


def any_options_decls_in_file(path: Path) -> list[tuple[str, int]]:
    """Every `options.<path>` declaration site (returns the dotted path and line).
    Includes declarations outside the namespace: used by the convention lint.
    """
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    src = strip_comments_and_strings(raw)
    out = []
    for m in ANY_OPT_DECL_RE.finditer(src):
        line = src.count("\n", 0, m.start()) + 1
        out.append((m.group(1), line))
    return out


@dataclass
class ImportEntry:
    kind: str  # "module" | "preset" | "hardware" | "user" | "local" | "other"
    label: str  # e.g. "modules/nixos/common.nix", "nix-presets:attic", "user:martin"
    raw: str  # original text from the source file


# An `imports = [ … ];` binding; the outermost one is the file's own.
IMPORTS_BLOCK_RE = re.compile(_START + r"imports\s*=\s*\[")
_TOP_TOKEN_RE = re.compile(r"\{|\}|(?<![\w'./-])(?P<kw>let|in)(?![\w'./-])")


def _classify_import(
    token: str,
    input_kinds: Mapping[str, str] | None = None,
    users_dir: str = "users",
) -> ImportEntry | None:
    """Categorize a single entry from an imports list. `input_kinds` maps a
    flake input to the kind its modules get ("preset", "hardware", …)."""
    t = token.strip().rstrip(";").rstrip(",").strip()
    if not t:
        return None
    # Pure path string: "${self}/...something..."
    if t.startswith('"') and t.endswith('"'):
        inner = t[1:-1]
        # Strip `${self}/` prefix
        inner = inner.removeprefix("${self}/")
        if inner.startswith(f"{users_dir}/"):
            user = inner.removeprefix(f"{users_dir}/").split("/", 1)[0]
            return ImportEntry("user", f"user:{user}", t)
        if inner.startswith("modules/"):
            return ImportEntry("module", inner, t)
        return ImportEntry("other", inner, t)
    # Relative path: ./something.nix
    if t.startswith(("./", "../")):
        return ImportEntry("local", t, t)
    # Attribute path: inputs.<flake>.nixosModules.<name> etc
    m = re.match(
        r"^inputs\.([a-zA-Z0-9_-]+)\.(?:nixosModules|homeManagerModules|nixOnDroidModules)\.([a-zA-Z0-9_-]+)$",
        t,
    )
    if m:
        flake, name = m.group(1), m.group(2)
        kind = (input_kinds or {}).get(flake, "other")
        return ImportEntry(kind, f"{flake}:{name}", t)
    # Other attribute paths (disko, sops-nix, etc.)
    if t.startswith("inputs."):
        return ImportEntry("other", t, t)
    return ImportEntry("other", t, t)


def _returned_module_start(src: str) -> int:
    """Return the index where the file's returned module expression begins,
    skipping top-level `let … in` bindings (even inside wrapping parentheses)
    without treating path components like `./in/extra.nix` or trailing
    `// (let … in …)` expressions as boundaries."""
    brace_depth = 0
    let_depth = 0
    body_start = 0
    n = len(src)
    for m in _TOP_TOKEN_RE.finditer(src):
        tok = m.group(0)
        if tok == "{":
            if brace_depth == 0 and let_depth == 0:
                close = find_matching_brace(src, m.end())
                if close < 0:
                    break
                # Function parameter attrset `{ ... }:` (or `{ ... } @ args:`): skip past it.
                k = close + 1
                while k < n and src[k].isspace():
                    k += 1
                if k < n and src[k] == "@":
                    k += 1
                    while k < n and (src[k].isspace() or src[k].isalnum() or src[k] in "_'-"):
                        k += 1
                if k >= n or src[k] != ":":
                    # Reached the returned module attrset itself; stop before any trailing `// let`.
                    break
            brace_depth += 1
        elif tok == "}":
            brace_depth = max(0, brace_depth - 1)
        elif brace_depth == 0:
            if tok == "let":
                let_depth += 1
            elif tok == "in" and let_depth > 0:
                let_depth -= 1
                if let_depth == 0:
                    body_start = m.end()
    return body_start


def extract_imports_in_file(
    path: Path,
    input_kinds: Mapping[str, str] | None = None,
    users_dir: str = "users",
) -> list[ImportEntry]:
    """Return entries from the returned module's top-level `imports = [ … ]`
    block, ignoring `let`-bound helpers and nested `containers.<name>.config`
    or home-manager user attrsets."""
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    src = strip_comments_and_strings(raw)
    body_start = _returned_module_start(src)
    m = next(
        (
            cand
            for cand in IMPORTS_BLOCK_RE.finditer(src)
            if cand.start() >= body_start and _depth(src[: cand.start()]) == 1
        ),
        None,
    )
    if not m:
        return []
    # Bracket-match the `[`
    open_pos = src.find("[", m.start())
    if open_pos < 0:
        return []
    depth = 1
    i = open_pos + 1
    while i < len(src) and depth > 0:
        c = src[i]
        if c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                break
        i += 1
    if depth != 0:
        return []
    # Now extract the ORIGINAL (unstripped) text for the same span so we keep
    # the string literals intact. Re-read the file.
    inner_raw = raw[open_pos + 1 : i]
    # Tokenize: split on whitespace at depth 0 (no brackets/braces/parens open),
    # respecting string literals.
    tokens: list[str] = []
    buf: list[str] = []
    j, n = 0, len(inner_raw)
    bracket_depth = brace_depth = paren_depth = 0
    while j < n:
        c = inner_raw[j]
        if c == '"' or inner_raw.startswith("''", j):
            end = _string_end(inner_raw, j)
            buf.append(inner_raw[j:end])
            j = end
            continue
        if c == "#" or inner_raw.startswith("/*", j):
            # A comment separates tokens.
            j = _comment_end(inner_raw, j)
            if buf and bracket_depth == brace_depth == paren_depth == 0:
                tokens.append("".join(buf).strip())
                buf = []
            continue
        if c in "[":
            bracket_depth += 1
        elif c == "]":
            bracket_depth -= 1
        elif c == "{":
            brace_depth += 1
        elif c == "}":
            brace_depth -= 1
        elif c == "(":
            paren_depth += 1
        elif c == ")":
            paren_depth -= 1
        if c.isspace() and bracket_depth == brace_depth == paren_depth == 0:
            if buf:
                tokens.append("".join(buf).strip())
                buf = []
        else:
            buf.append(c)
        j += 1
    if buf:
        tokens.append("".join(buf).strip())

    entries: list[ImportEntry] = []
    for tok in tokens:
        e = _classify_import(tok, input_kinds, users_dir)
        if e is not None:
            entries.append(e)
    return entries


def iter_nix_files(root: Path) -> Iterator[Path]:
    if not root.exists():
        return
    for p in root.rglob("*.nix"):
        parts = set(p.parts)
        if parts & {".direnv", ".devenv", "result", ".git"}:
            continue
        yield p
