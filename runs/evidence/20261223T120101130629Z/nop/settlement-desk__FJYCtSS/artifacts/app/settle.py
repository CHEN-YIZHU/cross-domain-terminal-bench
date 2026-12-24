"""Implement the desk callback here. See sample.json and demo.py."""


def settle(case):
    return {"net": {}, "closing": case["opening"], "plan": {"pay": {}}}
