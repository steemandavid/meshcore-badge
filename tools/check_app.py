#!/usr/bin/env python3
"""Static checks on the app bundle -- the failures that only show up on the badge.

The unit tests cover the protocol modules, but meshcore.py / mcbadge_manager.py /
mcbadge_boot_service.py import lvgl and mpos, so they cannot even be imported on a desktop:
nothing off-badge ever looked at them. These are the checks that catch the "it installs and
then does nothing" class of bug without needing a badge:

  * every module compiles -- otherwise a typo in the UI is found by a user, not by us
  * MANIFEST fullname == the app folder name == the BadgeHub slug. The AppStore takes the
    app's fullname FROM the slug, installs into apps/<slug>, and its unzipper rejects an .mpk
    whose single top-level dir is anything else. A mismatch is a silent "Download failed".
  * every activity/service entrypoint exists and really defines the class the manifest names,
    so the launcher and the boot service have something to construct
  * the icon exists and is genuinely a 64x64 PNG
  * nothing uses string methods that MicroPython lacks (str.isalnum and friends): the unit
    tests run on desktop CPython, where they work, so without this they ship

Usage: check_app.py <app-dir> [--slug SLUG]
"""
import ast
import builtins
import re
import json
import os
import struct
import sys


def fail(msg):
    print("FAIL: %s" % msg)
    return 1


def check_png_64(path):
    """Verify a real 64x64 PNG without pulling in an image library."""
    with open(path, "rb") as fh:
        head = fh.read(24)
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        return "%s is not a PNG" % path
    if head[12:16] != b"IHDR":
        return "%s has no IHDR chunk" % path
    w, h = struct.unpack(">II", head[16:24])
    if (w, h) != (64, 64):
        return "%s is %dx%d, expected 64x64" % (path, w, h)
    return None


def defines_class(path, classname):
    with open(path) as fh:
        tree = ast.parse(fh.read(), path)
    return any(isinstance(n, ast.ClassDef) and n.name == classname for n in ast.walk(tree))


# CPython has these, the badge's MicroPython (MicroPythonOS 0.23.1) has not, measured on the
# badge. A call fails there only, at runtime. (isalpha, isdigit, isspace, isupper, islower,
# center, partition and rfind DO exist there, so they are not listed.)
MICROPYTHON_LACKS = (
    ".isalnum(", ".isnumeric(", ".title(", ".casefold(", ".swapcase(", ".zfill(",
    ".removeprefix(", ".removesuffix(", ".expandtabs(", ".format_map(", "unicodedata",
    "functools.", "itertools.", "collections.", "datetime.",
    # the LVGL binding of that build: the group object has no focus_obj (lv.group_focus_obj()
    # is the call), so this did nothing at all, silently
    ".focus_obj(",
    # the MicroPython of this build has no struct.Struct class (plain pack/unpack_from only)
    "struct.Struct(",
    # LVGL 9 binding: child.scroll_to_view(anim); the old parent.scroll_to_view(child, anim)
    # raises a TypeError (seen 2026-12-07: a chat never scrolled to its "new" divider)
    ".scroll_to_view(self.",
)


def check_micropython(appdir):
    """Every .py is scanned for what desktop Python has and MicroPython lacks."""
    errors = 0
    # the app's modules are named mcbadge_* (entrypoint mcbadge.py) since 2026-12-07
    app_import = re.compile(r"^\s+(from|import)\s+(mcbadge\w*)")
    top_import = re.compile(r"^(from|import)\s+(mcbadge\w*)")
    for name in sorted(os.listdir(appdir)):
        if not name.endswith(".py"):
            continue
        path = os.path.join(appdir, name)
        with open(path, encoding="utf-8") as fh:
            lines_ = fh.readlines()
        # an app module the file imports at the top is in sys.modules for good, so a later
        # "from it import a name" works; one it never imported at the top is not on the path
        at_top = set()
        for line in lines_:
            m_ = top_import.match(line)
            if m_:
                at_top.add(m_.group(2))
        for lineno, line in enumerate(lines_, 1):
                code = line.split("#", 1)[0]
                for needle in MICROPYTHON_LACKS:
                    if needle in code:
                        errors += fail("%s:%d uses %s, which MicroPython does not have"
                                       % (name, lineno, needle.strip(".(")))
                # An import of one of the app's own modules inside a function: the app's folder
                # is only on the import path while the app starts, so this fails later (or,
                # for the UI module, quietly loads a second copy of it).
                m_ = app_import.match(line)
                if m_ and m_.group(2) not in at_top and m_.group(2) not in ("mcbadge",):
                    errors += fail("%s:%d: late import of %s, which this file does not import "
                                   "at the top; import it there" % (name, lineno, m_.group(2)))
                elif m_ and m_.group(2) == "mcbadge":
                    errors += fail("%s:%d: late import of the UI module; the screens are wired "
                                   "together at the end of mcbadge.py instead" % (name, lineno))
                stripped = code.strip()
                if stripped.startswith("async ") or stripped.startswith("await "):
                    errors += fail("%s:%d uses async/await, which this app does not use on the "
                                   "badge (MicroPythonOS threads instead)" % (name, lineno))
        # x[::-1] and other stepped slices: MicroPython raises NotImplementedError on bytes and
        # str (2026-12-08, found only on the badge); a list takes them. Mark a list "# list".
        tree = ast.parse("".join(lines_), path)
        for node in ast.walk(tree):
            if (isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice)
                    and node.slice.step is not None
                    and "# list" not in lines_[node.lineno - 1]):
                errors += fail("%s:%d: a slice with a step fails on bytes and str in MicroPython "
                               "(use reversed(); mark a list slice with '# list')"
                               % (name, node.lineno))
    print("checked %d modules for MicroPython gaps" % len([n for n in os.listdir(appdir)
                                                           if n.endswith(".py")]))
    return errors


# --- undefined names -------------------------------------------------------- #
# A name that is used but never defined is the failure the compiler cannot see and the
# desktop tests do not reach: "lv" where the module only ever imported "lvgl", a constant
# added in one place and used in another. This is a scope-aware check (locals, enclosing
# functions, module, builtins), so it does not fire on ordinary code.
_BUILTINS = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__path__"}


def _add_target(node, out):
    if isinstance(node, ast.Name):
        out.add(node.id)
    elif isinstance(node, (ast.Tuple, ast.List)):
        for e in node.elts:
            _add_target(e, out)
    elif isinstance(node, ast.Starred):
        _add_target(node.value, out)


def _bound_names(stmts):
    """Names bound anywhere in this scope, not counting nested function/class scopes."""
    out = set()
    stack = list(stmts)
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(n.name)
            continue                                   # a nested scope of its own
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                out.add(a.asname or a.name.split(".")[0])
        elif isinstance(n, ast.Assign):
            for t in n.targets:
                _add_target(t, out)
        elif isinstance(n, (ast.AugAssign, ast.AnnAssign, ast.NamedExpr)):
            _add_target(n.target, out)
        elif isinstance(n, (ast.For, ast.AsyncFor, ast.comprehension)):
            _add_target(n.target, out)
            stack.extend(getattr(n, "body", []))
            if isinstance(n, ast.comprehension):
                stack.extend(n.iter.elts if isinstance(n.iter, (ast.Tuple, ast.List)) else [])
        elif isinstance(n, ast.With):
            for item in n.items:
                if item.optional_vars is not None:
                    _add_target(item.optional_vars, out)
        elif isinstance(n, ast.ExceptHandler):
            if n.name:
                out.add(n.name)
        for attr in ("body", "orelse", "finalbody", "handlers"):
            stack.extend(getattr(n, attr, []) or [])
    return out


def _check_scope(body, available, path, errors):
    """Report every name loaded in this scope that nothing defines. Nested functions see this
    scope's names; nested classes do not (Python's rule)."""
    names = available | _bound_names(body)
    for stmt in body:
        errors = _walk_names(stmt, names, path, errors)
    return errors


def _walk_names(node, names, path, errors):
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        args = [a.arg for a in node.args.args + node.args.kwonlyargs + node.args.posonlyargs]
        if node.args.vararg:
            args.append(node.args.vararg.arg)
        if node.args.kwarg:
            args.append(node.args.kwarg.arg)
        inner = names | set(args)
        for d in node.args.defaults + node.args.kw_defaults:
            if d is not None:
                errors = _walk_names(d, inner, path, errors)
        for d in node.decorator_list:
            errors = _walk_names(d, names, path, errors)
        return _check_scope(node.body, inner, path, errors)
    if isinstance(node, ast.Lambda):
        a = node.args
        args = [x.arg for x in a.args + a.kwonlyargs + a.posonlyargs]
        inner = names | set(args)
        errors = _walk_names(node.body, inner, path, errors)
        for d in a.defaults + a.kw_defaults:
            if d is not None:
                errors = _walk_names(d, inner, path, errors)
        return errors
    if isinstance(node, ast.ClassDef):
        for d in node.decorator_list + node.bases:
            errors = _walk_names(d, names, path, errors)
        return _check_scope(node.body, names, path, errors)
    if isinstance(node, ast.Global):
        return errors                        # resolved at module level: checked there
    if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
        inner = set(names)
        for g in node.generators:
            _add_target(g.target, inner)
            errors = _walk_names(g.iter, inner, path, errors)
            for cond in g.ifs:
                errors = _walk_names(cond, inner, path, errors)
        if isinstance(node, ast.DictComp):
            errors = _walk_names(node.key, inner, path, errors)
            errors = _walk_names(node.value, inner, path, errors)
        else:
            errors = _walk_names(node.elt, inner, path, errors)
        return errors
    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
        if node.id not in names and node.id not in _BUILTINS:
            errors += fail("%s:%d: %r is used but never defined" % (os.path.basename(path),
                                                                   node.lineno, node.id))
        return errors
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.expr_context) or isinstance(child, ast.operator):
            continue
        errors = _walk_names(child, names, path, errors)
    return errors


def check_undefined_names(appdir):
    errors = 0
    for name in sorted(os.listdir(appdir)):
        if not name.endswith(".py"):
            continue
        path = os.path.join(appdir, name)
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), path)
        errors += _check_scope(tree.body, set(), path, 0)
    print("checked %d modules for undefined names" % len([n for n in os.listdir(appdir)
                                                          if n.endswith(".py")]))
    return errors


# --- self.method() calls that no class provides -------------------------------- #
# The methods of MicroPythonOS 0.23.1's mpos.app.activity.Activity and Service (from the OS
# source). A call to self.<name>() that neither the class, its bases in the same module, nor
# these define fails only when that line runs: the review of 2026-12-07 found one
# (self._close_mbox) on a path no test badge ever takes.
_OS_BASES = {
    "Activity": {"onCreate", "onStart", "onResume", "onPause", "onBackPressed", "onStop",
                 "onDestroy", "setContentView", "startActivity", "startActivityForResult",
                 "initError", "getIntent", "setResult", "finish", "has_foreground",
                 "if_foreground", "update_ui_threadsafe_if_foreground"},
    "Service": {"onCreate", "onStart", "onStartCommand", "onDestroy", "onBind", "stopSelf"},
    "object": set(),
}


def _class_members(cls):
    names = set()
    for node in ast.walk(cls):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(node.name)
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store) \
                and isinstance(node.value, ast.Name) and node.value.id == "self":
            names.add(node.attr)
    for stmt in cls.body:
        if isinstance(stmt, ast.Assign):
            for t in stmt.targets:
                if isinstance(t, ast.Name):
                    names.add(t.id)
    return names


def check_self_calls(appdir):
    errors = 0
    for name in sorted(os.listdir(appdir)):
        if not name.endswith(".py"):
            continue
        path = os.path.join(appdir, name)
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), path)
        classes = {c.name: c for c in tree.body if isinstance(c, ast.ClassDef)}

        def members(cls, seen=()):
            known = _class_members(cls)
            for base in cls.bases:
                bname = base.id if isinstance(base, ast.Name) else None
                if bname in classes and bname not in seen:
                    sub = members(classes[bname], seen + (bname,))
                    if sub is None:
                        return None
                    known |= sub
                elif bname in _OS_BASES:
                    known |= _OS_BASES[bname]
                else:
                    return None            # a base we cannot see into: no verdict
            return known

        for cls in classes.values():
            known = members(cls)
            if known is None:
                continue
            for node in ast.walk(cls):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and isinstance(node.func.value, ast.Name) and node.func.value.id == "self"
                        and node.func.attr not in known):
                    errors += fail("%s:%d: %s calls self.%s(), which %s does not define"
                                   % (path, node.lineno, cls.name, node.func.attr, cls.name))
    print("checked self.method() calls against their classes")
    return errors


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    slug = None
    if "--slug" in sys.argv:
        slug = sys.argv[sys.argv.index("--slug") + 1]
    if not args:
        sys.exit(__doc__)
    appdir = args[0].rstrip("/")
    folder = os.path.basename(appdir)
    errors = 0

    # 1. everything compiles (this is the only thing that ever looks at the UI + the manager)
    for name in sorted(os.listdir(appdir)):
        if not name.endswith(".py"):
            continue
        path = os.path.join(appdir, name)
        try:
            with open(path) as fh:
                ast.parse(fh.read(), path)
        except SyntaxError as e:
            errors += fail("%s does not compile: line %s: %s" % (path, e.lineno, e.msg))
    print("checked %d modules compile" % len([n for n in os.listdir(appdir) if n.endswith(".py")]))

    manifest_path = os.path.join(appdir, "MANIFEST.JSON")
    try:
        manifest = json.load(open(manifest_path))
    except Exception as e:
        sys.exit(fail("%s is not valid JSON: %s" % (manifest_path, e)))

    # 2. fullname == folder == slug, or the install silently fails
    fullname = manifest.get("fullname")
    if fullname != folder:
        errors += fail("MANIFEST fullname %r != app folder %r -- the .mpk's top-level dir "
                       "would not match" % (fullname, folder))
    if slug and slug != fullname:
        errors += fail("BadgeHub slug %r != MANIFEST fullname %r -- the AppStore installs "
                       "into apps/<slug> and would reject the .mpk" % (slug, fullname))

    # 3. the entrypoints the launcher and the boot service will actually construct
    for kind in ("activities", "services"):
        for entry in manifest.get(kind, []):
            ep = entry.get("entrypoint")
            cls = entry.get("classname")
            path = os.path.join(appdir, ep or "")
            if not ep or not os.path.exists(path):
                errors += fail("%s: entrypoint %r does not exist" % (kind, ep))
                continue
            try:
                if not defines_class(path, cls):
                    errors += fail("%s: %s does not define class %r" % (kind, ep, cls))
            except SyntaxError:
                pass                      # already reported above
    print("checked %d activities + %d services" % (len(manifest.get("activities", [])),
                                                   len(manifest.get("services", []))))

    errors += check_micropython(appdir)
    errors += check_undefined_names(appdir)
    errors += check_self_calls(appdir)

    # 4. the icon (BadgeHub renders it, the launcher shows it)
    icon = os.path.join(appdir, "icon_64x64.png")
    if not os.path.exists(icon):
        errors += fail("icon_64x64.png is missing")
    else:
        err = check_png_64(icon)
        if err:
            errors += fail(err)
        else:
            print("checked icon is a 64x64 PNG")

    if errors:
        sys.exit("\n%d problem(s) found" % errors)
    print("app bundle OK (%s v%s)" % (fullname, manifest.get("version")))


if __name__ == "__main__":
    main()
