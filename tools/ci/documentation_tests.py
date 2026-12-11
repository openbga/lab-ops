"""Print the tests that read documentation, one pytest node per line: the tests continuous
integration runs for a change to documentation alone (tools/ci/plan.py says which files that is).

A test is listed when its code names a documentation file, such as "docs/product.md",
"website/index.html", "SECURITY.md" or "*.md". The name may be in the test or its decorators, or
in a helper, fixture or constant the test uses: one in its own file, in a conftest.py above it or
in another test module it imports from. Path segments joined with `/` are read as one path.
A test that walks a directory tree (`rglob`, `os.walk`) is listed too: the tree may be the
repository. The unit tests are listed, or the browser journeys when asked for.

These do not count: docstrings and comments, text with a space in it (a sentence that mentions a
file), and the files that are part of the application (the in-application help under docs/pages/,
CHANGELOG.md, Markdown in any other directory).

A test that reaches a document some other way is not listed. The nightly run of every suite
covers it.

    python3 -m tools.ci.documentation_tests
    python3 -m tools.ci.documentation_tests browser
"""

import ast
import re
import sys
from pathlib import Path

from tools.ci.unit_test_files import ROOT, unit_test_files

# docs/ except docs/pages/, website/, and the website builder, which reads both.
DIRECTORY = re.compile(
    r"(?:^|/)(?:docs(?:/(?!pages(?:/|$))|$)|website(?:/|$)|tools/website(?:/|$))"
)
APPLICATION_MARKDOWN = {"CHANGELOG.md"}
WALKS = {"rglob", "walk"}


def names_documentation(text):
    """Whether a string written in a test names a documentation file or directory."""
    if not text or any(character.isspace() for character in text):
        return False
    if DIRECTORY.search(text):
        return True
    return "/" not in text and text.endswith(".md") and text not in APPLICATION_MARKDOWN


def written(node):
    """The text of a string literal, with `{}` for each expression of an f-string, else None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(written(part) or "{}" for part in node.values)
    return None


def without_docstring(body):
    first = body[0] if body else None
    if isinstance(first, ast.Expr) and written(first.value) is not None:
        return body[1:]
    return body


class Reading(ast.NodeVisitor):
    """What a piece of code names: documentation, and the names it uses (helpers and constants
    by name, fixtures by parameter name)."""

    def __init__(self):
        self.documentation = False
        self.names = set()

    def read(self, text):
        if names_documentation(text):
            self.documentation = True

    def visit_Name(self, node):
        self.names.add(node.id)

    def visit_Attribute(self, node):
        if node.attr in WALKS:
            self.documentation = True
        self.generic_visit(node)

    def visit_arg(self, node):
        self.names.add(node.arg)
        self.generic_visit(node)

    def visit_Constant(self, node):
        if isinstance(node.value, str):
            self.read(node.value)

    def visit_JoinedStr(self, node):
        self.read(written(node))
        for part in node.values:
            if not isinstance(part, ast.Constant):
                self.visit(part)

    def visit_BinOp(self, node):
        """`ROOT / "docs" / "pages" / name` is read as the path docs/pages, not as docs."""
        if not isinstance(node.op, ast.Div):
            return self.generic_visit(node)
        operands = []

        def flatten(operand):
            if isinstance(operand, ast.BinOp) and isinstance(operand.op, ast.Div):
                flatten(operand.left)
                flatten(operand.right)
            else:
                operands.append(operand)

        flatten(node)
        segments = []
        for operand in [*operands, None]:
            text = written(operand) if operand is not None else None
            if text is not None:
                segments.append(text.strip("/"))
            elif segments:
                self.read("/".join(segments))
                segments = []
            if operand is not None and not isinstance(operand, ast.Constant):
                self.visit_parts(operand)

    def visit_parts(self, operand):
        if isinstance(operand, ast.JoinedStr):
            for part in operand.values:
                if not isinstance(part, ast.Constant):
                    self.visit(part)
        else:
            self.visit(operand)

    def visit_definition(self, node):
        for decorator in node.decorator_list:
            self.visit(decorator)
        if not isinstance(node, ast.ClassDef):
            self.visit(node.args)
        for statement in without_docstring(node.body):
            self.visit(statement)

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = visit_definition


def reading(node):
    found = Reading()
    found.visit(node)
    return found


class Module:
    """The top-level names of one file: what each names, the test modules it imports from, its
    tests, and whether code outside any definition names documentation."""

    def __init__(self, path):
        self.path = path
        self.definitions = {}
        self.imports = {}
        self.tests = []
        self.loose = False
        for statement in without_docstring(ast.parse((ROOT / path).read_text()).body):
            if isinstance(statement, ast.ImportFrom):
                source = self.imported_file(statement)
                for alias in statement.names if source else []:
                    self.imports[alias.asname or alias.name] = (source, alias.name)
            elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                self.definitions[statement.name] = reading(statement)
                if statement.name.startswith(("test", "Test")):
                    self.tests.append(statement.name)
            elif not isinstance(statement, ast.Import):
                found = reading(statement)
                assigned = {
                    name.id
                    for name in ast.walk(statement)
                    if isinstance(name, ast.Name) and isinstance(name.ctx, ast.Store)
                }
                for name in assigned:
                    self.definitions[name] = found
                if not assigned and found.documentation:
                    self.loose = True

    def imported_file(self, statement):
        """The file a `from ... import` reads, when it is test code in this repository: a module
        in a tests directory, or one beside the importing file (as the browser journeys import
        each other)."""
        if not statement.module:  # `from . import name` reads a package, not a module
            return None
        folder = package = Path(self.path).parent
        for _ in range(max(statement.level - 1, 0)):
            package = package.parent
        parts = statement.module.split(".")
        if statement.level:
            targets = [package.joinpath(*parts)]
        else:
            targets = [Path(*parts), folder.joinpath(*parts)]
        for target in (target.with_suffix(".py") for target in targets):
            beside = target.parent == folder
            if (beside or "tests" in target.parts) and (ROOT / target).is_file():
                return target.as_posix()
        return None


class Suite:
    def __init__(self):
        self.modules = {}
        self.answers = {}

    def module(self, path):
        if path not in self.modules:
            self.modules[path] = Module(path)
        return self.modules[path]

    def find(self, path, name):
        """(file, name) of the definition a name used in `path` refers to, or None: one in the
        file, one it imports from test code, or a fixture of a conftest.py above it."""
        module = self.module(path)
        if name in module.definitions:
            return path, name
        if name in module.imports:
            return module.imports[name]
        for folder in Path(path).parents:
            conftest = (folder / "conftest.py").as_posix()
            if conftest != path and (ROOT / conftest).is_file():
                if name in self.module(conftest).definitions:
                    return conftest, name
        return None

    def reads_documentation(self, path, name):
        """Whether a definition names documentation, itself or through the names it uses."""
        seen, waiting, found = set(), [(path, name)], False
        while waiting and not found:
            key = waiting.pop()
            if key in seen or self.answers.get(key) is False:
                continue
            seen.add(key)
            definition = self.module(key[0]).definitions.get(key[1])
            if self.answers.get(key) or (definition and definition.documentation):
                found = True
            elif definition:
                used = (self.find(key[0], other) for other in sorted(definition.names))
                waiting.extend(other for other in used if other is not None)
        if found:
            self.answers[(path, name)] = True
        else:  # everything reachable was read, so none of it names documentation
            self.answers.update(dict.fromkeys(seen, False))
        return found


def browser_journey_files():
    """The files of the browser suite, as its jobs list them."""
    return sorted(path.relative_to(ROOT).as_posix() for path in (ROOT / "e2e").glob("test_*.py"))


def documentation_tests(files=None):
    """`path::name` for each test function and test class that reads documentation, among the
    unit test files or the given files."""
    suite = Suite()
    return [
        f"{path}::{name}"
        for path in (unit_test_files() if files is None else files)
        for name in suite.module(path).tests
        if suite.module(path).loose or suite.reads_documentation(path, name)
    ]


if __name__ == "__main__":
    browser = sys.argv[1:] == ["browser"]
    if sys.argv[1:] and not browser:
        sys.exit("usage: python3 -m tools.ci.documentation_tests [browser]")
    print("\n".join(documentation_tests(browser_journey_files() if browser else None)))
