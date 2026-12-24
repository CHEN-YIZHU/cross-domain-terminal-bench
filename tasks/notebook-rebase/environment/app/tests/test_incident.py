import unittest
from inkbook.plugin import handle

class Incident(unittest.TestCase):
    def test_two_revisions(self):
        cell = dict(lead="Q",pad=1,eol="\n",body="SELECT price")
        base = dict(files={"a.md":["k"]},cells={"k":cell},views={"a":["k"],"b":["k"]})
        before = dict(view="a",write=[12,17],text="net",reads=[])
        after = dict(view="b",write=[16,21],text="net",reads=[],revision=1)
        insert = dict(op="splice",cell="k",start=[0,0],end=[0,0],text="🙂")
        result = handle(dict(kind="start",base=base,events=[insert],fixes=[after,before]))
        self.assertEqual(result['kind'],'submit')
        # A new link before any write makes the original proposal unsafe.
        event = dict(op="view",view="other",cells=["k"])
        self.assertEqual(handle(dict(kind="stale",events=[event])),dict(kind="reject",version=2))
