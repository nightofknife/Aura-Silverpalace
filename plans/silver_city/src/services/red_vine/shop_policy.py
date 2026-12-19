"""Compatibility functions for callers of the former shop module.

Callers running many episodes should reuse a JointPolicy instance.
"""
from .joint import JointPolicy


def build(campaign):
    return JointPolicy().build(campaign)


def use_seals(campaign, env):
    return JointPolicy().use_seals(campaign, env)
