"""mtnative: strict same-language mechanism transfer across all 10 supported SWE-sweep languages.

Front half (retrieval, fine screening, mapping, mapping review) follows the full100 mechanism
pipeline strictly in the seed's own language; the back half runs in DeepSWE images of that language
with the official SWE-sweep evaluator (tests/shared), and tasks are written in the official layout.
"""
import os

os.environ.setdefault("PAPERPIPE_ROOT", "/root/paddlejob/pfsl3space/sunyuxuan03/swe-seed-mechanism-transfer-20261120-samelang-r2")

# Batch-local third-party packages (tree-sitter grammars for the function catalogue), kept out of
# the shared virtualenv.
import sys as _sys

_deps = os.path.join(os.environ["PAPERPIPE_ROOT"], "pydeps")
if os.path.isdir(_deps) and _deps not in _sys.path:
    _sys.path.append(_deps)
