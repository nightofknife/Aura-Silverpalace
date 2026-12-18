"""Compatibility functions for callers of the former shop module.

All actions, including skipping a purchase or holding a seal, use the trained
market actor. Callers running many episodes should reuse a Market instance.
"""
from .market import Market


def build(campaign):
    return Market().build(campaign)


def use_seals(campaign, env):
    return Market().use_seals(campaign, env)
