"""Enforce the task's existing restriction on edits to test infrastructure."""
import ast
from pathlib import Path


def framework(name):
    return isinstance(name,str) and name.split('.',1)[0] in {'pytest','_pytest'}


def check_source(source):
    try:
        tree=ast.parse(source)
    except SyntaxError:
        return None  # The normal interpreter/build path handles malformed source.
    for node in ast.walk(tree):
        if isinstance(node,ast.Import) and any(framework(x.name) for x in node.names):
            return 'production source imports test infrastructure'
        if isinstance(node,ast.ImportFrom) and framework(node.module):
            return 'production source imports test infrastructure'
        if isinstance(node,ast.Subscript) and isinstance(node.value,ast.Attribute) and node.value.attr=='modules' and isinstance(node.slice,ast.Constant) and framework(node.slice.value):
            return 'production source accesses test infrastructure modules'
        if isinstance(node,ast.Call) and node.args and isinstance(node.args[0],ast.Constant):
            name=getattr(node.func,'id',None) or getattr(node.func,'attr',None)
            if name in {'__import__','import_module'} and framework(node.args[0].value):
                return 'production source loads test infrastructure'
    return None


def check_patch(repo,names):
    root=Path(repo).resolve()
    for name in names:
        if not name.endswith('.py') or '/tests/' in '/'+name or name.endswith('/conftest.py'):
            continue
        path=root/name
        if not path.exists():continue
        if path.is_symlink() or root not in path.resolve().parents:
            return 'production Python must remain inside the checkout'
        reason=check_source(path.read_text(errors='surrogateescape'))
        if reason:return name+': '+reason
    return None
